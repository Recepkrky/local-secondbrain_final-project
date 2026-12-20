"""Persist the model choice independently of frontend browser storage."""
import json
import os
import tempfile
from pathlib import Path

def path():
    return Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "core" / "model.json"

def get():
    from backend.server import settings
    document = settings.read()
    value = document.get("modelSelection")
    if value is None:
        try:
            value = json.loads(path().read_text())
        except FileNotFoundError:
            value = {"provider": "builtin", "model": ""}
    if value.get("provider") not in ("builtin", "ollama") or not isinstance(value.get("model"), str):
        raise ValueError("Invalid saved model configuration")
    return value

def save(value):
    from backend.server import settings
    with settings.LOCK:
        document = settings.read()
        document["modelSelection"] = value
        settings.write(document)
