"""Activity tracking tests: span rules with scripted samples, and the macOS source when available."""

import io
import itertools
import sys
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from backend.activity_access.main import ActivityTracker
from backend.activity_access.spans import Focus, FocusSpan, SpanBuilder

START: datetime = datetime(2026, 10, 28, 9, 0, tzinfo=timezone.utc)
EDITOR: Focus = Focus("TextEdit", "com.apple.TextEdit", 10, "notes.md", "/Users/me/notes.md")
BROWSER: Focus = Focus("Safari", "com.apple.Safari", 20, "Docs")


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


class SpanBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        # Samples here are seconds apart, not one per second; only the sleep test uses the real gap.
        self.builder: SpanBuilder = SpanBuilder("test", sleep_gap_seconds=3600)


    def play(self, samples: list[tuple]) -> list[FocusSpan]:
        """samples: (second, focus) or (second, focus, idle, locked); one call per sample."""
        spans: list[FocusSpan] = []
        for sample in samples:
            second, focus, idle, locked = (*sample, 0.0, False)[:4]
            spans += self.builder.update(at(second), focus, idle, locked)
        return spans


    def test_switching_apps_ends_the_span(self) -> None:
        spans = self.play([(s, EDITOR) for s in range(11)] + [(11, BROWSER)])

        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0].app_id, "com.apple.TextEdit")
        self.assertEqual((spans[0].started_at, spans[0].ended_at), (at(0), at(11)))
        self.assertEqual(spans[0].end_reason, "switch")
        self.assertEqual(spans[0].to_dict()["duration_seconds"], 11)


    def test_passing_through_a_window_is_dropped(self) -> None:
        spans = self.play([(0, EDITOR), (10, BROWSER), (11, EDITOR), (30, EDITOR)])
        spans += self.builder.close(at(30))

        self.assertEqual([(s.app_name, s.started_at, s.ended_at) for s in spans],
                         [("TextEdit", at(0), at(10)), ("TextEdit", at(11), at(30))])


    def test_new_title_in_the_same_app_starts_a_span(self) -> None:
        other_tab = Focus("Safari", "com.apple.Safari", 20, "Mail")
        spans = self.play([(0, BROWSER), (20, other_tab), (40, other_tab)])
        spans += self.builder.close(at(40))

        self.assertEqual([(s.window_title, s.end_reason) for s in spans],
                         [("Docs", "title_change"), ("Mail", "shutdown")])


    def test_settling_title_keeps_the_start(self) -> None:
        loading = Focus("Safari", "com.apple.Safari", 20, "Loading…")
        spans = self.play([(0, loading), (1, BROWSER), (30, BROWSER)])
        spans += self.builder.close(at(30))

        self.assertEqual(len(spans), 1)
        self.assertEqual((spans[0].window_title, spans[0].started_at), ("Docs", at(0)))


    def test_idle_ends_the_span_at_the_last_input(self) -> None:
        spans = self.play([(0, EDITOR), (60, EDITOR, 50), (200, EDITOR, 130), (300, EDITOR, 230), (301, EDITOR)])
        spans += self.builder.close(at(320))

        self.assertEqual([(s.started_at, s.ended_at, s.end_reason) for s in spans],
                         [(at(0), at(70), "idle"), (at(301), at(320), "shutdown")])


    def test_lock_is_reported_after_20_seconds(self) -> None:
        held = self.play([(0, EDITOR), (20, EDITOR, 0, True), (39, EDITOR, 0, True)])
        spans = self.play([(40, EDITOR, 0, True)])

        self.assertEqual(held, [])
        self.assertEqual([(s.ended_at, s.end_reason) for s in spans], [(at(20), "lock")])


    def test_unlocking_reports_the_lock_before_the_next_span(self) -> None:
        spans = self.play([(0, EDITOR), (20, EDITOR, 0, True), (25, BROWSER), (40, BROWSER)])
        spans += self.builder.close(at(40))

        self.assertEqual([(s.app_name, s.ended_at, s.end_reason) for s in spans],
                         [("TextEdit", at(20), "lock"), ("Safari", at(40), "shutdown")])


    def test_sleep_ends_the_span_at_the_last_sample(self) -> None:
        self.builder = SpanBuilder("test")
        spans = self.play([(s, EDITOR) for s in range(0, 61, 10)] + [(900, EDITOR)])
        spans += self.builder.close(at(910))

        self.assertEqual([(s.started_at, s.ended_at, s.end_reason) for s in spans],
                         [(at(0), at(60), "sleep"), (at(900), at(910), "shutdown")])


    def test_lock_just_before_sleep_is_a_sleep(self) -> None:
        # Closing the lid: the screen locks, then the Mac sleeps a few seconds later.
        self.builder = SpanBuilder("test")
        spans = self.play([(s, EDITOR) for s in range(0, 61, 10)]
                          + [(65, EDITOR, 0, True), (66, EDITOR, 0, True), (200, EDITOR, 0, True), (210, EDITOR)])
        spans += self.builder.close(at(220))

        self.assertEqual([(s.started_at, s.ended_at, s.end_reason) for s in spans],
                         [(at(0), at(65), "sleep"), (at(210), at(220), "shutdown")])


    def test_close_reports_a_held_lock(self) -> None:
        spans = self.play([(0, EDITOR), (20, EDITOR, 0, True)]) + self.builder.close(at(25))

        self.assertEqual([(s.ended_at, s.end_reason) for s in spans], [(at(20), "lock")])


    def test_animated_symbols_in_the_title_do_not_split_the_span(self) -> None:
        titles = ["bitirme — ◐ claude — 204×63", "bitirme — ◑ claude — 204×63", "bitirme — ✳ claude — 204×63"]
        terminal = [Focus("Terminal", "com.apple.Terminal", 5, titles[s % 3]) for s in range(10)]
        spans = self.play([(s * 3, focus) for s, focus in enumerate(terminal)])
        spans += self.builder.close(at(30))

        self.assertEqual([(s.window_title, s.started_at, s.ended_at) for s in spans],
                         [(titles[0], at(0), at(30))])


    def test_window_size_and_counts_still_change_the_title(self) -> None:
        small = Focus("Terminal", "com.apple.Terminal", 5, "kisisel-bellek — 189×14")
        large = Focus("Terminal", "com.apple.Terminal", 5, "kisisel-bellek — 189×45")
        inbox = Focus("Safari", "com.apple.Safari", 20, "Gelen Kutusu (6.163) - Gmail")
        newer = Focus("Safari", "com.apple.Safari", 20, "Gelen Kutusu (6.164) - Gmail")
        spans = self.play([(0, small), (10, large), (20, inbox), (30, newer), (40, newer)])

        self.assertEqual([(s.window_title, s.end_reason) for s in spans], [
            ("kisisel-bellek — 189×14", "title_change"), ("kisisel-bellek — 189×45", "switch"),
            ("Gelen Kutusu (6.163) - Gmail", "title_change"),
        ])


    def test_excluded_apps_are_never_recorded(self) -> None:
        by_id = Focus("Some Vault", "COM.1PASSWORD.1PASSWORD", 30, "Personal")
        by_name = Focus("KeePassXC", None, 31, "Passwords.kdbx")
        spans = self.play([(0, EDITOR), (10, by_id), (20, by_name), (30, BROWSER), (40, BROWSER)])
        spans += self.builder.close(at(40))

        self.assertEqual([(s.app_name, s.ended_at) for s in spans], [("TextEdit", at(10)), ("Safari", at(40))])


    def test_unknown_focus_and_short_shutdown(self) -> None:
        spans = self.play([(0, EDITOR), (10, None), (11, BROWSER)])
        spans += self.builder.close(at(12))

        self.assertEqual([(s.app_name, s.end_reason) for s in spans], [("TextEdit", "no_focus")])


    def test_to_dict(self) -> None:
        span = self.play([(0, EDITOR), (5, BROWSER)])[0]

        self.assertEqual(span.to_dict(), {
            "type": "focus_span", "platform": "test", "app_name": "TextEdit", "app_id": "com.apple.TextEdit",
            "window_title": "notes.md", "document_path": "/Users/me/notes.md",
            "started_at": "2026-10-28T09:00:00+00:00", "ended_at": "2026-10-28T09:00:05+00:00",
            "duration_seconds": 5, "end_reason": "switch",
        })


