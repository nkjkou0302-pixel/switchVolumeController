"""Bounded capture-card replay buffer; export the 45 seconds before a click."""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import io
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

from process_job import ProcessJob
from switch_wake import SwitchWakeDetector
from live_capture import LiveCapture

# Use the user's explicit destination; never silently redirect to another drive.
CLIP_DIRECTORY = Path(r"D:\VIDEO\Clips\Splatoon3")
LONG_CLIP_DIRECTORY = CLIP_DIRECTORY / "splatoon3_long"
REPLAY_SECONDS = 45.0
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class Segment:
    path: Path
    start: float
    end: float


@dataclass(frozen=True)
class ReplayState:
    phase: str
    seconds: float
    saving: bool
    error: str
    last_saved: Path | None
    wake_count: int = 0
    sleep_count: int = 0
    switch_asleep: bool | None = None


def find_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    candidates = sorted(packages.glob("*FFmpeg*/ffmpeg*/bin/ffmpeg.exe"))
    if candidates:
        return str(candidates[-1])
    # Installed with this app, independent of PATH and the old PC's WinGet setup.
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        pass
    raise RuntimeError("FFmpegが見つかりません。インストール後、アプリを開き直してください。")


def decode_output(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")


def capture_devices(ffmpeg: str) -> tuple[str, str]:
    result = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                            capture_output=True, timeout=12, creationflags=CREATE_NO_WINDOW)
    devices = re.findall(r'"([^"\r\n]+)" \((video|audio)\)', decode_output(result.stderr))
    # Never fall back to an unrelated webcam or microphone.
    video = [name for name, kind in devices if kind == "video" and name == "USB2 Video"]
    audio = [name for name, kind in devices if kind == "audio" and "(USB2 Digital Audio)" in name]
    if len(video) != 1 or len(audio) != 1:
        raise RuntimeError("USB2 Video / USB2 Digital Audioを接続して、カニを押して再試行してください。")
    return video[0], audio[0]


def read_segments(folder: Path) -> list[Segment]:
    try:
        text = (folder / "segments.csv").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []
    segments = []
    for row in csv.reader(text.splitlines()):
        if len(row) != 3 or not re.fullmatch(r"segment-\d{9}\.ts", row[0]):
            continue
        try:
            start, end = float(row[1]), float(row[2])
        except ValueError:
            continue
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            continue
        path = folder / row[0]
        if path.is_file():
            segments.append(Segment(path, start, end))
    return sorted(segments, key=lambda segment: segment.start)


def select_segments(segments: list[Segment], start: float, end: float) -> list[Segment]:
    chosen = [segment for segment in segments if segment.end > start and segment.start < end]
    if not chosen or chosen[0].start > start + 0.05 or chosen[-1].end < end - 0.05:
        raise RuntimeError("保存する映像がまだ揃っていません。少し待ってからカニを押してください。")
    if any(right.start - left.end > 0.05 for left, right in zip(chosen, chosen[1:])):
        raise RuntimeError("映像の一部が途切れたため、リプレイを保存できませんでした。")
    return chosen


