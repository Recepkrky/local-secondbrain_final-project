"""Media spans: what music played in the background, one span per stretch of a track playing.

Players announce every play, pause and track change (on macOS as system notifications:
media_macos.py), whether or not their window is in front. This module turns those
announcements into spans; it does not depend on the platform. Media spans are context
("listening to X while working on report.pdf"), separate from focus spans.

Run from the project root:  python -m backend.activity.desktop.media
prints every announcement, every track that starts and every finished media span
(macOS; Ctrl+C stops it).
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from typing import Any

from backend.activity.desktop.tracker import local_now

MIN_MEDIA_SECONDS: float = 3  # shorter plays are skipped tracks
SLEEP_GAP_SECONDS: float = 15  # ticks this far apart mean the computer slept


@dataclass(frozen=True)
class Track:
    title: str | None
    artist: str | None = None
    album: str | None = None
    track_id: str | None = None  # e.g. spotify:track:…; the same id is the same track


    @property
    def key(self) -> tuple:
        return (self.track_id,) if self.track_id else (self.title, self.artist, self.album)


@dataclass(frozen=True)
class MediaSpan:
    platform: str
    app_name: str
    app_id: str
    track: Track
    started_at: datetime
    ended_at: datetime
    end_reason: str  # track_change, pause, stop, quit, sleep or shutdown


    @property
    def duration_seconds(self) -> float:
        return (self.ended_at - self.started_at).total_seconds()


    def to_dict(self) -> dict[str, Any]:
        return {
            "type": "media_span",
            "platform": self.platform,
            "app_name": self.app_name,
            "app_id": self.app_id,
            "title": self.track.title,
            "artist": self.track.artist,
            "album": self.track.album,
            "track_id": self.track.track_id,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "ended_at": self.ended_at.isoformat(timespec="seconds"),
            "duration_seconds": round(self.duration_seconds),
            "end_reason": self.end_reason,
        }


def parse_player_info(info: dict[str, Any]) -> tuple[Track | None, str]:
    """The track and state ("playing", "paused" or "stopped") in a Spotify or Music announcement.

    Both use "Name", "Artist", "Album" and "Player State"; the id is "Track ID" in Spotify
    and "PersistentID" in Music. A stop may carry no track at all.
    """
    state: str = str(info.get("Player State") or "").strip().lower()
    track_id: Any = info.get("Track ID") or info.get("PersistentID")
    title: Any = info.get("Name")
    if not title and not track_id:
        return None, state
    return Track(
        title=str(title) if title else None,
        artist=str(info["Artist"]) if info.get("Artist") else None,
        album=str(info["Album"]) if info.get("Album") else None,
        track_id=str(track_id) if track_id else None,
    ), state


@dataclass
class _Playing:
    app_name: str
    track: Track
    started: datetime


class MediaTracker:
    """Turns player announcements into media spans. Thread-safe: announcements and ticks
    come from the listener, pause/resume from the server."""

    def __init__(
        self,
        platform: str,
        on_span: Callable[[MediaSpan], None],
        is_running: Callable[[str], bool],
        clock: Callable[[], datetime] = local_now,
        min_span_seconds: float = MIN_MEDIA_SECONDS,
        sleep_gap_seconds: float = SLEEP_GAP_SECONDS,
        on_playing: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.platform: str = platform
        self.on_span: Callable[[MediaSpan], None] = on_span
        # Called when a track starts playing (as now_playing() describes it), for live display.
        self.on_playing: Callable[[dict[str, Any]], None] | None = on_playing
        self.is_running: Callable[[str], bool] = is_running
        self.clock: Callable[[], datetime] = clock
        self.min_span_seconds: float = min_span_seconds
        self.sleep_gap_seconds: float = sleep_gap_seconds

        self._lock: Lock = Lock()
        self._playing: dict[str, _Playing] = {}  # app id → what is playing now
        self._started: list[dict[str, Any]] = []  # tracks started since the last report
        # Last announcement per app, kept while paused so resume can pick it up again.
        self._last: dict[str, tuple[str, Track | None, str]] = {}
        self._paused: bool = False
        self._closed: bool = False
        self._last_tick: datetime | None = None


    def changed(self, app_name: str, app_id: str, track: Track | None, state: str) -> None:
        """A player announced a play, pause, stop or track change."""
        with self._lock:
            if self._closed:
                return
            self._last[app_id] = (app_name, track, state)
            if self._paused:
                return
            ended: list[MediaSpan] = self._apply(self.clock(), app_name, app_id, track, state)
            started: list[dict[str, Any]] = self._take_started()
        self._report(ended, started)


    def now_playing(self) -> list[dict[str, Any]]:
        """What plays right now, one entry per player; empty while paused."""
        with self._lock:
            now: datetime = self.clock()
            return [playing_dict(app_id, playing, now) for app_id, playing in self._playing.items()]


    def tick(self) -> None:
        """Call about once a second: notices sleep and players that quit without a word."""
        with self._lock:
            if self._closed:
                return
            now: datetime = self.clock()
            last, self._last_tick = self._last_tick, now
            ended: list[MediaSpan] = []
            if last is not None and (now - last).total_seconds() > self.sleep_gap_seconds:
                for app_id in list(self._playing):
                    ended += self._end(app_id, last, "sleep")
                # Players usually carry on after waking up; the next announcement corrects it.
                if not self._paused:
                    self._reopen(now)
            for app_id in list(self._playing):
                if not self.is_running(app_id):
                    ended += self._end(app_id, now, "quit")
                    self._last.pop(app_id, None)
            started: list[dict[str, Any]] = self._take_started()
        self._report(ended, started)


    def pause(self) -> None:
        with self._lock:
            self._paused = True
            now: datetime = self.clock()
            ended: list[MediaSpan] = [span for app_id in list(self._playing) for span in self._end(app_id, now, "pause")]
        self._report(ended, [])


    def resume(self) -> None:
        with self._lock:
            self._paused = False
            if not self._closed:
                self._reopen(self.clock())
            started: list[dict[str, Any]] = self._take_started()
        self._report([], started)


    def close(self, reason: str = "shutdown") -> None:
        with self._lock:
            now: datetime = self.clock()
            ended: list[MediaSpan] = [span for app_id in list(self._playing) for span in self._end(app_id, now, reason)]
            self._closed = True
        self._report(ended, [])


    def _apply(self, now: datetime, app_name: str, app_id: str, track: Track | None, state: str) -> list[MediaSpan]:
        current: _Playing | None = self._playing.get(app_id)
        if state == "playing" and track is not None:
            if current is not None and current.track.key == track.key:
                return []  # the same track announced again (e.g. after seeking)
            ended: list[MediaSpan] = self._end(app_id, now, "track_change") if current else []
            self._start(app_id, app_name, track, now)
            return ended
        if current is None:
            return []
        return self._end(app_id, now, "pause" if state == "paused" else "stop")


    def _reopen(self, now: datetime) -> None:
        """Start again what was last announced as playing (after a pause or a sleep)."""
        for app_id, (app_name, track, state) in self._last.items():
            if state == "playing" and track is not None and app_id not in self._playing and self.is_running(app_id):
                self._start(app_id, app_name, track, now)


    def _start(self, app_id: str, app_name: str, track: Track, now: datetime) -> None:
        playing: _Playing = _Playing(app_name, track, now)
        self._playing[app_id] = playing
        self._started.append(playing_dict(app_id, playing, now))


    def _take_started(self) -> list[dict[str, Any]]:
        started, self._started = self._started, []
        return started


    def _end(self, app_id: str, at: datetime, reason: str) -> list[MediaSpan]:
        current: _Playing | None = self._playing.pop(app_id, None)
        if current is None:
            return []
        at = max(at, current.started)
        if (at - current.started).total_seconds() < self.min_span_seconds:
            return []
        return [MediaSpan(self.platform, current.app_name, app_id, current.track, current.started, at, reason)]


    def _report(self, spans: list[MediaSpan], started: list[dict[str, Any]]) -> None:
        # What ended first, then what started (a track change is both).
        for span in spans:
            self.on_span(span)
        if self.on_playing is not None:
            for playing in started:
                self.on_playing(playing)


def playing_dict(app_id: str, playing: _Playing, now: datetime) -> dict[str, Any]:
    return {
        "app_name": playing.app_name,
        "app_id": app_id,
        "title": playing.track.title,
        "artist": playing.track.artist,
        "album": playing.track.album,
        "track_id": playing.track.track_id,
        "started_at": playing.started.isoformat(timespec="seconds"),
        "seconds": round((now - playing.started).total_seconds()),
    }


def main() -> None:
    if sys.platform != "darwin":
        raise SystemExit("Media tracking is only written for macOS so far (Linux: MPRIS over D-Bus)")
    from backend.activity.desktop import media_macos

    tracker: MediaTracker = MediaTracker(
        "macos", lambda span: print(span.to_dict(), flush=True), media_macos.is_running,
        on_playing=lambda playing: print({"type": "now_playing", **playing}, flush=True),
    )

    def announced(app_name: str, app_id: str, info: dict[str, Any]) -> None:
        print(f"{app_name}: {info}", flush=True)
        track, state = parse_player_info(info)
        tracker.changed(app_name, app_id, track, state)

    listener = media_macos.MediaListener(announced)
    listener.start()
    print("Listening to Spotify and Music. Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            listener.pump(1.0)  # announcements arrive on this (the main) thread
            tracker.tick()
    except KeyboardInterrupt:
        pass
    finally:
        listener.stop()
        tracker.close()


if __name__ == "__main__":
    main()
