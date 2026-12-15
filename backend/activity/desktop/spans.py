"""Turn once-a-second samples of the window in front into focus spans.

A focus span is an uninterrupted stretch of time in one window: the same app with the
same window title and document. Platform modules (macos.py, linux.py) only report what
is in front right now; merging, idle/lock/sleep handling and the privacy filter live
here, so every platform produces the same spans.

Spans have a kind. "active" spans have keyboard, mouse or scroll input at least every
IDLE_SECONDS. After that long without input the active span ends at the last input and
an "idle" span starts for the same window: the user may be reading or may have left,
which the computer cannot tell apart. It ends when input resumes ("resume"), so no time
is lost and the decision is left to whoever reads the history.
"""

import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

IDLE_SECONDS: float = 300  # no keyboard, mouse or scroll input for this long ends the active span
MIN_SPAN_SECONDS: float = 3  # shorter spans (alt-tab, passing through a window) are dropped
POLL_SECONDS: float = 1
SLEEP_GAP_SECONDS: float = 15  # samples this far apart mean the computer slept
# macOS locks the screen a few seconds before it sleeps; a sleep this soon after a lock
# makes that span end with "sleep". Lock spans are therefore reported up to this late.
LOCK_SLEEP_SECONDS: float = 20

# Never recorded, matched case-insensitively against the app id or the app name.
EXCLUDED_APPS: frozenset[str] = frozenset({
    "com.apple.keychainaccess", "com.apple.Passwords", "com.1password.1password",
    "com.agilebits.onepassword7", "com.bitwarden.desktop", "org.keepassxc.keepassxc",
    "com.apple.loginwindow", "com.apple.ScreenSaver.Engine",
    "keychain access", "passwords", "1password", "bitwarden", "keepassxc", "seahorse",
})


@dataclass(frozen=True)
class Focus:
    app_name: str
    app_id: str | None = None  # bundle id on macOS
    pid: int | None = None
    window_title: str | None = None
    document_path: str | None = None


    @property
    def app_key(self) -> str:
        return self.app_id or self.app_name


    @property
    def untitled(self) -> bool:
        return not title_key(self.window_title) and self.document_path is None


    def same_window(self, other: "Focus") -> bool:
        return (self.app_key, title_key(self.window_title), self.document_path) == (
            other.app_key, title_key(other.window_title), other.document_path
        )


def title_key(title: str | None) -> str | None:
    # Symbol characters (Unicode "So") are ignored: some apps animate them, like the
    # spinner in a terminal's title (◐ ◑ ✳). Sizes like 189×45 use "Sm" and still count.
    if title is None:
        return None
    return " ".join("".join(c for c in title if unicodedata.category(c) != "So").split())


@dataclass(frozen=True)
class FocusSpan:
    platform: str
    app_name: str
    app_id: str | None
    window_title: str | None
    document_path: str | None
    started_at: datetime
    ended_at: datetime
    # switch, title_change, idle, resume, lock, sleep, no_focus, pause or shutdown
    end_reason: str
    kind: str = "active"  # or "idle": no input; reading or away


    @property
    def duration_seconds(self) -> float:
        return (self.ended_at - self.started_at).total_seconds()


    def to_dict(self) -> dict[str, Any]:
        return {
            "type": "focus_span",
            "kind": self.kind,
            "platform": self.platform,
            "app_name": self.app_name,
            "app_id": self.app_id,
            "window_title": self.window_title,
            "document_path": self.document_path,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "ended_at": self.ended_at.isoformat(timespec="seconds"),
            "duration_seconds": round(self.duration_seconds),
            "end_reason": self.end_reason,
        }


