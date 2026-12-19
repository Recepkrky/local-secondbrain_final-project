"""Track the window in front and print one focus span per stretch of work.

Run from the project root:  python -m backend.activity.desktop.tracker

A platform module provides PLATFORM and four functions, called about once a second:
get_focus() -> Focus | None, idle_seconds() -> float, is_locked() -> bool and
warnings() -> list[str] (problems to report once at start, e.g. a missing permission).
"""

import argparse
import signal
import sys
from collections.abc import Callable
from datetime import datetime
from threading import Event
from types import ModuleType

from backend.activity.desktop.spans import (
    IDLE_SECONDS, MIN_SPAN_SECONDS, POLL_SECONDS, Focus, FocusSpan, SpanBuilder,
)


def load_source() -> ModuleType:
    if sys.platform == "darwin":
        from backend.activity.desktop import macos
        return macos
    if sys.platform.startswith("linux"):
        try:
            from backend.activity.desktop import linux
        except ImportError as error:
            raise SystemExit(
                "Focus spans are not available on Linux yet (backend/activity/desktop/linux.py); "
                f"the AT-SPI collector records window events: python -m backend.activity.desktop.main ({error})"
            )
        return linux
    raise SystemExit(f"Activity tracking is not supported on {sys.platform}")


def local_now() -> datetime:
    # The computer's local time with its UTC offset (e.g. +03:00): readable as local time,
    # and durations stay right across daylight saving or time zone changes.
    return datetime.now().astimezone()


class ActivityTracker:
    def __init__(
        self,
        source: ModuleType,
        on_span: Callable[[FocusSpan], None],
        builder: SpanBuilder | None = None,
        poll_seconds: float = POLL_SECONDS,
        clock: Callable[[], datetime] = local_now,
    ) -> None:
        self.source: ModuleType = source
        self.on_span: Callable[[FocusSpan], None] = on_span
        self.builder: SpanBuilder = builder or SpanBuilder(source.PLATFORM)
        self.poll_seconds: float = poll_seconds
        self.clock: Callable[[], datetime] = clock
        self._paused: Event = Event()


    def pause(self) -> None:
        """Stop sampling; the open span ends with "pause" on the tracking thread."""
        self._paused.set()


    def resume(self) -> None:
        self._paused.clear()


    @property
    def paused(self) -> bool:
        return self._paused.is_set()


    def sample(self) -> None:
        try:
            focus: Focus | None = self.source.get_focus()
            idle: float = self.source.idle_seconds()
            locked: bool = self.source.is_locked()
        except Exception as error:
            # One failed read must not stop tracking; a long outage shows up as a sleep gap.
            print(f"activity: sample skipped: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            return
        for span in self.builder.update(self.clock(), focus, idle, locked):
            self.on_span(span)


    def run(self, stop: Event) -> None:
        """Sample until `stop` is set, then report the span still open."""
        try:
            while not stop.is_set():
                if self.paused:
                    # Nothing is read while paused; closing again returns no span.
                    for span in self.builder.close(self.clock(), "pause"):
                        self.on_span(span)
                else:
                    self.sample()
                stop.wait(self.poll_seconds)
        finally:
            for span in self.builder.close(self.clock()):
                self.on_span(span)


def main() -> None:
    parser = argparse.ArgumentParser(description="Print focus spans of the window in front.")
    parser.add_argument("--idle-seconds", type=float, default=IDLE_SECONDS)
    parser.add_argument("--min-span-seconds", type=float, default=MIN_SPAN_SECONDS)
    parser.add_argument("--poll-seconds", type=float, default=POLL_SECONDS)
    args = parser.parse_args()

    source: ModuleType = load_source()
    for warning in source.warnings():
        print(f"warning: {warning}", file=sys.stderr, flush=True)

    builder = SpanBuilder(source.PLATFORM, idle_seconds=args.idle_seconds, min_span_seconds=args.min_span_seconds)
    tracker = ActivityTracker(source, lambda span: print(span.to_dict(), flush=True), builder, args.poll_seconds)
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    print("Tracking the active window. Press Ctrl+C to stop.", flush=True)
    try:
        tracker.run(stop)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
