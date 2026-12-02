"""Opt-in hardware diagnostic. Reads capture audio, always outputs silence."""
import argparse
import ctypes
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audio_engine import AudioMonitor, list_devices
import sounddevice as sd


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["main", "worker", "worker-com"])
    args = parser.parse_args()
    devices, default_output = list_devices()
    source = next(d for d in devices if d.inputs and "USB2 Digital Audio" in d.name)
    output = next(d for d in devices if d.index == default_output)
    result = {"mode": args.mode, "input": source.index, "output": output.index,
              "host": source.host, "library": sd._libname}

    def run():
        monitor = AudioMonitor()
        monitor.muted = True
        com_result = None
        try:
            if args.mode == "worker-com":
                com_result = ctypes.windll.ole32.CoInitializeEx(None, 0)
                result["com_result"] = com_result
            monitor.start(source, output)
            time.sleep(1)
            result.update(running=monitor.running, callbacks=monitor.callback_count,
                          input_peak=monitor.input_peak, latency_ms=monitor.latency_ms)
        except Exception as exc:
            result["error"] = str(exc)
        finally:
            monitor.stop()
            if com_result in (0, 1):
                ctypes.windll.ole32.CoUninitialize()

    if args.mode == "main":
        run()
    else:
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(run).result()
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
