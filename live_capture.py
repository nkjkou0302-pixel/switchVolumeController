"""Fan out live capture frames without waiting for replay files or reopening USB."""
from collections import deque
import logging
import threading
import time

MAX_AUDIO_FRAMES = 5760  # 120 ms at 48 kHz; never retain seconds of stale audio.


class LivePipe:
    """Expose no seek method: Windows anonymous pipes can misreport seekability."""
    def __init__(self, pipe):
        self.pipe = pipe

    def read(self, size):
        return self.pipe.read(size)


class LiveSubscription:
    def __init__(self):
        self.lock = threading.Lock()
        self.video = None
        self.version = 0
        self.received_at = 0.0
        self.audio = deque()
        self.audio_frames = 0
        self.error = ""

    def poll(self):
        with self.lock:
            result = (self.video, self.version, self.received_at, list(self.audio), self.error)
            self.audio.clear()
            self.audio_frames = 0
            return result

    def push_video(self, frame):
        with self.lock:
            self.video = frame
            self.version += 1
            self.received_at = time.monotonic()

    def push_audio(self, samples):
        samples = samples[-MAX_AUDIO_FRAMES:]
        with self.lock:
            if self.audio_frames + len(samples) > MAX_AUDIO_FRAMES:
                self.audio.clear()
                self.audio_frames = 0
            self.audio.append(samples)
            self.audio_frames += len(samples)


class LiveCapture:
    def __init__(self):
        self.lock = threading.Lock()
        self.subscriptions = set()
        self.error = ""

    def subscribe(self):
        subscription = LiveSubscription()
        with self.lock:
            subscription.error = self.error
            self.subscriptions.add(subscription)
        return subscription

    def unsubscribe(self, subscription):
        with self.lock:
            self.subscriptions.discard(subscription)

    def close(self, error):
        with self.lock:
            self.error = error
            for subscription in self.subscriptions:
                with subscription.lock:
                    subscription.error = error

    def read(self, pipe):
        """Always drain the pipe, including when the preview is closed or fails."""
        try:
            import av

            resampler = av.AudioResampler(format="flt", layout="stereo", rate=48000)
            with av.open(LivePipe(pipe), format="nut", buffer_size=4096,
                         options={"probesize": "32768", "analyzeduration": "100000"}) as source:
                for packet in source.demux(video=0, audio=0):
                    with self.lock:
                        subscriptions = tuple(self.subscriptions)
                    if not subscriptions:
                        continue  # MJPEG and PCM packets are independently decodable.
                    for frame in packet.decode():
                        if isinstance(frame, av.VideoFrame):
                            for subscription in subscriptions:
                                subscription.push_video(frame)
                        else:
                            for converted in resampler.resample(frame):
                                samples = converted.to_ndarray().reshape(-1, 2).copy()
                                for subscription in subscriptions:
                                    subscription.push_audio(samples)
        except Exception:
            logging.exception("Live capture preview failed")
            self.close("ライブ映像を取得できません。アプリを再起動し、必要ならsetup.batを実行してください。")
            # A preview failure must not stop recording through a full stdout pipe.
            try:
                while pipe.read(65536):
                    pass
            except (OSError, ValueError):
                pass
        finally:
            self.close(self.error or "ライブ映像の入力が停止しました。")
