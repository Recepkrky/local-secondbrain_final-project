"""Media span tests: the rules with scripted announcements, and the macOS listener."""

import os
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.activity.desktop.media import MediaSpan, MediaTracker, Track, parse_player_info

START: datetime = datetime(2026, 10, 29, 16, 0, tzinfo=timezone.utc)
SONG_A: Track = Track("Song A", "Artist", "Album", "spotify:track:a")
SONG_B: Track = Track("Song B", "Artist", "Album", "spotify:track:b")
SPOTIFY: tuple[str, str] = ("Spotify", "com.spotify.client")
MUSIC: tuple[str, str] = ("Music", "com.apple.Music")


class MediaTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now: datetime = START
        self.running: set[str] = {SPOTIFY[1], MUSIC[1]}
        self.spans: list[MediaSpan] = []
        self.started: list[dict[str, Any]] = []
        self.tracker = MediaTracker("test", self.spans.append, lambda app_id: app_id in self.running,
                                    clock=lambda: self.now, on_playing=self.started.append)


    def at(self, seconds: float) -> None:
        self.now = START + timedelta(seconds=seconds)


    def announce(self, seconds: float, track: Track | None, state: str, player: tuple[str, str] = SPOTIFY) -> None:
        self.at(seconds)
        self.tracker.changed(*player, track, state)


    def summary(self) -> list[tuple[str | None, int, int, str]]:
        return [(s.track.title, (s.started_at - START).seconds, (s.ended_at - START).seconds, s.end_reason)
                for s in self.spans]


    def test_track_changes_pauses_and_stops_end_spans(self) -> None:
        self.announce(0, SONG_A, "playing")
        self.announce(30, SONG_A, "playing")  # the same track again, e.g. after seeking
        self.announce(200, SONG_B, "playing")
        self.announce(260, SONG_B, "paused")
        self.announce(300, SONG_B, "playing")
        self.announce(330, None, "stopped")

        self.assertEqual(self.summary(), [("Song A", 0, 200, "track_change"), ("Song B", 200, 260, "pause"),
                                          ("Song B", 300, 330, "stop")])


    def test_short_plays_are_preserved(self) -> None:
        self.announce(0, SONG_A, "playing")
        self.announce(2, SONG_B, "playing")
        self.announce(100, SONG_A, "playing")
        self.at(110)
        self.tracker.close()

        self.assertEqual(self.summary(), [("Song A", 0, 2, "track_change"), ("Song B", 2, 100, "track_change"), ("Song A", 100, 110, "shutdown")])


    def test_players_are_tracked_separately(self) -> None:
        self.announce(0, SONG_A, "playing", SPOTIFY)
        self.announce(10, SONG_B, "playing", MUSIC)
        self.announce(50, SONG_A, "paused", SPOTIFY)
        self.at(60)
        self.tracker.close()

        self.assertEqual([(s.app_name, s.track.title, s.end_reason) for s in self.spans],
                         [("Spotify", "Song A", "pause"), ("Music", "Song B", "shutdown")])


    def test_a_player_that_quits_ends_its_span(self) -> None:
        self.announce(0, SONG_A, "playing")
        self.at(40)
        self.running.discard(SPOTIFY[1])
        self.tracker.tick()

        self.assertEqual(self.summary(), [("Song A", 0, 40, "quit")])


    def test_sleep_ends_at_the_last_tick_and_playback_continues_after(self) -> None:
        self.announce(0, SONG_A, "playing")
        for second in (1, 10, 910):  # asleep between 10 and 910
            self.at(second)
            self.tracker.tick()
        self.at(950)
        self.tracker.close()

        self.assertEqual(self.summary(), [("Song A", 0, 10, "sleep"), ("Song A", 910, 950, "shutdown")])


    def test_pause_ignores_announcements_and_resume_picks_up_what_plays(self) -> None:
        self.announce(0, SONG_A, "playing")
        self.at(20)
        self.tracker.pause()
        self.announce(30, SONG_B, "playing")  # not recorded while paused, but remembered
        self.at(60)
        self.tracker.resume()
        self.at(90)
        self.tracker.close()

        self.assertEqual(self.summary(), [("Song A", 0, 20, "pause"), ("Song B", 60, 90, "shutdown")])


    def test_parse_spotify_and_music_announcements(self) -> None:
        spotify = {"Name": "Song A", "Artist": "Artist", "Album": "Album", "Track ID": "spotify:track:a",
                   "Player State": "Playing", "Duration": 215000, "Playback Position": 1.2}
        music = {"Name": "Song B", "Artist": "Artist", "Album": "Album", "PersistentID": 123456789,
                 "Player State": "Paused", "Total Time": 180000}

        self.assertEqual(parse_player_info(spotify), (SONG_A, "playing"))
        self.assertEqual(parse_player_info(music), (Track("Song B", "Artist", "Album", "123456789"), "paused"))
        self.assertEqual(parse_player_info({"Player State": "Stopped"}), (None, "stopped"))


    def test_to_dict(self) -> None:
        self.announce(0, SONG_A, "playing")
        self.announce(65, SONG_A, "paused")

        self.assertEqual(self.spans[0].to_dict(), {
            "type": "media_span", "platform": "test", "app_name": "Spotify", "app_id": "com.spotify.client",
            "title": "Song A", "artist": "Artist", "album": "Album", "track_id": "spotify:track:a",
            "started_at": "2026-10-29T16:00:00+00:00", "ended_at": "2026-10-29T16:01:05+00:00",
            "duration_seconds": 65, "end_reason": "pause",
        })


    def test_tracks_that_start_are_announced_live(self) -> None:
        self.announce(0, SONG_A, "playing")
        self.announce(30, SONG_A, "playing")  # same track again: not a new start
        self.announce(200, SONG_B, "playing")
        self.at(210)
        self.tracker.pause()
        self.at(240)
        self.tracker.resume()  # SONG_B is still the last announcement: it starts again
        for second in (241, 250, 900):  # asleep in between
            self.at(second)
            self.tracker.tick()

        self.assertEqual([(p["title"], p["started_at"]) for p in self.started], [
            ("Song A", "2026-10-29T16:00:00+00:00"), ("Song B", "2026-10-29T16:03:20+00:00"),
            ("Song B", "2026-10-29T16:04:00+00:00"), ("Song B", "2026-10-29T16:15:00+00:00"),
        ])
        self.assertEqual(self.started[0], {
            "app_name": "Spotify", "app_id": "com.spotify.client", "title": "Song A", "artist": "Artist",
            "album": "Album", "track_id": "spotify:track:a", "started_at": "2026-10-29T16:00:00+00:00", "seconds": 0,
        })


    def test_now_playing_lists_each_player_with_its_elapsed_time(self) -> None:
        self.announce(0, SONG_A, "playing", SPOTIFY)
        self.announce(10, SONG_B, "playing", MUSIC)
        self.at(70)
        playing = self.tracker.now_playing()
        self.tracker.pause()
        paused = self.tracker.now_playing()

        self.assertEqual([(p["app_name"], p["title"], p["seconds"]) for p in playing],
                         [("Spotify", "Song A", 70), ("Music", "Song B", 60)])
        self.assertEqual(paused, [])


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class MediaListenerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from backend.activity.desktop import media_macos
        except ImportError as error:
            raise unittest.SkipTest(f"pyobjc is not installed: {error}")
        cls.media_macos = media_macos


    def test_announcements_arrive_while_the_main_thread_pumps(self) -> None:
        # A name of our own, so no real Spotify listener on this computer sees the test.
        name = f"com.localsecondbrain.test.PlaybackStateChanged.{os.getpid()}"
        received: list[tuple[str, str, dict[str, Any]]] = []
        listener = self.media_macos.MediaListener(lambda *announcement: received.append(announcement),
                                                  {name: SPOTIFY})
        listener.start()
        try:
            post = ("from Foundation import NSDistributedNotificationCenter as C; "
                    "C.defaultCenter().postNotificationName_object_userInfo_deliverImmediately_("
                    f"{name!r}, None, {{'Name': 'Song A', 'Player State': 'Playing'}}, True)")
            subprocess.run([sys.executable, "-c", post], check=True, timeout=60)
            deadline = time.time() + 10
            while not received and time.time() < deadline:
                listener.pump(0.2)
        finally:
            listener.stop()

        self.assertEqual(received, [("Spotify", "com.spotify.client", {"Name": "Song A", "Player State": "Playing"})])


    def test_is_running(self) -> None:
        self.assertTrue(self.media_macos.is_running("com.apple.finder"))
        self.assertFalse(self.media_macos.is_running("com.example.not-installed"))


if __name__ == "__main__":
    unittest.main()