class SpanBuilder:
    """Feed one sample per poll; each call returns the spans that ended with it."""

    def __init__(
        self,
        platform: str,
        idle_seconds: float = IDLE_SECONDS,
        min_span_seconds: float = MIN_SPAN_SECONDS,
        sleep_gap_seconds: float = SLEEP_GAP_SECONDS,
        lock_sleep_seconds: float = LOCK_SLEEP_SECONDS,
        excluded_apps: frozenset[str] = EXCLUDED_APPS,
    ) -> None:
        self.platform: str = platform
        self.idle_seconds: float = idle_seconds
        self.min_span_seconds: float = min_span_seconds
        self.sleep_gap_seconds: float = sleep_gap_seconds
        self.lock_sleep_seconds: float = lock_sleep_seconds
        self.excluded_apps: frozenset[str] = frozenset(app.casefold() for app in excluded_apps)

        self._focus: Focus | None = None
        self._started: datetime | None = None
        self._kind: str = "active"
        self._last_sample: datetime | None = None
        self._locked_span: FocusSpan | None = None  # ended by a lock, held to see if a sleep follows


    def update(self, now: datetime, focus: Focus | None, idle: float, locked: bool) -> list[FocusSpan]:
        ended: list[FocusSpan] = []
        last: datetime | None = self._last_sample
        self._last_sample = now
        if last is not None and (now - last).total_seconds() > self.sleep_gap_seconds:
            if self._locked_span is not None:
                ended.append(replace(self._locked_span, end_reason="sleep"))
                self._locked_span = None
            ended += self._end(last, "sleep")

        if self._locked_span is not None and (
            not locked or (now - self._locked_span.ended_at).total_seconds() >= self.lock_sleep_seconds
        ):
            ended.append(self._locked_span)
            self._locked_span = None

        if locked:
            for span in self._end(now, "lock"):
                self._locked_span = span
            return ended
        last_input: datetime = now - timedelta(seconds=idle)
        if idle >= self.idle_seconds:
            return ended + self._idle(now, focus, last_input)
        if focus is None:
            return ended + self._end(now, "no_focus")
        if self.is_excluded(focus):
            return ended + self._end(now, "switch")

        if self._kind == "idle":
            # Input again: the idle stretch ends and activity starts at that input.
            idle_started: datetime = self._started
            ended += self._end(last_input, "resume")
            self._open(focus, max(last_input, idle_started))
        elif self._focus is None:
            self._open(focus, now)
        elif not self._same_activity(focus):
            same_app: bool = focus.app_key == self._focus.app_key
            if same_app and (now - self._started).total_seconds() < self.min_span_seconds:
                # The title is still settling (a page loading, a file opening): keep the start.
                self._focus = focus
            else:
                ended += self._end(now, "title_change" if same_app else "switch")
                self._open(focus, now)
        return ended


    def in_progress(self) -> tuple[datetime, str] | None:
        """Start and kind ("active" or "idle") of the span still open, which is reported only when it ends."""
        started, kind = self._started, self._kind
        return None if started is None else (started, kind)


    def close(self, now: datetime, reason: str = "shutdown") -> list[FocusSpan]:
        held: list[FocusSpan] = [self._locked_span] if self._locked_span is not None else []
        self._locked_span = None
        return held + self._end(now, reason)


    def is_excluded(self, focus: Focus) -> bool:
        return any(name and name.casefold() in self.excluded_apps for name in (focus.app_id, focus.app_name))


    def _idle(self, now: datetime, focus: Focus | None, last_input: datetime) -> list[FocusSpan]:
        if self._kind == "active" and self._focus is not None:
            # The user stopped at their last input, not when the threshold was reached:
            # activity ends there and the idle stretch for the same window starts there.
            window: Focus = self._focus
            idle_started: datetime = max(last_input, self._started)
            ended: list[FocusSpan] = self._end(last_input, "idle")
            self._open(window, idle_started, "idle")
            return ended
        if focus is None:
            return self._end(now, "no_focus")
        if self.is_excluded(focus):
            return self._end(now, "switch")
        if self._focus is None:
            self._open(focus, now, "idle")
            return []
        if not self._same_activity(focus):
            # Another window came to the front without input (e.g. one was closed).
            ended = self._end(now, "title_change" if focus.app_key == self._focus.app_key else "switch")
            self._open(focus, now, "idle")
            return ended
        return []


    def _same_activity(self, focus: Focus) -> bool:
        """Whether `focus` continues the open span.

        A window of the same app with neither title nor document (a fullscreen video, a
        sheet, a popover) continues it and the span keeps its title. If the open span is
        the untitled one, the window that has a title takes it over, keeping the start.
        """
        if focus.same_window(self._focus):
            return True
        if focus.app_key != self._focus.app_key:
            return False
        if focus.untitled:
            return True
        if self._focus.untitled:
            self._focus = focus
            return True
        return False


    def _open(self, focus: Focus, now: datetime, kind: str = "active") -> None:
        self._focus = focus
        self._started = now
        self._kind = kind


    def _end(self, at: datetime, reason: str) -> list[FocusSpan]:
        focus: Focus | None = self._focus
        started: datetime | None = self._started
        kind: str = self._kind
        self._focus = self._started = None
        self._kind = "active"
        if focus is None or started is None:
            return []

        at = max(at, started)
        if (at - started).total_seconds() < self.min_span_seconds:
            return []
        return [FocusSpan(
            self.platform, focus.app_name, focus.app_id, focus.window_title, focus.document_path,
            started, at, reason, kind,
        )]
