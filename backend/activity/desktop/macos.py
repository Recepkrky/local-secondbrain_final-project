"""macOS source for activity tracking: the window in front, idle time and screen lock.

Window titles and document paths come from the Accessibility API, which needs the
Accessibility permission for the app that runs Python (Terminal, iTerm or VS Code while
developing): System Settings → Privacy & Security → Accessibility. Without it only the
app in front is known, read from the window list, and the Accessibility API is not called
at all: macOS answers such calls with its "would like to control this computer" dialog.
No Screen Recording permission is used.

Two cases are not "the focused window, idle when nothing is typed":
- Scrolling goes to the window under the pointer without focusing it, so after a scroll
  that window has the attention until the next key press or click.
- Watching a video needs no input. While an app keeps the display awake (video players,
  presentations, calls), the user counts as active.
"""

import time
from typing import Any
from urllib.parse import unquote, urlparse

import ApplicationServices as AX
import objc
import Quartz
from AppKit import NSRunningApplication
from Foundation import NSBundle

from backend.activity.desktop.spans import Focus

PLATFORM: str = "macos"
AX_TIMEOUT_SECONDS: float = 0.5  # an unresponsive app must not stall polling (the default is 6 s)
SCROLL_FRESH_SECONDS: float = 2  # a scroll this recent happened since the last sample
# Input that goes to the focused window; after one of these the attention is back there.
ACTION_EVENTS: tuple[int, ...] = (
    Quartz.kCGEventKeyDown, Quartz.kCGEventLeftMouseDown,
    Quartz.kCGEventRightMouseDown, Quartz.kCGEventOtherMouseDown,
)

_iokit: dict[str, Any] = {}
objc.loadBundleFunctions(
    NSBundle.bundleWithIdentifier_("com.apple.framework.IOKit"), _iokit,
    [("IOPMCopyAssertionsStatus", b"io^@")],
)

_scroll_target: Focus | None = None  # window last scrolled in, until a key press or click
_display_awake_at: float | None = None  # wall time an app last kept the display awake


def warnings(prompt: bool = True) -> list[str]:
    # With prompt=True macOS shows its permission dialog once if the app is not allowed yet.
    if AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: prompt}):
        return []
    return [
        "Accessibility permission is missing, so window titles and document paths are not recorded. "
        "Allow the app running Python (e.g. Terminal) in System Settings → Privacy & Security → "
        "Accessibility, then restart tracking."
    ]


def get_focus() -> Focus | None:
    global _scroll_target
    trusted: bool = bool(AX.AXIsProcessTrusted())
    focused: Focus | None = focused_window(trusted)

    scrolled: float = seconds_since(Quartz.kCGEventScrollWheel)
    if scrolled >= min(seconds_since(event) for event in ACTION_EVENTS):
        _scroll_target = None  # typed or clicked since the last scroll
        return focused
    if scrolled <= SCROLL_FRESH_SECONDS:
        _scroll_target = window_under_pointer(trusted) or _scroll_target
    return _scroll_target or focused


def idle_seconds() -> float:
    global _display_awake_at
    idle: float = seconds_since(Quartz.kCGAnyInputEventType)
    if display_kept_awake():
        _display_awake_at = time.time()
    if _display_awake_at is not None:
        # Idle time starts when the video stopped, not at the last key press before it.
        idle = min(idle, max(0.0, time.time() - _display_awake_at))
    return idle


def is_locked() -> bool:
    # The key is only present while the screen is locked.
    session: Any = Quartz.CGSessionCopyCurrentDictionary()
    return bool(session and session.get("CGSSessionScreenIsLocked"))


def seconds_since(event_type: int) -> float:
    return float(Quartz.CGEventSourceSecondsSinceLastEventType(Quartz.kCGEventSourceStateHIDSystemState, event_type))


def display_kept_awake() -> bool:
    # The count of "keep the display on" requests, as in `pmset -g assertions`.
    error, status = _iokit["IOPMCopyAssertionsStatus"](None)
    return error == 0 and bool(status) and int(status.get("PreventUserIdleDisplaySleep", 0)) > 0


