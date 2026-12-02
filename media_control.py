"""Control an explicitly selected browser media session through Windows SMTC."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from collections import OrderedDict

_artwork_cache = OrderedDict()


@dataclass(frozen=True)
class MediaItem:
    source: str
    title: str
    artist: str
    status: int
    can_play: bool
    can_pause: bool
    can_previous: bool = False
    can_next: bool = False
    artwork: bytes | None = None

    @property
    def key(self):
        return self.source, self.title, self.artist

    @property
    def label(self):
        title = " ".join(self.title.split()) or "タイトルなし"
        artist = " ".join(self.artist.split())
        return f"{title[:90]}{' / ' + artist[:40] if artist else ''} [{self.source}]"


def is_browser(source: str) -> bool:
    return any(name in source.lower() for name in (
        "chrome", "msedge", "firefox", "brave", "vivaldi", "opera", "browser", "youtube", "ytmusic",
    ))


async def read_artwork(props, key):
    # A browser can publish its icon before the cover arrives for the same song.
    # Read the latest thumbnail on each poll; cached bytes are only a fallback
    # for a temporary read failure, never a reason to skip checking for updates.
    cached = _artwork_cache.get(key)
    if key in _artwork_cache:
        _artwork_cache.move_to_end(key)
    stream = reader = None
    try:
        thumbnail = getattr(props, "thumbnail", None)
        if thumbnail is None:
            return cached
        from winrt.windows.storage.streams import DataReader
        stream = await asyncio.wait_for(thumbnail.open_read_async(), 1)
        if not 0 < stream.size <= 2 * 1024 * 1024:
            return cached
        reader = DataReader(stream.get_input_stream_at(0))
        count = await asyncio.wait_for(reader.load_async(stream.size), 1)
        if count != stream.size:
            return cached
        data = bytearray(count)
        reader.read_bytes(data)
        result = bytes(data)
        _artwork_cache[key] = result
        while len(_artwork_cache) > 8:
            _artwork_cache.popitem(last=False)
        return result
    except (ImportError, OSError, RuntimeError, asyncio.TimeoutError):
        return cached  # Missing artwork must not disable music controls.
    finally:
        if reader is not None:
            reader.close()
        if stream is not None:
            stream.close()


async def operate(manager, action: str, key=None):
    """Never use the system's current session or substitute a different track."""
    records = []
    for session in manager.get_sessions():
        source = session.source_app_user_model_id
        if not is_browser(source):
            continue
        try:
            props = await asyncio.wait_for(session.try_get_media_properties_async(), 1.5)
            info = session.get_playback_info()
            controls = info.controls
            art = await read_artwork(props, (source, props.title, props.artist)) if action == "list" else None
            item = MediaItem(source, props.title, props.artist, int(info.playback_status),
                             controls.is_play_enabled, controls.is_pause_enabled,
                             getattr(controls, "is_previous_enabled", False),
                             getattr(controls, "is_next_enabled", False), art)
            records.append((item, session))
        except (OSError, RuntimeError, asyncio.TimeoutError):
            # A closed tab must not prevent other browser sessions from appearing.
            continue
    if action == "list":
        return [item for item, _ in records]
    if action not in ("play", "pause", "previous", "next"):
        raise ValueError("Unknown media action")
    matches = [(item, session) for item, session in records if item.key == key]
    if len(matches) != 1:
        raise RuntimeError("曲やタブが切り替わりました。「更新」を押して曲を選び直してください。")
    item, session = matches[0]
    if (action == "play" and item.status == 4) or (action == "pause" and item.status == 5):
        return True  # Already in the requested state; don't toggle it accidentally.
    enabled = {"play": item.can_play, "pause": item.can_pause,
               "previous": item.can_previous, "next": item.can_next}[action]
    if not enabled:
        raise RuntimeError("この曲はブラウザから操作できません。YouTube Musicの画面で一度再生してください。")
    method = {"play": "try_play_async", "pause": "try_pause_async",
              "previous": "try_skip_previous_async", "next": "try_skip_next_async"}[action]
    operation = getattr(session, method)()
    if not await asyncio.wait_for(operation, 3):
        raise RuntimeError("ブラウザが操作を受け付けませんでした。曲を選び直してください。")
    return True


def request_media(action="list", key=None):
    """Run only on the media worker; balance WinRT initialization on that thread."""
    try:
        from winrt.runtime import init_apartment, uninit_apartment, ApartmentType
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    except ImportError as exc:
        raise RuntimeError("音楽操作の準備が必要です。start.bat から起動するか setup.bat を実行してください。") from exc

    async def request():
        manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
        return await operate(manager, action, key)

    init_apartment(ApartmentType.MULTI_THREADED)
    try:
        return asyncio.run(asyncio.wait_for(request(), 6))
    except asyncio.TimeoutError as exc:
        raise RuntimeError("再生情報を取得できませんでした。ブラウザを開いて「更新」を押してください。") from exc
    finally:
        uninit_apartment()
