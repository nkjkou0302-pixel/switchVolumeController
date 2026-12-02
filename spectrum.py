"""Live spectrum of the Windows default playback device; no audio is saved."""
from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np

from audio_engine import ComApartment


class SpectrumAnalyzer:
    def __init__(self, sample_rate, channels, bands=24, size=4096):
        self.bands = bands
        self.samples = np.zeros((size, channels), dtype=np.float32)
        self.window = np.hanning(size).astype(np.float32)
        frequencies = np.fft.rfftfreq(size, 1 / sample_rate)
        self.edges = np.geomspace(60, min(16000, sample_rate * 0.48), bands + 1)
        self.bins = []
        for low, high in zip(self.edges[:-1], self.edges[1:]):
            indices = np.flatnonzero((frequencies >= low) & (frequencies < high))
            if not len(indices):
                indices = np.array([np.argmin(abs(frequencies - (low + high) / 2))])
            self.bins.append(indices)

    def push(self, samples):
        count = min(len(samples), len(self.samples))
        if not count:
            return np.zeros(self.bands, dtype=np.float32)
        self.samples[:-count] = self.samples[count:]
        self.samples[-count:] = samples[-count:]
        fft = np.fft.rfft(self.samples * self.window[:, None], axis=0)
        # Combine channel power, so out-of-phase stereo does not cancel out.
        power = np.sqrt(np.mean(np.abs(fft) ** 2, axis=1)) * (2 / self.window.sum())
        magnitudes = np.array([np.max(power[indices]) for indices in self.bins])
        db = 20 * np.log10(np.maximum(magnitudes, 1e-8))
        return np.clip((db + 65) / 55, 0, 1).astype(np.float32)


class LoopbackSpectrum:
    def __init__(self, bands=24):
        self.bands = bands
        self.levels = np.zeros(bands, dtype=np.float32)
        self.updated_at = 0.0
        self.callback_count = 0
        self.device_name = ""
        self.error = ""
        self.ready = False
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="output-spectrum", daemon=True)
        self._thread.start()

    def snapshot(self):
        if time.monotonic() - self.updated_at > 0.25:
            return np.zeros(self.bands, dtype=np.float32)
        return self.levels

    def stop(self):
        self._stop.set()

    def _run(self):
        apartment = ComApartment()
        try:
            apartment.initialize()
            import pyaudiowpatch as pa
            with pa.PyAudio() as audio:
                device = audio.get_default_wasapi_loopback()
                channels = int(device["maxInputChannels"])
                rate = int(device["defaultSampleRate"])
                self.device_name = device["name"]
                analyzer = SpectrumAnalyzer(rate, channels, self.bands)
                packets = deque(maxlen=8)

                def callback(data, frame_count, timing, status):
                    packets.append(data)
                    self.callback_count += 1
                    return None, pa.paComplete if self._stop.is_set() else pa.paContinue

                with audio.open(format=pa.paFloat32, channels=channels, rate=rate,
                                input=True, input_device_index=device["index"],
                                frames_per_buffer=1024, stream_callback=callback) as stream:
                    self.ready = True
                    while not self._stop.wait(0.015):
                        while packets:
                            samples = np.frombuffer(packets.popleft(), dtype=np.float32).reshape(-1, channels)
                            self.levels = analyzer.push(samples)
                            self.updated_at = time.monotonic()
                        if not stream.is_active():
                            raise RuntimeError("出力先との接続が切れました。アプリを開き直してください。")
        except ImportError:
            self.error = "バーの表示には start.bat から起動してください。"
        except Exception as exc:
            self.error = f"バーを接続できませんでした: {exc}"
        finally:
            self.ready = False
            self.levels = np.zeros(self.bands, dtype=np.float32)
            apartment.close()
