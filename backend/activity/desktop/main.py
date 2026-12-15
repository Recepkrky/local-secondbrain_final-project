import json
from datetime import datetime, timezone

import pyatspi

from backend.activity.model import Activity
from backend.activity.intake import publish


def handle_event(event):
    # Focus state changes include both gaining and losing focus.
    if (
        event.type.startswith("object:state-changed:focused")
        and not event.detail1
    ):
        return

    try:
        source = event.source
        app = source.getApplication()
        
        record = {
            "occurredAt": datetime.now(timezone.utc).isoformat(),
            "type": event.type,
            "application": app.name if app else None,
            "role": source.getRoleName(),
            "name": source.name or None,
        }

        print(json.dumps(record, ensure_ascii=False), flush=True)
        publish(Activity(source="desktop", timestamp=datetime.fromisoformat(record["occurredAt"]),
                         event_type=record["type"], application=record["application"],
                         title=record["name"], payload=record))

    except Exception as exc:
        # An element can disappear before we finish inspecting it.
        print(
            json.dumps({
                "type": "collector.error",
                "error": type(exc).__name__,
            }),
            flush=True,
        )


def main():
    pyatspi.Registry.registerEventListener(
        handle_event,
        "window:activate",
        "object:state-changed:focused",
        "object:text-changed",
        "object:selection-changed"
    )

    print("Activity tracker started. Press Ctrl+C to stop.", flush=True)

    try:
        pyatspi.Registry.start()
    except KeyboardInterrupt:
        pass
    finally:
        pyatspi.Registry.stop()


if __name__ == "__main__":
    main()
