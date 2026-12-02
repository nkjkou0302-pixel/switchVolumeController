import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from media_control import _artwork_cache, operate, read_artwork


class Session:
    def __init__(self, title, source="Brave", status=4):
        self.source_app_user_model_id = source
        self.title = title
        self.status = status
        self.actions = []

    async def try_get_media_properties_async(self):
        return SimpleNamespace(title=self.title, artist="Artist")

    def get_playback_info(self):
        return SimpleNamespace(playback_status=self.status, controls=SimpleNamespace(
            is_play_enabled=True, is_pause_enabled=True, is_previous_enabled=True, is_next_enabled=True))

    async def try_play_async(self):
        self.actions.append("play")
        return True

    async def try_pause_async(self):
        self.actions.append("pause")
        return True

    async def try_skip_previous_async(self):
        self.actions.append("previous")
        return True

    async def try_skip_next_async(self):
        self.actions.append("next")
        return True


class MediaTests(TestCase):
    def run_action(self, sessions, action="list", key=None):
        manager = SimpleNamespace(get_sessions=lambda: sessions)
        return asyncio.run(operate(manager, action, key))

    def test_only_browser_sessions_are_listed(self):
        result = self.run_action([Session("Music"), Session("Podcast", "Spotify.exe")])
        self.assertEqual([item.title for item in result], ["Music"])

    def test_pause_only_affects_explicitly_selected_song(self):
        music, video = Session("Music"), Session("Video")
        self.run_action([video, music], "pause", ("Brave", "Music", "Artist"))
        self.assertEqual(music.actions, ["pause"])
        self.assertEqual(video.actions, [])

    def test_changed_tab_never_receives_stale_command(self):
        video = Session("Different tab")
        with self.assertRaises(RuntimeError):
            self.run_action([video], "pause", ("Brave", "Old music", "Artist"))
        self.assertEqual(video.actions, [])

    def test_indistinguishable_sessions_are_not_guessed(self):
        sessions = [Session("Music"), Session("Music")]
        with self.assertRaises(RuntimeError):
            self.run_action(sessions, "pause", ("Brave", "Music", "Artist"))
        self.assertTrue(all(not session.actions for session in sessions))

    def test_play_does_not_pause_already_playing_song(self):
        music = Session("Music")
        self.run_action([music], "play", ("Brave", "Music", "Artist"))
        self.assertEqual(music.actions, [])

    def test_skip_buttons_only_affect_selected_music(self):
        music, other = Session("Music"), Session("Other")
        for action in ("next", "previous"):
            self.run_action([other, music], action, ("Brave", "Music", "Artist"))
        self.assertEqual(music.actions, ["next", "previous"])
        self.assertEqual(other.actions, [])


class Thumbnail:
    def __init__(self, data):
        self.data = data
        self.error = None
        self.extra_size = 0
        self.streams = []

    async def open_read_async(self):
        if self.error:
            raise self.error
        stream = SimpleNamespace(data=self.data, size=len(self.data) + self.extra_size, closed=False)
        stream.get_input_stream_at = lambda offset: stream
        stream.close = lambda: setattr(stream, "closed", True)
        self.streams.append(stream)
        return stream


class DataReader:
    def __init__(self, stream):
        self.stream = stream
        self.closed = False
        stream.reader = self

    async def load_async(self, size):
        return len(self.stream.data)

    def read_bytes(self, data):
        data[:] = self.stream.data

    def close(self):
        self.closed = True


class ArtworkTests(TestCase):
    def setUp(self):
        _artwork_cache.clear()
        self.key = ("Brave", "Next song", "Artist")
        self.thumbnail = Thumbnail(b"temporary browser icon")
        self.props = SimpleNamespace(thumbnail=self.thumbnail)
        self.reader_patch = patch.dict(sys.modules, {
            "winrt.windows.storage.streams": SimpleNamespace(DataReader=DataReader),
        })
        self.reader_patch.start()

    def tearDown(self):
        self.reader_patch.stop()
        _artwork_cache.clear()

    def read(self, key=None):
        return asyncio.run(read_artwork(self.props, key or self.key))

    def test_icon_is_replaced_when_cover_arrives_for_the_same_song(self):
        self.assertEqual(self.read(), b"temporary browser icon")
        self.thumbnail.data = b"actual album cover"
        self.assertEqual(self.read(), b"actual album cover")
        self.assertEqual(_artwork_cache[self.key], b"actual album cover")
        self.assertEqual(len(self.thumbnail.streams), 2)
        self.assertTrue(all(stream.closed and stream.reader.closed for stream in self.thumbnail.streams))

    def test_temporary_failure_keeps_only_the_same_songs_cover_and_retries(self):
        self.thumbnail.data = b"album cover"
        self.read()
        self.thumbnail.error = OSError("Thumbnail is being updated")
        self.assertEqual(self.read(), b"album cover")
        self.assertIsNone(self.read(("Brave", "Different song", "Artist")))
        self.thumbnail.error = None
        self.thumbnail.data = b"updated album cover"
        self.assertEqual(self.read(), b"updated album cover")

    def test_missing_thumbnail_does_not_erase_a_known_cover(self):
        self.thumbnail.data = b"album cover"
        self.read()
        self.props.thumbnail = None
        self.assertEqual(self.read(), b"album cover")
        self.assertIsNone(self.read(("Brave", "Different song", "Artist")))

    def test_incomplete_thumbnail_is_not_cached(self):
        self.thumbnail.extra_size = 100
        self.assertIsNone(self.read())
        self.assertNotIn(self.key, _artwork_cache)
        stream = self.thumbnail.streams[-1]
        self.assertTrue(stream.closed and stream.reader.closed)
        self.thumbnail.extra_size = 0
        self.thumbnail.data = b"complete album cover"
        self.assertEqual(self.read(), b"complete album cover")


if __name__ == "__main__":
    main()
