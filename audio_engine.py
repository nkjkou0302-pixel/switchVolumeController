"""Capture-device monitoring. No recordings or system-volume changes."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from dataclasses import dataclass

import numpy as np
import sounddevice as sd


@dataclass(frozen=True)
class Device:
    index: int
    name: str
    host: str
    inputs: int
    outputs: int
    sample_rate: float


class ComApartment:
    """Keep WASAPI's caller thread initialized until its streams are closed.

    PortAudio initializes COM when sounddevice is imported, on the importing
    thread only. The GUI opens streams on a different worker thread. Without
    COM there, starting a stream fails, sometimes reporting a stale WDM-KS error.
    """

    def __init__(self):
        self._ole32 = None
        self._owner = None

    def initialize(self):
        if sys.platform != "win32":
            return
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None
        result = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        if result in (0, 1):  # Both S_OK and S_FALSE require CoUninitialize.
            self._ole32 = ole32
            self._owner = threading.get_ident()
        elif (result & 0xFFFFFFFF) != 0x80010106:  # Existing STA is also usable.
            raise OSError(f"Windowsの音声処理を初期化できませんでした (0x{result & 0xFFFFFFFF:08X})")

    def close(self):
        if self._ole32 is not None:
            if self._owner != threading.get_ident():
                raise RuntimeError("音声の開始と停止は同じ処理スレッドで実行してください。")
            self._ole32.CoUninitialize()
            self._ole32 = None
            self._owner = None


def list_devices() -> tuple[list[Device], int]:
    """Prefer WASAPI, keeping both sides on the same host API."""
    hosts = sd.query_hostapis()
    devices = sd.query_devices()
    for preferred in ("Windows WASAPI", "MME"):
        for host_index, host in enumerate(hosts):
            if host["name"] != preferred:
                continue
            candidates = [
                Device(i, d["name"], preferred, d["max_input_channels"],
                       d["max_output_channels"], d["default_samplerate"])
                for i, d in enumerate(devices) if d["hostapi"] == host_index
            ]
            if any(d.inputs for d in candidates) and any(d.outputs for d in candidates):
                return candidates, int(host["default_output_device"])
    raise RuntimeError("使える入力・出力デバイスが見つかりません。接続後にアプリを開き直してください。")


class GainProcessor:
    """Preserve stereo and ramp gain changes over 10 ms to avoid clicks."""

    def __init__(self, sample_rate: float):
        self.ramp_frames = max(1, round(sample_rate * 0.010))
        self.current_gain = 0.0
        self.target_gain = 0.0
        self.remaining = 0

    def process(self, source: np.ndarray, output: np.ndarray, gain: float) -> bool:
        if output.shape[1] == 1 and source.shape[1] > 1:
            np.mean(source[:, :2], axis=1, out=output[:, 0])
        else:
            # NumPy broadcasts a mono input to both stereo channels.
            output[:] = source[:, :output.shape[1]]
        target = max(0.0, min(2.0, float(gain)))
        if target != self.target_gain:
            self.target_gain = target
            self.remaining = self.ramp_frames
        count = min(len(output), self.remaining)
        if count:
            step = (target - self.current_gain) / self.remaining
            gains = self.current_gain + step * np.arange(1, count + 1, dtype=np.float32)
            output[:count] *= gains[:, None]
            self.current_gain = float(gains[-1])
            self.remaining -= count
        output[count:] *= target
        if not self.remaining:
            self.current_gain = target
        clipped = bool(np.max(output) > 1.0 or np.min(output) < -1.0)
        np.clip(output, -1.0, 1.0, out=output)
        return clipped


class AudioMonitor:
    """One shared-mode duplex stream; start/stop are serialized by the UI worker."""

    def __init__(self):
        self.volume = 100
        self.music_playing = False
        self.music_ducking_enabled = True
        self.muted = False
        self.input_peak = 0.0
        self.clipped_at = 0.0
        self.interrupted_at = 0.0
        self.callback_error = ""
        self.callback_count = 0
        self.latency_ms = 0
        self.sample_rate = 0.0
        self._stream = None
        self._com = None
        self._processor = GainProcessor(48000)

    @property
    def running(self) -> bool:
        return self._stream is not None and self._stream.active

    @property
    def effective_volume(self) -> float:
        """Keep the user's volume while reducing monitoring during music playback."""
        return self.volume * (0.2 if self.music_playing and self.music_ducking_enabled else 1.0)

    def _callback(self, indata, outdata, frames, timing, status):
        try:
            self.input_peak = float(np.max(np.abs(indata)))
            self.callback_count += 1
            if status:
                self.interrupted_at = time.monotonic()
            gain = 0.0 if self.muted else self.effective_volume / 100.0
            if self._processor.process(indata, outdata, gain):
                self.clipped_at = time.monotonic()
        except Exception as exc:
            outdata.fill(0)
            self.callback_error = str(exc)
            raise sd.CallbackAbort from exc

    def start(self, source: Device, output: Device, stable: bool = False):
        self.stop()
        if source.host != output.host:
            raise ValueError("入力と出力の接続方式が一致しません。アプリを開き直してください。")
        if not source.inputs or not output.outputs:
            raise ValueError("入力・出力デバイスを選び直してください。")
        channels = (min(2, source.inputs), min(2, output.outputs))
        wasapi = source.host == "Windows WASAPI"
        extra = (sd.WasapiSettings(auto_convert=True), sd.WasapiSettings(auto_convert=True)) if wasapi else None
        errors = []
        self.callback_error = ""
        self.callback_count = 0
        self.clipped_at = self.interrupted_at = 0.0
        try:
            if wasapi:
                self._com = ComApartment()
                self._com.initialize()
            # Capture's native format first; shared WASAPI converts playback.
            for rate in dict.fromkeys((source.sample_rate, output.sample_rate, 48000.0, 44100.0)):
                stream = None
                try:
                    self._processor = GainProcessor(rate)
                    stream = sd.Stream(
                        device=(source.index, output.index), channels=channels,
                        samplerate=rate, dtype="float32", blocksize=0,
                        latency=(0.05 if stable else 0.01) if wasapi else "high",
                        extra_settings=extra, callback=self._callback,
                    )
                    from mixer_volume import restore_before_playback
                    restore_before_playback()
                    stream.start()
                    self.latency_ms = round(sum(stream.latency) * 1000)
                    self.sample_rate = rate
                    self._stream = stream
                    return
                except Exception as exc:
                    errors.append(f"{int(rate)} Hz: {exc}")
                    if stream is not None:
                        stream.close()
            raise RuntimeError(
                "音声を開始できませんでした。\n"
                "キャプチャーボードを接続し直してアプリを開き直してください。\n"
                "詳細はアプリのログにも記録しています。\n\n" + "\n".join(errors))
        finally:
            if self._stream is None:
                self._release_com()

    def _release_com(self):
        if self._com is not None:
            self._com.close()
            self._com = None

    def stop(self):
        stream, self._stream = self._stream, None
        try:
            if stream is not None:
                from mixer_volume import restore_before_playback
                restore_before_playback()
                try:
                    stream.abort()
                finally:
                    stream.close()
        finally:
            self.input_peak = 0.0
            self._release_com()
