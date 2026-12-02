"""Persist this process's Windows mixer volume separately for each output."""
import json
import logging
import os
import threading

_lock = threading.RLock()
_path = None
_values = {}
_seen = set()
_stop = threading.Event()
_thread = None


def sync():
    if _path is None:
        return
    from pycaw.utils import AudioUtilities, AudioSession
    from pycaw.api.audiopolicy import IAudioSessionControl2
    with _lock:
        changed = False
        for device in AudioUtilities.GetAllDevices(data_flow=0, device_state=1):
            try:
                sessions = device.AudioSessionManager.GetSessionEnumerator()
                for index in range(sessions.GetCount()):
                    session = AudioSession(sessions.GetSession(index).QueryInterface(IAudioSessionControl2))
                    if session.ProcessId != os.getpid():
                        continue
                    identity = (device.id, session.InstanceIdentifier)
                    volume = session.SimpleAudioVolume
                    if identity not in _seen:
                        saved = _values.get(device.id)
                        if saved is not None:
                            volume.SetMasterVolume(saved["volume"], None)
                            volume.SetMute(saved["mute"], None)
                        _seen.add(identity)
                    value = {"volume": float(volume.GetMasterVolume()),
                             "mute": bool(volume.GetMute())}
                    if _values.get(device.id) != value:
                        _values[device.id] = value
                        changed = True
            except Exception:
                logging.exception("Could not preserve application mixer volume")
        if changed:
            temporary = _path.with_suffix(".tmp")
            temporary.write_text(json.dumps(_values, ensure_ascii=False), encoding="utf-8")
            temporary.replace(_path)


def restore_before_playback():
    try:
        sync()
    except Exception:
        logging.exception("Could not restore application mixer volume")


def start(path):
    global _path, _values, _thread
    _path = path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _values = {key: value for key, value in data.items()
                   if isinstance(value, dict) and isinstance(value.get("volume"), (int, float))
                   and 0 <= value["volume"] <= 1 and isinstance(value.get("mute"), bool)}
    except (OSError, ValueError, AttributeError):
        _values = {}
    _seen.clear()
    _stop.clear()

    def watch():
        import comtypes
        comtypes.CoInitialize()
        try:
            while not _stop.wait(.5):
                restore_before_playback()
            restore_before_playback()
        finally:
            comtypes.CoUninitialize()

    _thread = threading.Thread(target=watch, name="mixer-volume", daemon=True)
    _thread.start()


def stop():
    global _path
    _stop.set()
    if _thread:
        _thread.join(timeout=5)
    _path = None