class ActivityTrackerTests(unittest.TestCase):
    def test_run_samples_until_stopped_and_reports_the_open_span(self) -> None:
        focuses = iter([EDITOR, EDITOR, BROWSER, BROWSER])
        stop = Event()
        times = iter(at(s) for s in (0, 5, 10, 15, 20))
        spans: list[FocusSpan] = []

        def get_focus() -> Focus:
            focus = next(focuses)
            if focus is BROWSER and spans:
                stop.set()
            return focus

        source = SimpleNamespace(PLATFORM="test", get_focus=get_focus, idle_seconds=lambda: 0.0, is_locked=lambda: False)
        ActivityTracker(source, spans.append, poll_seconds=0, clock=lambda: next(times)).run(stop)

        self.assertEqual([(s.app_name, s.end_reason) for s in spans], [("TextEdit", "switch"), ("Safari", "shutdown")])


    def test_pause_ends_the_span_and_stops_reading(self) -> None:
        stop = Event()
        reads: list[int] = []
        spans: list[FocusSpan] = []
        times = (at(5 * i) for i in itertools.count())
        tracker: ActivityTracker | None = None

        def get_focus() -> Focus:
            reads.append(1)
            if len(reads) == 3:
                tracker.pause()
            return EDITOR

        def on_span(span: FocusSpan) -> None:
            spans.append(span)
            stop.set()

        source = SimpleNamespace(PLATFORM="test", get_focus=get_focus, idle_seconds=lambda: 0.0, is_locked=lambda: False)
        tracker = ActivityTracker(source, on_span, poll_seconds=0, clock=lambda: next(times))
        tracker.run(stop)

        self.assertEqual(len(reads), 3)
        self.assertEqual([(s.started_at, s.ended_at, s.end_reason) for s in spans], [(at(0), at(15), "pause")])


    def test_spans_use_local_time_with_its_offset(self) -> None:
        source = SimpleNamespace(PLATFORM="test")
        now = ActivityTracker(source, lambda span: None).clock()

        self.assertEqual(now.utcoffset(), datetime.now().astimezone().utcoffset())


    def test_failed_read_skips_the_sample(self) -> None:
        def broken() -> Focus:
            raise RuntimeError("accessibility timeout")

        source = SimpleNamespace(PLATFORM="test", get_focus=broken, idle_seconds=lambda: 0.0, is_locked=lambda: False)
        tracker = ActivityTracker(source, lambda span: None, clock=lambda: START)
        errors = io.StringIO()
        with redirect_stderr(errors):
            tracker.sample()

        self.assertIn("accessibility timeout", errors.getvalue())


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class MacOSSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from backend.activity_access import macos
        except ImportError as error:
            raise unittest.SkipTest(f"pyobjc is not installed: {error}")
        cls.macos = macos


    def test_reads_the_system_without_errors(self) -> None:
        focus = self.macos.get_focus()

        self.assertIsInstance(self.macos.idle_seconds(), float)
        self.assertIsInstance(self.macos.is_locked(), bool)
        self.assertIsInstance(self.macos.warnings(prompt=False), list)
        if focus is not None:  # None only without a logged-in desktop session
            self.assertTrue(focus.app_name)
            self.assertIsInstance(focus.pid, int)


    def test_without_permission_accessibility_is_not_called(self) -> None:
        # Any Accessibility call from an untrusted process makes macOS show its permission dialog.
        with patch.object(self.macos.AX, "AXIsProcessTrusted", return_value=False), \
                patch.object(self.macos.AX, "AXUIElementCopyAttributeValue", side_effect=AssertionError), \
                patch.object(self.macos.AX, "AXUIElementCreateApplication", side_effect=AssertionError):
            focus = self.macos.get_focus()

        if focus is not None:
            self.assertIsNone(focus.window_title)


    def test_document_url_to_path(self) -> None:
        self.assertEqual(self.macos.file_path("file:///Users/me/My%20Notes.md"), "/Users/me/My Notes.md")
        self.assertIsNone(self.macos.file_path("https://example.com/a.md"))
        self.assertIsNone(self.macos.file_path(None))


if __name__ == "__main__":
    unittest.main()
