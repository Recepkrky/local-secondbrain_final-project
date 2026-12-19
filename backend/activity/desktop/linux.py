"""Linux foreground window metadata for the shared span tracker."""
import os

from .spans import Focus


class X11Windows:
    def __init__(self):
        from Xlib import X, display, error
        self.display = display.Display()
        self.root = self.display.screen().root
        self.active = self.display.intern_atom("_NET_ACTIVE_WINDOW")
        self.title = self.display.intern_atom("_NET_WM_NAME")
        self.any_type = X.AnyPropertyType
        self.gone = error.BadWindow
        if self.root.get_full_property(self.active, self.any_type) is None:
            self.close()
            raise RuntimeError("Window manager does not expose the active window")

    def get_focus(self):
        prop = self.root.get_full_property(self.active, self.any_type)
        if prop is None or not len(prop.value) or not prop.value[0]:
            return None
        window = self.display.create_resource_object("window", int(prop.value[0]))
        try:
            names = window.get_wm_class() or ()
            title = window.get_full_property(self.title, self.any_type)
            text = title.value.decode("utf-8", "replace") if title is not None else window.get_wm_name()
        except self.gone:
            return None  # window disappeared between reads
        if not names:
            return None
        return Focus(app_name=names[-1], app_id=names[0], window_title=text or None)

    def close(self):
        self.display.close()


class AccessibleWindows:
    """Use only top-level active windows. Never inspect text fields or selection events."""
    def __init__(self):
        import pyatspi
        self.api = pyatspi
        self.desktop = pyatspi.Registry.getDesktop(0)
        if self.desktop is None or not self.desktop.childCount:
            raise RuntimeError("No AT-SPI applications are accessible in this session")

    def get_focus(self):
        for app in self.desktop:
            if app is None:
                continue
            try:
                for window in app:
                    if window is None:
                        continue
                    window.clear_cache()
                    if window.getState().contains(self.api.STATE_ACTIVE) and app.name:
                        return Focus(app_name=app.name, window_title=window.name or None)
            except Exception:
                # An application may exit during enumeration.
                continue
        return None

    def close(self):
        pass


class LinuxSource:
    PLATFORM = "linux"

    def __init__(self):
        from gi.repository import Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.flags = Gio.DBusCallFlags.NO_AUTO_START
        self.bus_error = GLib.Error
        self._warnings = []
        for service in ("org.gnome.ScreenSaver", "org.freedesktop.ScreenSaver"):
            self.lock_service = service
            try:
                self._lock_state()
                break
            except self.bus_error:
                continue
        else:
            raise RuntimeError("Cannot check screen lock status on the desktop session bus")
        self.has_idle = True
        self.idle_seconds()
        self.windows = None
        if os.getenv("DISPLAY") and os.getenv("XDG_SESSION_TYPE") != "wayland":
            try:
                self.windows = X11Windows()
            except Exception:
                self._warnings.append("X11 foreground window unavailable. Using AT-SPI.")
        if self.windows is None:
            self.windows = AccessibleWindows()
            self._warnings.append("AT-SPI can only see accessible applications.")

    def _read(self, service, path, interface, method):
        return self.bus.call_sync(service, path, interface, method, None, None,
                                  self.flags, 500, None).unpack()[0]

    def _lock_state(self):
        service = self.lock_service
        return self._read(service, "/" + service.replace(".", "/"), service, "GetActive")

    def is_locked(self):
        try:
            return self._lock_state()
        except self.bus_error:
            return True  # never sample titles when the lock service drops out

    def idle_seconds(self):
        if self.has_idle:
            service = "org.gnome.Mutter.IdleMonitor"
            try:
                return self._read(service, "/org/gnome/Mutter/IdleMonitor/Core", service, "GetIdletime") / 1000
            except self.bus_error:
                self.has_idle = False
                self._warnings.append("Idle detection unavailable. Unlocked focus time may include inactivity.")
        return 0.0

    def warnings(self):
        return self._warnings

    def get_focus(self):
        return self.windows.get_focus()

    def close(self):
        self.windows.close()
