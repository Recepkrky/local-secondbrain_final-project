"""Validated user preferences, saved atomically with owner-only permissions."""
import json
import os
import tempfile
from pathlib import Path
from threading import RLock

LOCK = RLock()
DEFAULTS = dict(workspaceName="My Core workspace", language="en", sendKey="enter",
    reducedMotion=False, filesOnly=True, model="core-balanced", creativity="Balanced",
    autoNotes=True, ambientReminders=True, memoryWindow="90d", briefEnabled=True,
    briefTime="08:30", quietEnabled=True, quietStart="22:00", quietEnd="08:00",
    desktopAlerts=False, soundCue=True, localOnly=True, graphNodeSize=2, graphGravity=5)
ENUMS = dict(language={"en","tr","de"}, sendKey={"enter","cmd-enter"},
    model={"core-fast","core-balanced","core-deep"}, creativity={"Precise","Balanced","Creative"},
    memoryWindow={"30d","90d","all"})


def path():
    return Path(os.getenv("XDG_CONFIG_HOME", str(Path.home()/".config"))) / "core" / "settings.json"


def read():
    with LOCK:
        try:
            value = json.loads(path().read_text())
        except FileNotFoundError:
            return {}
        if not isinstance(value, dict):
            raise ValueError("Invalid settings file")
        return value


def preferences():
    return {**DEFAULTS, **read().get("preferences", {})}


def update(values):
    if not isinstance(values, dict) or values.keys() - DEFAULTS.keys():
        raise ValueError("Unknown settings")
    for key, value in values.items():
        if type(value) is not type(DEFAULTS[key]):
            raise ValueError("Invalid setting type: " + key)
        if key in ("graphNodeSize", "graphGravity") and not 1 <= value <= (8 if key == "graphNodeSize" else 20):
            raise ValueError("Graph setting out of range")
        if key in ENUMS and value not in ENUMS[key]:
            raise ValueError("Invalid setting value: " + key)
        if key in ("briefTime","quietStart","quietEnd"):
            import re
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
                raise ValueError("Invalid time")
        if key == "workspaceName" and (not value.strip() or len(value) > 120):
            raise ValueError("Workspace name must contain 1–120 characters")
    with LOCK:
        document = read()
        document["preferences"] = {**DEFAULTS, **document.get("preferences", {}), **values}
        write(document)
        return document["preferences"]


def write(document):
    with LOCK:
        target = path()
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as stream:
                name = stream.name
                json.dump(document, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, target)
        finally:
            if name and os.path.exists(name):
                os.unlink(name)