def focused_window(trusted: bool) -> Focus | None:
    pid: int | None = focused_pid(trusted)
    if pid is None:
        return None
    window: Any = None
    if trusted:
        application: Any = application_element(pid)
        window = attribute(application, "AXFocusedWindow")
        if not titled(window):
            # A sheet or a fullscreen video may have no title of its own; the app's main
            # window can still say what it is about. Other windows are not tried: they may
            # be different pages. If none has a title, spans.py keeps the previous one.
            main: Any = attribute(application, "AXMainWindow")
            if titled(main):
                window = main
    return describe(pid, trusted, window)


def titled(window: Any) -> bool:
    return window is not None and bool(text(attribute(window, "AXTitle")))


def window_under_pointer(trusted: bool) -> Focus | None:
    point: Any = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    pid: int | None = None
    for window in on_screen_windows():
        bounds: Any = window[Quartz.kCGWindowBounds]
        if (window.get(Quartz.kCGWindowLayer) == 0
                and bounds["X"] <= point.x < bounds["X"] + bounds["Width"]
                and bounds["Y"] <= point.y < bounds["Y"] + bounds["Height"]):
            pid = int(window[Quartz.kCGWindowOwnerPID])
            break
    if pid is None:
        return None  # the desktop, the Dock or the menu bar

    window_element: Any = None
    if trusted:
        error, element = AX.AXUIElementCopyElementAtPosition(system_wide(), point.x, point.y, None)
        if error == AX.kAXErrorSuccess and element is not None:
            error, element_pid = AX.AXUIElementGetPid(element, None)
            if error == AX.kAXErrorSuccess and element_pid == pid:
                window_element = attribute(element, "AXWindow")
    return describe(pid, trusted, window_element)


def describe(pid: int, trusted: bool, window: Any) -> Focus:
    app: Any = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    name: Any = (app.localizedName() if app else None) or (
        attribute(application_element(pid), "AXTitle") if trusted else None
    )
    return Focus(
        app_name=str(name) if name else f"pid {pid}",
        app_id=str(app.bundleIdentifier()) if app and app.bundleIdentifier() else None,
        pid=pid,
        window_title=text(attribute(window, "AXTitle")) if window is not None else None,
        document_path=file_path(attribute(window, "AXDocument")) if window is not None else None,
    )


def focused_pid(trusted: bool) -> int | None:
    # NSWorkspace.frontmostApplication can go stale in a process without a Cocoa run loop,
    # so ask Accessibility (when allowed) or the window list, which are always current.
    if trusted:
        application: Any = attribute(system_wide(), "AXFocusedApplication")
        if application is not None:
            error, pid = AX.AXUIElementGetPid(application, None)
            if error == AX.kAXErrorSuccess:
                return int(pid)

    for window in on_screen_windows():
        # Layer 0 holds normal app windows, front to back; menu bar and Dock use other layers.
        if window.get(Quartz.kCGWindowLayer) == 0:
            return int(window[Quartz.kCGWindowOwnerPID])
    return None


def on_screen_windows() -> Any:
    return Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    ) or ()


def system_wide() -> Any:
    element: Any = AX.AXUIElementCreateSystemWide()
    AX.AXUIElementSetMessagingTimeout(element, AX_TIMEOUT_SECONDS)
    return element


def application_element(pid: int) -> Any:
    element: Any = AX.AXUIElementCreateApplication(pid)
    AX.AXUIElementSetMessagingTimeout(element, AX_TIMEOUT_SECONDS)
    return element


def attribute(element: Any, name: str) -> Any:
    error, value = AX.AXUIElementCopyAttributeValue(element, name, None)
    return value if error == AX.kAXErrorSuccess else None


def text(value: Any) -> str | None:
    return str(value) if value else None


def file_path(url: Any) -> str | None:
    # AXDocument is a file URL such as "file:///Users/me/My%20Notes.md".
    if not url:
        return None
    parsed = urlparse(str(url))
    return unquote(parsed.path) if parsed.scheme == "file" and parsed.path else None
