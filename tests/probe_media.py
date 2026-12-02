"""Read-only media-session diagnostic. Does not start or stop playback."""
import asyncio
import json
from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager


async def inspect():
    manager = await asyncio.wait_for(Manager.request_async(), timeout=5)
    sessions = []
    for session in manager.get_sessions():
        props = await asyncio.wait_for(session.try_get_media_properties_async(), timeout=3)
        info = session.get_playback_info()
        controls = info.controls
        sessions.append({
            "source": session.source_app_user_model_id,
            "title": props.title, "artist": props.artist,
            "album": props.album_title, "status": int(info.playback_status),
            "play_enabled": controls.is_play_enabled,
            "pause_enabled": controls.is_pause_enabled,
            "toggle_enabled": controls.is_play_pause_toggle_enabled,
        })
    return sessions


if __name__ == "__main__":
    print(json.dumps(asyncio.run(inspect()), ensure_ascii=True), flush=True)