class ReplayRecorder:
    def __init__(self, app_directory: Path, output_directory: Path = CLIP_DIRECTORY, *,
                 input_args: list[str] | None = None, fps: int = 50):
        self.cache_root = app_directory / ".replay_buffer"
        self.output_directory = output_directory
        self.input_args = input_args  # Synthetic sources are used by integration tests only.
        self.fps = fps
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._capture = None
        self._job = None
        self._folder = None
        self._ffmpeg = None
        self._exporter = ThreadPoolExecutor(max_workers=1, thread_name_prefix="replay-save")
        self._phase = "stopped"
        self._error = ""
        self._media_time = 0.0
        self._progress_at = 0.0
        self._segments = []
        self._save_range = None
        self._record_range = None
        self._record_future = None
        self._preserve_session = False
        self._failed_ranges = []
        self.record_directory = LONG_CLIP_DIRECTORY
        self._last_saved = None
        self._wake_detector = SwitchWakeDetector()
        self._wake_count = 0
        self._sleep_count = 0
        self._switch_asleep = None
        self.live = LiveCapture()

    def snapshot(self) -> ReplayState:
        with self._lock:
            first = self._segments[0].start if self._segments else 0.0
            seconds = min(REPLAY_SECONDS, max(0.0, self._media_time - first))
            phase = self._phase
            if phase == "buffering" and seconds >= REPLAY_SECONDS:
                phase = "ready"
            return ReplayState(phase, seconds, self._save_range is not None, self._error, self._last_saved,
                               self._wake_count, self._sleep_count, self._switch_asleep)

    def preview_segments(self):
        """Return completed replay files for diagnostics; live playback bypasses these."""
        with self._lock:
            return list(self._segments)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        if self._save_range is not None or self._record_range is not None:
            return
        with self._lock:
            self._phase, self._error = "starting", ""
            self._media_time = self._progress_at = 0.0
            self._segments = []
            self._switch_asleep = None
        self._stop.clear()
        self.live = LiveCapture()
        self._wake_detector.reset()
        self._thread = threading.Thread(target=self._run, name="replay-capture", daemon=True)
        self._thread.start()

    def _command(self, inputs: list[str]) -> list[str]:
        return [self._ffmpeg, "-hide_banner", "-loglevel", "info", "-nostats", "-y",
                "-stats_period", "0.1", "-progress", "pipe:2", *inputs,
                "-filter_complex", "[0:v]split=2[record][probe];[record]scale=out_range=tv[video];"
                "[probe]fps=2,scale=32:18,format=gray,showinfo,nullsink",
                "-map", "[video]", "-map", "0:a:0",
                "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                "-crf", "20", "-maxrate", "16M", "-bufsize", "32M", "-threads", "4",
                "-pix_fmt", "yuv420p", "-color_range", "tv", "-r", str(self.fps), "-fps_mode", "cfr",
                "-g", str(self.fps), "-keyint_min", str(self.fps), "-sc_threshold", "0", "-flags", "+cgop",
                "-force_key_frames", "expr:gte(t,n_forced*1)",
                "-af", "aresample=async=1:first_pts=0", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-f", "segment", "-segment_time", "1", "-segment_time_delta", str(0.5 / self.fps),
                "-reset_timestamps", "1", "-segment_format", "mpegts", "-segment_list_type", "csv",
                "-segment_list_size", "60", "-segment_list", str(self._folder / "segments.csv"),
                str(self._folder / "segment-%09d.ts"),
                # A second output from the SAME capture input, bypassing the
                # replay encoder and segment muxer. The hardware input is MJPEG.
                "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy" if self.input_args is None else "rawvideo",
                "-threads", "1", "-c:a", "pcm_s16le",
                "-ar", "48000", "-ac", "2", "-f", "nut", "-flush_packets", "1",
                "-max_interleave_delta", "100000", "pipe:1"]

    def _launch(self, command, *, low_priority=False, **kwargs):
        flags = CREATE_NO_WINDOW
        if low_priority:
            flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        process = subprocess.Popen(command, creationflags=flags, **kwargs)
        try:
            self._job.add(process)
        except Exception:
            process.kill()
            process.wait()
            raise
        return process

    def _update_progress(self, line):
        try:
            value = max(0.0, int(line.split("=", 1)[1]) / 1_000_000)
        except ValueError:
            return
        with self._lock:
            if value > self._media_time:
                self._media_time = value
                self._progress_at = time.monotonic()
                if self._phase in ("starting", "buffering"):
                    self._phase = "buffering"

    def _refresh_segments(self):
        if self._folder is None:
            return
        segments = read_segments(self._folder)
        if not segments:
            return  # The CSV can be momentarily empty while FFmpeg rewrites it.
        with self._lock:
            known = {segment.path.name: segment for segment in self._segments}
            known.update({segment.path.name: segment for segment in segments})
            cutoff = max(0.0, self._media_time - REPLAY_SECONDS - 6)
            kept = []
            for segment in sorted(known.values(), key=lambda segment: segment.start):
                pinned = self._save_range and segment.end > self._save_range[0] and segment.start < self._save_range[1]
                pinned = pinned or (self._record_range is not None and segment.end > self._record_range[0])
                pinned = pinned or any(segment.end > a and segment.start < b for a, b in self._failed_ranges)
                if segment.end < cutoff and not pinned:
                    try:
                        segment.path.unlink()
                    except OSError:
                        kept.append(segment)
                else:
                    kept.append(segment)
            self._segments = kept

    def _read_capture_errors(self, process, errors):
        for line in process.stderr:
            if isinstance(line, bytes):
                line = line.decode("utf-8", errors="replace")
            if line.startswith("out_time_us="):
                self._update_progress(line)
                continue
            if re.match(r"^[a-zA-Z0-9_]+=[^\r\n]*$", line.rstrip()):
                continue  # Other FFmpeg progress fields are not error messages.
            if "Parsed_showinfo_" in line:
                woke = self._wake_detector.read_line(line)
                if woke or self._wake_detector.sleep_detected:
                    with self._lock:
                        if woke:
                            self._wake_count += 1
                        else:
                            self._sleep_count += 1
                        self._switch_asleep = not woke
                continue
            errors.append(line.rstrip())

    def _run(self):
        errors = deque(maxlen=30)
        readers = []
        try:
            self._cleanup_session()
            self._ffmpeg = find_ffmpeg()
            inputs = self.input_args
            if inputs is None:
                video, audio = capture_devices(self._ffmpeg)
                inputs = ["-f", "dshow", "-rtbufsize", "256M", "-thread_queue_size", "1024",
                          "-vcodec", "mjpeg", "-video_size", "1920x1080", "-framerate", str(self.fps),
                          "-audio_buffer_size", "50", "-sample_rate", "48000", "-channels", "2",
                          "-i", f"video={video}:audio={audio}"]
            if self._stop.is_set():
                return
            self.cache_root.mkdir(parents=True, exist_ok=True)
            self._folder = Path(tempfile.mkdtemp(prefix="session-", dir=self.cache_root))
            self._job = ProcessJob()
            self._capture = self._launch(self._command(inputs), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, bufsize=0)
            self._capture.stderr = io.BufferedReader(self._capture.stderr)
            readers = [threading.Thread(target=self.live.read, args=(self._capture.stdout,), daemon=True),
                       threading.Thread(target=self._read_capture_errors, args=(self._capture, errors), daemon=True)]
            for reader in readers:
                reader.start()
            began = time.monotonic()
            while not self._stop.wait(0.1):
                self._refresh_segments()
                if self._capture.poll() is not None:
                    raise RuntimeError("キャプチャーが停止しました。接続や他の録画アプリを確認し、カニで再試行してください。")
                if time.monotonic() - (self._progress_at or began) > 12:
                    raise RuntimeError("映像が届いていません。Switchとキャプチャーボードを確認し、カニで再試行してください。")
        except Exception as exc:
            logging.exception("Replay capture failed")
            with self._lock:
                self._phase, self._error = "error", str(exc)
        finally:
            self._stop_capture()
            for reader in readers:
                reader.join(timeout=2)
            if self._capture:
                self._capture.stdout.close()
                self._capture.stderr.close()
            self._refresh_segments()
            if errors:
                log = logging.warning if self._phase == "error" else logging.info
                log("Replay capture output: %s", "\n".join(errors))
            with self._lock:
                if self._stop.is_set():
                    self._phase = "stopped"

    def save(self):
        with self._lock:
            if self._phase not in ("buffering", "ready") or self._media_time < 1:
                raise RuntimeError("リプレイを準備しています。数秒待ってからカニを押してください。")
            if self._save_range is not None:
                raise RuntimeError("リプレイを保存中です。完了するまでお待ちください。")
            if time.monotonic() - self._progress_at > 3:
                raise RuntimeError("映像の更新が止まっています。接続を確認してください。")
            # Freeze the endpoint now, not when encoding finishes or the next segment closes.
            end = self._media_time
            start = max(self._segments[0].start if self._segments else 0.0, end - REPLAY_SECONDS)
            self._save_range = (start, end)
        return self._exporter.submit(self._export, start, end)

    @property
    def recording(self):
        with self._lock:
            return self._record_range is not None and self._record_range[1] is None

    def start_recording(self):
        with self._lock:
            if self._record_range is not None:
                raise RuntimeError("録画または保存が進行中です。")
            if self._phase not in ("buffering", "ready") or self._media_time < 1 or time.monotonic() - self._progress_at > 3:
                raise RuntimeError("映像を準備しています。数秒待ってから録画してください。")
            self.record_directory.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.record_directory).free < 512 * 1024 * 1024:
                raise RuntimeError("録画先の空き容量が不足しています。")
            self._record_range = (self._media_time, None)

    def stop_recording(self):
        with self._lock:
            if not self.recording:
                raise RuntimeError("録画していません。")
            start = self._record_range[0]
            end = self._media_time
            if end <= start:
                self._record_range = None
                future = Future()
                future.set_exception(RuntimeError("録画開始後に映像が届かなかったため、保存できませんでした。"))
                return future
            self._record_range = (start, end)
            self._record_future = self._exporter.submit(self._export, start, end, recording=True)
            return self._record_future

    def _export(self, start: float, end: float, *, recording=False) -> Path:
        manifest = None
        partial = None
        succeeded = False
        output_directory = self.record_directory if recording else self.output_directory
        try:
            deadline = time.monotonic() + 8
            while True:
                with self._lock:
                    segments = list(self._segments)
                try:
                    chosen = select_segments(segments, start, end)
                    break
                except RuntimeError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            output_directory.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(output_directory).free < 256 * 1024 * 1024:
                raise RuntimeError("保存先の空き容量が不足しています。")
            token = uuid4().hex[:8]
            partial = output_directory / f"save-{token}.part.mp4"
            manifest = self._folder / f"save-{token}.ffconcat"
            manifest.write_text("ffconcat version 1.0\n" + "".join(
                f"file '{segment.path.name}'\nduration {segment.end - segment.start:.6f}\n" for segment in chosen), encoding="utf-8")
            command = [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n"]
            offset = f"{start - chosen[0].start:.6f}"
            duration = f"{end - start:.6f}"
            if recording:
                # Keep the first keyframe and use the MP4 edit list to skip preroll.
                command += ["-itsoffset", "-" + offset, "-f", "concat", "-safe", "1", "-i", str(manifest),
                            "-t", duration, "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
                            "-bsf:a", "aac_adtstoasc", "-avoid_negative_ts", "disabled",
                            "-use_editlist", "1"]
            else:
                command += ["-f", "concat", "-safe", "1", "-i", str(manifest),
                            "-ss", offset, "-t", duration, "-map", "0:v:0", "-map", "0:a:0",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-threads", "4",
                            "-pix_fmt", "yuv420p", "-r", str(self.fps), "-fps_mode", "cfr",
                            "-af", "aresample=async=1:first_pts=0", "-c:a", "aac", "-b:a", "192k",
                            "-movflags", "+faststart"]
            command.append(str(partial))
            process = self._launch(command, low_priority=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                _, stderr = process.communicate(timeout=max(120, (end - start) * 4) if recording else 120)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise RuntimeError("保存に時間がかかりすぎました。もう一度お試しください。")
            if process.returncode != 0 or not partial.is_file() or partial.stat().st_size < 1024:
                logging.error("Replay export failed: %s", decode_output(stderr))
                raise RuntimeError("動画を保存できませんでした。保存先と空き容量を確認してください。")
            stamp = datetime.now(timezone(timedelta(hours=9))).strftime("%Y_%m_%d_%H：%M：%S")
            stem = f"{output_directory.name}_{stamp}"
            output = output_directory / f"{stem}.mp4"
            number = 1
            while True:
                try:
                    partial.rename(output)
                    break
                except FileExistsError:
                    number += 1
                    output = output_directory / f"{stem}_{number}.mp4"
            succeeded = True
            with self._lock:
                self._last_saved = output
            return output
        finally:
            for path in (manifest, partial):
                if path is not None:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        logging.warning("Could not remove replay temporary file: %s", path, exc_info=True)
            with self._lock:
                if recording:
                    self._preserve_session = self._preserve_session or not succeeded
                    if not succeeded:
                        self._failed_ranges.append((start, end))
                    self._record_range = None
                else:
                    self._save_range = None

    def _stop_capture(self):
        process = self._capture
        if process is not None:
            if process.poll() is None:
                try:
                    process.stdin.write(b"q\n")
                    process.stdin.flush()
                    process.wait(timeout=3)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    process.kill()
                    process.wait(timeout=3)
            for pipe in (process.stdin,):
                if pipe:
                    pipe.close()

    def _cleanup_session(self):
        if self._job:
            self._job.close()
            self._job = None
        folder = self._folder
        if folder and folder.exists() and not self._preserve_session:
            # Only a private, generated directory inside this app's buffer can be removed.
            if folder.resolve().parent != self.cache_root.resolve() or not folder.name.startswith("session-") or folder.is_symlink():
                raise RuntimeError("リプレイの一時フォルダーを確認できませんでした。")
            shutil.rmtree(folder)
        self._folder = None
        self._preserve_session = False
        self._failed_ranges = []

    def stop(self):
        if self.recording:
            self.stop_recording()
        if self._record_future is not None:
            try:
                self._record_future.result()
            except Exception:
                logging.exception("Recording save failed; source segments retained in %s", self._folder)
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=20)
            if self._thread.is_alive():
                if self._job:
                    self._job.close()
                self._thread.join(timeout=5)
        self._exporter.shutdown(wait=True)
        self._cleanup_session()
