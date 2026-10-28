"""macOS source for activity tracking: the window in front, idle time and screen lock.

Window titles and document paths come from the Accessibility API, which needs the
Accessibility permission for the app that runs Python (Terminal, iTerm or VS Code while
developing): System Settings → Privacy & Security → Accessibility. Without it only the
app in front is known, read from the window list, and the Accessibility API is not called
at all: macOS answers such calls with its "would like to control this computer" dialog.
No Screen Recording permission is used.
"""

from typing import Any
from urllib.parse import unquote, urlparse

import ApplicationServices as AX
import Quartz
from AppKit import NSRunningApplication

from backend.activity_access.spans import Focus

PLATFORM: str = "macos"
AX_TIMEOUT_SECONDS: float = 0.5  # an unresponsive app must not stall polling (the default is 6 s)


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
    trusted: bool = bool(AX.AXIsProcessTrusted())
    pid: int | None = focused_pid(trusted)
    if pid is None:
        return None

    app: Any = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    element: Any = None
    window: Any = None
    if trusted:
        element = AX.AXUIElementCreateApplication(pid)
        AX.AXUIElementSetMessagingTimeout(element, AX_TIMEOUT_SECONDS)
        window = attribute(element, "AXFocusedWindow")

    name: Any = (app.localizedName() if app else None) or (attribute(element, "AXTitle") if trusted else None)
    return Focus(
        app_name=str(name) if name else f"pid {pid}",
        app_id=str(app.bundleIdentifier()) if app and app.bundleIdentifier() else None,
        pid=pid,
        window_title=text(attribute(window, "AXTitle")) if window is not None else None,
        document_path=file_path(attribute(window, "AXDocument")) if window is not None else None,
    )


def idle_seconds() -> float:
    return float(Quartz.CGEventSourceSecondsSinceLastEventType(
        Quartz.kCGEventSourceStateHIDSystemState, Quartz.kCGAnyInputEventType
    ))


def is_locked() -> bool:
    # The key is only present while the screen is locked.
    session: Any = Quartz.CGSessionCopyCurrentDictionary()
    return bool(session and session.get("CGSSessionScreenIsLocked"))


def focused_pid(trusted: bool) -> int | None:
    # NSWorkspace.frontmostApplication can go stale in a process without a Cocoa run loop,
    # so ask Accessibility (when allowed) or the window list, which are always current.
    if trusted:
        application: Any = attribute(AX.AXUIElementCreateSystemWide(), "AXFocusedApplication")
        if application is not None:
            error, pid = AX.AXUIElementGetPid(application, None)
            if error == AX.kAXErrorSuccess:
                return int(pid)

    windows: Any = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    for window in windows or ():
        # Layer 0 holds normal app windows, front to back; menu bar and Dock use other layers.
        if window.get(Quartz.kCGWindowLayer) == 0:
            return int(window[Quartz.kCGWindowOwnerPID])
    return None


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
