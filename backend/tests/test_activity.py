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

from backend.activity.desktop.tracker import ActivityTracker
from backend.activity.desktop.spans import Focus, FocusSpan, SpanBuilder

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


    def test_brief_focus_is_preserved(self) -> None:
        spans = self.play([(0, EDITOR), (10, BROWSER), (11, EDITOR), (30, EDITOR)])
        spans += self.builder.close(at(30))

        self.assertEqual([(s.app_name, s.started_at, s.ended_at) for s in spans],
                         [("TextEdit", at(0), at(10)), ("Safari", at(10), at(11)), ("TextEdit", at(11), at(30))])


    def test_new_title_in_the_same_app_starts_a_span(self) -> None:
        other_tab = Focus("Safari", "com.apple.Safari", 20, "Mail")
        spans = self.play([(0, BROWSER), (20, other_tab), (40, other_tab)])
        spans += self.builder.close(at(40))

        self.assertEqual([(s.window_title, s.end_reason) for s in spans],
                         [("Docs", "title_change"), ("Mail", "shutdown")])


    def test_brief_title_keeps_its_own_span(self) -> None:
        loading = Focus("Safari", "com.apple.Safari", 20, "Loading…")
        spans = self.play([(0, loading), (1, BROWSER), (30, BROWSER)])
        spans += self.builder.close(at(30))

        self.assertEqual([s.window_title for s in spans], ["Loading…", "Docs"])


    def test_an_untitled_window_of_the_same_app_continues_the_span(self) -> None:
        # A YouTube video made fullscreen: Safari's fullscreen window has no title.
        video = Focus("Safari", "com.apple.Safari", 20, "(22) AI Writes the Code - YouTube")
        fullscreen = Focus("Safari", "com.apple.Safari", 20, None)
        spans = self.play([(0, video), (40, fullscreen), (670, fullscreen), (671, video), (680, video)])
        spans += self.builder.close(at(680))

        self.assertEqual([(s.window_title, s.started_at, s.ended_at) for s in spans],
                         [(video.window_title, at(0), at(680))])


    def test_a_titled_window_takes_over_an_untitled_span(self) -> None:
        untitled = Focus("Safari", "com.apple.Safari", 20, None)
        spans = self.play([(0, untitled), (10, BROWSER), (20, BROWSER)]) + self.builder.close(at(20))

        self.assertEqual([(s.window_title, s.started_at, s.ended_at) for s in spans], [("Docs", at(0), at(20))])


    def test_an_untitled_window_of_another_app_is_a_switch(self) -> None:
        untitled = Focus("Safari", "com.apple.Safari", 20, None)
        spans = self.play([(0, EDITOR), (10, untitled), (20, untitled)]) + self.builder.close(at(20))

        self.assertEqual([(s.app_name, s.window_title, s.end_reason) for s in spans],
                         [("TextEdit", "notes.md", "switch"), ("Safari", None, "shutdown")])


    def test_five_minutes_without_input_become_an_idle_span_until_input_resumes(self) -> None:
        # Last input at 10 s; nothing until 601 s (reading, or away).
        spans = self.play([(0, EDITOR), (60, EDITOR, 50), (309, EDITOR, 299), (330, EDITOR, 320),
                           (600, EDITOR, 590), (601, EDITOR)])
        spans += self.builder.close(at(620))

        self.assertEqual([(s.kind, s.started_at, s.ended_at, s.end_reason) for s in spans], [
            ("active", at(0), at(10), "idle"),
            ("idle", at(10), at(601), "resume"),
            ("active", at(601), at(620), "shutdown"),
        ])
        self.assertEqual(spans[1].window_title, "notes.md")


    def test_a_window_change_without_input_starts_a_new_idle_span(self) -> None:
        # A window closed by itself (or a dialog appeared) while nobody touched anything.
        spans = self.play([(0, EDITOR), (310, EDITOR, 305), (400, BROWSER, 395), (401, BROWSER)])
        spans += self.builder.close(at(410))

        self.assertEqual([(s.app_name, s.kind, s.started_at, s.ended_at, s.end_reason) for s in spans], [
            ("TextEdit", "active", at(0), at(5), "idle"),
            ("TextEdit", "idle", at(5), at(400), "switch"),
            ("Safari", "idle", at(400), at(401), "resume"),
            ("Safari", "active", at(401), at(410), "shutdown"),
        ])


    def test_lock_ends_an_idle_span(self) -> None:
        spans = self.play([(0, EDITOR), (310, EDITOR, 305), (320, EDITOR, 315, True), (341, EDITOR, 336, True)])

        self.assertEqual([(s.kind, s.ended_at, s.end_reason) for s in spans],
                         [("active", at(5), "idle"), ("idle", at(320), "lock")])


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

        self.assertEqual([(s.app_name, s.end_reason) for s in spans], [("TextEdit", "no_focus"), ("Safari", "shutdown")])


    def test_to_dict(self) -> None:
        span = self.play([(0, EDITOR), (5, BROWSER)])[0]

        self.assertEqual(span.to_dict(), {
            "type": "focus_span", "kind": "active", "platform": "test", "app_name": "TextEdit",
            "app_id": "com.apple.TextEdit",
            "window_title": "notes.md", "document_path": "/Users/me/notes.md",
            "started_at": "2026-10-28T09:00:00+00:00", "ended_at": "2026-10-28T09:00:05+00:00",
            "duration_seconds": 5, "end_reason": "switch",
        })


