"""macOS source for media spans: Spotify and Music announce what they play.

Both post a system-wide (distributed) notification on every play, pause and track
change, also when their window is in the background. Listening needs no permission.
macOS delivers these notifications only on the main thread's run loop, so start() and
pump() must be called from the main thread; pump() is what lets them in.
"""

import sys
import traceback
from collections.abc import Callable
from typing import Any

from AppKit import NSRunningApplication
from Foundation import NSDate, NSDistributedNotificationCenter, NSObject, NSRunLoop

# notification name → (app name, bundle id)
PLAYERS: dict[str, tuple[str, str]] = {
    "com.spotify.client.PlaybackStateChanged": ("Spotify", "com.spotify.client"),
    "com.apple.Music.playerInfo": ("Music", "com.apple.Music"),
}
DELIVER_IMMEDIATELY: int = 4  # NSNotificationSuspensionBehaviorDeliverImmediately


class _Observer(NSObject):
    def announced_(self, notification: Any) -> None:
        self.callback(str(notification.name()), dict(notification.userInfo() or {}))


class MediaListener:
    def __init__(
        self,
        on_announcement: Callable[[str, str, dict[str, Any]], None],
        players: dict[str, tuple[str, str]] = PLAYERS,
    ) -> None:
        self.on_announcement: Callable[[str, str, dict[str, Any]], None] = on_announcement
        self.players: dict[str, tuple[str, str]] = players
        self._observer: Any = None


    def start(self) -> None:
        self._observer = _Observer.new()
        self._observer.callback = self._announced
        center: Any = NSDistributedNotificationCenter.defaultCenter()
        for name in self.players:
            center.addObserver_selector_name_object_suspensionBehavior_(
                self._observer, "announced:", name, None, DELIVER_IMMEDIATELY
            )


    def pump(self, seconds: float) -> None:
        """Run the main thread's run loop for up to `seconds`, delivering announcements."""
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))


    def stop(self) -> None:
        if self._observer is not None:
            NSDistributedNotificationCenter.defaultCenter().removeObserver_(self._observer)
            self._observer = None


    def _announced(self, name: str, info: dict[str, Any]) -> None:
        app_name, app_id = self.players[name]
        try:
            self.on_announcement(app_name, app_id, info)
        except Exception:
            # An exception must not escape into the Objective-C run loop.
            traceback.print_exc(file=sys.stderr)


def is_running(app_id: str) -> bool:
    return len(NSRunningApplication.runningApplicationsWithBundleIdentifier_(app_id)) > 0
