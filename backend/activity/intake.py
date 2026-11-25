from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.database.main import Activity as ActivityRow, session, initialize_database, engine
from .model import Activity
from threading import Lock
from weakref import WeakSet

_initialized = WeakSet()
_init_lock = Lock()


def insert_activity(database: Session, activity: Activity, **references) -> None:
    if database.scalar(select(ActivityRow.id).where(ActivityRow.capture_id == activity.id)) is not None:
        return
    database.add(ActivityRow(capture_id=activity.id, source=activity.source,
        occurred_at=activity.timestamp, type=activity.event_type, application=activity.application,
        name=activity.title, data=activity.record(), classification_status='pending', **references))


def publish(activity: Activity, sessions=session) -> None:
    binding = sessions.kw["bind"]
    with _init_lock:
        if binding not in _initialized:
            initialize_database(binding)
            _initialized.add(binding)
    with sessions.begin() as database:
        insert_activity(database, activity)