class LinuxSourceTests(unittest.TestCase):
    def test_x11_window_switch_reaches_span_builder(self):
        from unittest.mock import Mock
        from backend.activity.desktop.linux import LinuxSource, X11Windows
        source = LinuxSource.__new__(LinuxSource)
        source.windows = windows = X11Windows.__new__(X11Windows)
        windows.root = Mock()
        windows.root.get_full_property.return_value.value = [17]
        windows.active, windows.title, windows.any_type = 1, 2, 0
        windows.display = Mock()
        window = windows.display.create_resource_object.return_value
        window.get_wm_class.side_effect = [("code", "Code"), ("firefox", "Firefox")]
        window.get_full_property.return_value.value = "Core – FAISS".encode()
        source.has_idle = True
        source.lock_service = "org.gnome.ScreenSaver"
        source.bus_error = RuntimeError
        source._read = Mock(side_effect=[False, 200, False, 0])
        spans = []
        tracker = ActivityTracker(source, spans.append, clock=iter([at(0), at(1)]).__next__)
        tracker.sample()
        tracker.sample()
        self.assertEqual(len(spans), 1)
        self.assertEqual((spans[0].platform, spans[0].window_title, spans[0].duration_seconds),
                         ("linux", "Core – FAISS", 1))
        self.assertEqual(spans[0].end_reason, "switch")

    def test_accessibility_reads_only_active_top_level_window(self):
        from unittest.mock import Mock
        from backend.activity.desktop.linux import AccessibleWindows
        windows = AccessibleWindows.__new__(AccessibleWindows)
        windows.api = SimpleNamespace(STATE_ACTIVE=1)
        inactive, active = Mock(), Mock()
        inactive.getState.return_value.contains.return_value = False
        active.getState.return_value.contains.return_value = True
        active.name = "FAISS tutorial"
        class App(list):
            name = "Firefox"
        windows.desktop = [None, App([inactive, active])]
        self.assertEqual(windows.get_focus(), Focus("Firefox", window_title="FAISS tutorial"))

    def test_locked_and_lost_lock_service_never_read_window(self):
        from unittest.mock import Mock
        from backend.activity.desktop.linux import LinuxSource
        source = LinuxSource.__new__(LinuxSource)
        source.bus_error = RuntimeError
        source._lock_state = Mock(side_effect=[True, RuntimeError("offline")])
        source.windows = Mock()
        tracker = ActivityTracker(source, self.fail)
        tracker.sample()
        tracker.sample()
        source.windows.get_focus.assert_not_called()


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
            from backend.activity.desktop import macos
        except ImportError as error:
            raise unittest.SkipTest(f"pyobjc is not installed: {error}")
        cls.macos = macos


    def setUp(self) -> None:
        self.macos._scroll_target = None
        self.macos._display_awake_at = None


    def tearDown(self) -> None:
        self.setUp()


    def test_reads_the_system_without_errors(self) -> None:
        focus = self.macos.get_focus()

        self.assertIsInstance(self.macos.idle_seconds(), float)
        self.assertIsInstance(self.macos.is_locked(), bool)
        self.assertIsInstance(self.macos.display_kept_awake(), bool)
        self.assertIsInstance(self.macos.warnings(prompt=False), list)
        if focus is not None:  # None only without a logged-in desktop session
            self.assertTrue(focus.app_name)
            self.assertIsInstance(focus.pid, int)


    def test_without_permission_accessibility_is_not_called(self) -> None:
        # Any Accessibility call from an untrusted process makes macOS show its permission dialog.
        with patch.object(self.macos.AX, "AXIsProcessTrusted", return_value=False), \
                patch.object(self.macos.AX, "AXUIElementCopyAttributeValue", side_effect=AssertionError), \
                patch.object(self.macos.AX, "AXUIElementCreateApplication", side_effect=AssertionError), \
                patch.object(self.macos.AX, "AXUIElementCopyElementAtPosition", side_effect=AssertionError):
            focus = self.macos.get_focus()

        if focus is not None:
            self.assertIsNone(focus.window_title)


    def test_scrolling_a_background_window_takes_the_attention_until_a_key_press(self) -> None:
        terminal = Focus("Terminal", "com.apple.Terminal", 1, "zsh")
        pdf = Focus("Preview", "com.apple.Preview", 2, "report.pdf", "/docs/report.pdf")
        since = {"scroll": 0.5, "action": 30.0}

        def seconds_since(event: int) -> float:
            return since["scroll"] if event == self.macos.Quartz.kCGEventScrollWheel else since["action"]

        with patch.object(self.macos, "focused_window", return_value=terminal), \
                patch.object(self.macos, "window_under_pointer", return_value=pdf), \
                patch.object(self.macos, "seconds_since", side_effect=seconds_since):
            scrolled = self.macos.get_focus()  # scrolled the PDF; the terminal keeps the focus
            since.update(scroll=40.0, action=70.0)
            reading = self.macos.get_focus()  # no input since: still the PDF
            since.update(scroll=41.0, action=0.5)
            typed = self.macos.get_focus()  # typed in the terminal

        self.assertEqual((scrolled, reading, typed), (pdf, pdf, terminal))


    def test_a_display_kept_awake_counts_as_activity(self) -> None:
        # A video plays for minutes without input; idle time then starts when it stopped.
        clock = {"now": 1000.0}
        with patch.object(self.macos, "seconds_since", return_value=400.0), \
                patch.object(self.macos.time, "time", side_effect=lambda: clock["now"]), \
                patch.object(self.macos, "display_kept_awake", return_value=True):
            watching = self.macos.idle_seconds()
        clock["now"] = 1030.0
        with patch.object(self.macos, "seconds_since", return_value=430.0), \
                patch.object(self.macos.time, "time", side_effect=lambda: clock["now"]), \
                patch.object(self.macos, "display_kept_awake", return_value=False):
            after_video = self.macos.idle_seconds()

        self.assertEqual((watching, after_video), (0.0, 30.0))


    def test_document_url_to_path(self) -> None:
        self.assertEqual(self.macos.file_path("file:///Users/me/My%20Notes.md"), "/Users/me/My Notes.md")
        self.assertIsNone(self.macos.file_path("https://example.com/a.md"))
        self.assertIsNone(self.macos.file_path(None))


if __name__ == "__main__":
    unittest.main()
