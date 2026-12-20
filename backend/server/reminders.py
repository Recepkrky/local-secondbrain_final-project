"""Reminders CRUD, due/missed checks, LLM email extraction, and deterministic rule suggestions.

All timestamps are stored in SQLite as UTC and returned on the protocol wire in local time with
UTC offset (`local_time`). Processed email captures (Gmail and Outlook) are recorded individually
in `runtime_state` under `reminders.email:<capture_id>` so each capture is inspected at most once
(including on parse/model failure, never retried every tick). Google Calendar and Moodle course
captures have explicit dates and produce suggestions deterministically on capture without the LLM.

Performance note: Gemma 4 E2B takes ~2–5 s per structured call on the Mac GPU, so email
extraction runs asynchronously through the shared `Queue` at `LINK` priority (behind user chat
and segment review).
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import CancelledError
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.AI.tools import Strict, structured
from backend.database.main import (
    BrowserCaptureRecord,
    BrowserResource,
    Reminder,
    ReminderSuggestion,
    RuntimeState,
)
from backend.server.history import local_time

SETTING_FROM_EMAIL = "reminders.fromEmail"
SETTING_FROM_VIDEOS = "reminders.fromVideos"
SETTING_FROM_CALENDAR = "reminders.fromCalendar"
SETTING_FROM_COURSES = "reminders.fromCourses"
PROCESSED_EMAIL_PREFIX = "reminders.email:"
EMAIL_ADAPTERS: tuple[str, ...] = ("gmail", "outlook")

DUE_CHECK_INTERVAL = 30.0
VIDEO_SCAN_INTERVAL = 6 * 3600.0
EMAIL_BACKFILL_DAYS = 14
VIDEO_WINDOW_DAYS = 30
CALENDAR_WINDOW_DAYS = 30   # an event the user opened
# A day, week or month view shows every event, recurring lectures included: from such a view only
# the coming week is suggested, so opening the calendar does not flood the suggestions list.
CALENDAR_VIEW_DAYS = 7
COURSE_WINDOW_DAYS = 120
MAX_CAPTURE_ITEMS = 200
MAX_AHEAD_DAYS = 400
MAX_IMPORT_ITEMS = 500
# An all-day reminder is announced in the morning, not at midnight.
ALL_DAY_NOTIFY_HOUR = 9
# A half-watched video is suggested only after this long without coming back to it.
CONTINUE_AFTER = timedelta(days=2)
# Sign-in and verification mails ask for nothing worth a reminder; the model does not always
# skip them, so they are not sent to it.
CODE_MAIL = re.compile(
    r"verification code|security code|sign[- ]?in code|log[- ]?in code|one[- ]time (?:pass)?code|"
    r"\botp\b|2fa|two[- ]factor|doğrulama kodu|güvenlik kodu|giriş kodu|tek kullanımlık",
    re.IGNORECASE,
)

VALID_REPEATS: tuple[str, ...] = ("once", "daily", "weekly")
WEEKDAYS: tuple[str, ...] = (
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

EMAIL_PROMPT = (
    "Extract only concrete things the user must do or attend from this email "
    "(deadlines, meetings, action items, or commitments the user made), with their date and time. "
    "Resolve relative dates such as 'tomorrow', 'Friday', 'next week', or Turkish 'yarın', 'cuma', "
    "'haftaya' against referenceDate and referenceWeekday in the payload and return date as YYYY-MM-DD "
    "(or null if no date is mentioned) and time as 24-hour HH:MM (or null). "
    "Copy quote verbatim from subject or body. "
    "Ignore newsletters, ads, verification codes, receipts, and FYI messages without an action: "
    'return {"items": []} when there is nothing concrete. '
    "At most 3 items."
)


class ReminderValidationError(ValueError):
    """Raised when a reminder request has invalid or missing parameters."""


class ExtractedItem(Strict):
    title: str = Field(min_length=1, max_length=200)
    kind: Literal["deadline", "meeting", "todo", "commitment"]
    date: str | None = Field(default=None, max_length=20)
    time: str | None = Field(default=None, max_length=16)
    quote: str = Field(min_length=1, max_length=300)

    @field_validator("title", mode="before")
    @classmethod
    def clip_title(cls, value: Any) -> Any:
        # The JSON grammar drops maxLength; clip instead of failing so temperature 0 never loops.
        return value.strip()[:200] if isinstance(value, str) else value

    @field_validator("quote", mode="before")
    @classmethod
    def clip_quote(cls, value: Any) -> Any:
        return value.strip()[:300] if isinstance(value, str) else value

    @field_validator("date", mode="before")
    @classmethod
    def clip_date(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped[:20] if stripped else None
        return value

    @field_validator("time", mode="before")
    @classmethod
    def clip_time(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped[:16] if stripped else None
        return value


class Extraction(Strict):
    items: list[ExtractedItem] = Field(default_factory=list, max_length=3)

    @field_validator("items", mode="before")
    @classmethod
    def clip_items(cls, value: Any) -> Any:
        return value[:3] if isinstance(value, list) else value


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _local_tz(override: tzinfo | None = None) -> tzinfo:
    return override if override is not None else datetime.now().astimezone().tzinfo or timezone.utc


def _norm_ws(text: str) -> str:
    return " ".join(text.split())


def _wire_time(value: datetime | None, local_tz: tzinfo | None = None) -> str | None:
    if value is None:
        return None
    if local_tz is None:
        return local_time(value)
    return _utc(value).astimezone(local_tz).isoformat(timespec="seconds")


def reminder_dict(row: Reminder, local_tz: tzinfo | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "note": row.note,
        "due": _wire_time(row.due_at, local_tz),
        "allDay": bool(row.all_day),
        "repeat": row.repeat,
        "status": row.status,
        "doneAt": _wire_time(row.done_at, local_tz),
        "notifiedAt": _wire_time(row.notified_at, local_tz),
        "sourceKind": row.source_kind,
        "sourceRef": row.source_ref,
        "sourceQuote": row.source_quote,
        "createdAt": _wire_time(row.created_at, local_tz),
        "updatedAt": _wire_time(row.updated_at, local_tz),
    }


def suggestion_dict(row: ReminderSuggestion, local_tz: tzinfo | None = None) -> dict[str, Any]:
    ref = row.source_ref or {}
    source_title = ""
    if isinstance(ref, dict):
        if row.source_kind == "calendar":
            source_title = str(ref.get("title") or row.title or "")
        elif row.source_kind == "course":
            source_title = str(ref.get("course") or ref.get("activity") or "")
        else:
            source_title = str(ref.get("subject") or ref.get("videoTitle") or "")
    return {
        "id": row.id,
        "title": row.title,
        "note": row.note,
        "due": _wire_time(row.due_at, local_tz),
        "allDay": bool(row.all_day),
        "repeat": row.repeat,
        "kind": row.kind,
        "sourceKind": row.source_kind,
        "sourceRef": row.source_ref,
        "sourceQuote": row.source_quote,
        "sourceTitle": source_title,
        "status": row.status,
        "decidedAt": _wire_time(row.decided_at, local_tz),
        "reminderId": row.reminder_id,
        "createdAt": _wire_time(row.created_at, local_tz),
    }


def _validate_id(value: Any, name: str = "id") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ReminderValidationError(f"{name} must be a positive whole number")
    return value


def _validate_title(value: Any) -> str:
    if not isinstance(value, str):
        raise ReminderValidationError("title must be a non-empty string")
    title = value.strip()
    if not title or len(title) > 200:
        raise ReminderValidationError("title must be 1 to 200 characters")
    return title


def _validate_note(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ReminderValidationError("note must be a string")
    if len(value) > 2000:
        raise ReminderValidationError("note must be at most 2000 characters")
    return value


def _validate_repeat(value: Any) -> str:
    if value is None:
        return "once"
    if not isinstance(value, str) or value not in VALID_REPEATS:
        raise ReminderValidationError("repeat must be 'once', 'daily', or 'weekly'")
    return value


def _validate_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ReminderValidationError(f"{name} must be true or false")
    return value


def _parse_local_date(value: Any, name: str) -> date:
    if not isinstance(value, str) or not DATE_RE.match(value.strip()):
        raise ReminderValidationError(f"{name} must be an ISO date (YYYY-MM-DD)")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as error:
        raise ReminderValidationError(f"{name} is not a valid calendar date") from error


def parse_due(
    value: Any, all_day: Any = None, local_tz: tzinfo | None = None,
) -> tuple[datetime | None, bool]:
    if all_day is not None and type(all_day) is not bool:
        raise ReminderValidationError("allDay must be true or false")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, bool(all_day) if all_day is not None else False
    if not isinstance(value, str):
        raise ReminderValidationError("due must be an ISO date or datetime string, or null")
    raw = value.strip()
    tz = _local_tz(local_tz)
    if DATE_RE.match(raw):
        try:
            parsed_date = date.fromisoformat(raw)
        except ValueError as error:
            raise ReminderValidationError("due is not a valid date") from error
        dt = datetime(parsed_date.year, parsed_date.month, parsed_date.day, 0, 0, 0, tzinfo=tz)
        return dt.astimezone(timezone.utc), True if all_day is None else bool(all_day)
    try:
        parsed_dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as error:
        raise ReminderValidationError("due must be a valid ISO date or datetime") from error
    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=tz)
    return parsed_dt.astimezone(timezone.utc), False if all_day is None else bool(all_day)


# --- settings ---

def _setting_bool(db: Session, key: str, default: bool = True) -> bool:
    row = db.get(RuntimeState, key)
    if row is None or type(row.value) is not bool:
        return default
    return row.value


def get_settings(sessions: sessionmaker[Session]) -> dict[str, bool]:
    with sessions() as db:
        return {
            "fromEmail": _setting_bool(db, SETTING_FROM_EMAIL, True),
            "fromVideos": _setting_bool(db, SETTING_FROM_VIDEOS, True),
            "fromCalendar": _setting_bool(db, SETTING_FROM_CALENDAR, True),
            "fromCourses": _setting_bool(db, SETTING_FROM_COURSES, True),
        }


def set_settings(sessions: sessionmaker[Session], params: dict[str, Any]) -> dict[str, bool]:
    updates: dict[str, bool] = {}
    for param, key in (
        ("fromEmail", SETTING_FROM_EMAIL),
        ("fromVideos", SETTING_FROM_VIDEOS),
        ("fromCalendar", SETTING_FROM_CALENDAR),
        ("fromCourses", SETTING_FROM_COURSES),
    ):
        if param in params:
            updates[key] = _validate_bool(params[param], param)
    if not updates:
        raise ReminderValidationError("Provide at least one of fromEmail, fromVideos, fromCalendar, or fromCourses")
    with sessions.begin() as db:
        for key, value in updates.items():
            db.merge(RuntimeState(key=key, value=value))
    return get_settings(sessions)


# --- CRUD ---

def list_reminders(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    include_done = params.get("includeDone", False)
    _validate_bool(include_done, "includeDone")
    raw_from = params.get("from")
    raw_to = params.get("to")
    tz = _local_tz(local_tz)
    start_utc: datetime | None = None
    end_utc: datetime | None = None
    if raw_from is not None:
        start_day = _parse_local_date(raw_from, "from")
        start_utc = datetime(start_day.year, start_day.month, start_day.day, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    if raw_to is not None:
        end_day = _parse_local_date(raw_to, "to") + timedelta(days=1)
        end_utc = datetime(end_day.year, end_day.month, end_day.day, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    if start_utc is not None and end_utc is not None and start_utc >= end_utc:
        raise ReminderValidationError("from must be on or before to")

    query = select(Reminder)
    if not include_done:
        query = query.where(Reminder.status == "active")
    if start_utc is not None:
        query = query.where(Reminder.due_at.is_not(None), Reminder.due_at >= start_utc)
    if end_utc is not None:
        query = query.where(Reminder.due_at.is_not(None), Reminder.due_at < end_utc)
    query = query.order_by(Reminder.due_at.is_(None), Reminder.due_at.asc(), Reminder.id.asc())

    with sessions() as db:
        rows = list(db.scalars(query))
        return {"reminders": [reminder_dict(row, local_tz) for row in rows]}


def create_reminder(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    title = _validate_title(params.get("title"))
    note = _validate_note(params.get("note"))
    due_at, all_day = parse_due(params.get("due"), params.get("allDay"), local_tz=local_tz)
    repeat = _validate_repeat(params.get("repeat"))
    stamp = _utc(now or datetime.now(timezone.utc))

    with sessions.begin() as db:
        row = Reminder(
            title=title, note=note, due_at=due_at, all_day=all_day, repeat=repeat,
            status="active", source_kind="manual", created_at=stamp, updated_at=stamp,
        )
        db.add(row)
        db.flush()
        return {"reminder": reminder_dict(row, local_tz)}


def update_reminder(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    reminder_id = _validate_id(params.get("id"))
    stamp = _utc(now or datetime.now(timezone.utc))

    with sessions.begin() as db:
        row = db.get(Reminder, reminder_id)
        if row is None:
            raise ReminderValidationError(f"Unknown reminder {reminder_id}")
        if "title" in params:
            row.title = _validate_title(params["title"])
        if "note" in params:
            row.note = _validate_note(params["note"])
        if "repeat" in params:
            row.repeat = _validate_repeat(params["repeat"])
        if "due" in params:
            all_day_param = params.get("allDay") if "allDay" in params else None
            new_due, new_all_day = parse_due(params["due"], all_day_param, local_tz=local_tz)
            prev_due = _utc(row.due_at) if row.due_at is not None else None
            if new_due != prev_due:
                row.notified_at = None
            row.due_at = new_due
            row.all_day = new_all_day
        elif "allDay" in params:
            row.all_day = _validate_bool(params["allDay"], "allDay")
        row.updated_at = stamp
        db.flush()
        return {"reminder": reminder_dict(row, local_tz)}


def _advance_repeat(due_at: datetime | None, repeat: str, now: datetime, local_tz: tzinfo | None) -> datetime:
    tz = _local_tz(local_tz)
    base_local = _utc(due_at or now).astimezone(tz)
    delta_days = 1 if repeat == "daily" else 7
    next_date = base_local.date() + timedelta(days=delta_days)
    # Completed late (e.g. a daily reminder after five days): skip the occurrences already past.
    while datetime.combine(next_date, base_local.time(), tzinfo=tz) <= _utc(now).astimezone(tz):
        next_date += timedelta(days=delta_days)
    next_local = datetime.combine(next_date, base_local.time(), tzinfo=tz)
    return next_local.astimezone(timezone.utc)


def complete_reminder(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    reminder_id = _validate_id(params.get("id"))
    done = _validate_bool(params.get("done"), "done")
    stamp = _utc(now or datetime.now(timezone.utc))

    with sessions.begin() as db:
        row = db.get(Reminder, reminder_id)
        if row is None:
            raise ReminderValidationError(f"Unknown reminder {reminder_id}")
        if done:
            if row.repeat in ("daily", "weekly"):
                row.due_at = _advance_repeat(row.due_at, row.repeat, stamp, local_tz)
                row.status = "active"
                row.done_at = None
                row.notified_at = None
            else:
                row.status = "done"
                row.done_at = stamp
        else:
            row.status = "active"
            row.done_at = None
            row.notified_at = None
        row.updated_at = stamp
        db.flush()
        return {"reminder": reminder_dict(row, local_tz)}


def delete_reminder(sessions: sessionmaker[Session], params: dict[str, Any]) -> dict[str, Any]:
    reminder_id = _validate_id(params.get("id"))
    with sessions.begin() as db:
        row = db.get(Reminder, reminder_id)
        if row is None:
            raise ReminderValidationError(f"Unknown reminder {reminder_id}")
        db.delete(row)
    return {"deleted": True, "id": reminder_id}


def import_reminders(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    items = params.get("items")
    if not isinstance(items, list) or len(items) > MAX_IMPORT_ITEMS:
        raise ReminderValidationError(f"items must be a list of at most {MAX_IMPORT_ITEMS} reminders")
    stamp = _utc(now or datetime.now(timezone.utc))
    tz = _local_tz(local_tz)
    imported = 0
    skipped = 0

    with sessions.begin() as db:
        existing_keys: set[tuple[str, str | None, str, str]] = {
            (r.title, _utc(r.due_at).isoformat() if r.due_at is not None else None, r.repeat, r.note)
            for r in db.scalars(select(Reminder))
        }
        for raw in items:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            raw_title = raw.get("title")
            if not isinstance(raw_title, str) or not raw_title.strip():
                skipped += 1
                continue
            title = raw_title.strip()[:200]
            note = str(raw.get("note") or "").strip()[:2000]
            raw_repeat = str(raw.get("repeat") or "once").strip().lower()
            repeat = raw_repeat if raw_repeat in VALID_REPEATS else "once"
            done = bool(raw.get("done", False))

            due_at: datetime | None = None
            all_day = False
            raw_due = raw.get("due")
            raw_date = raw.get("date")
            raw_time = raw.get("time")
            if isinstance(raw_due, str) and raw_due.strip():
                try:
                    due_at, all_day = parse_due(raw_due, raw.get("allDay"), local_tz=tz)
                except ReminderValidationError:
                    due_at = None
            elif isinstance(raw_date, str) and DATE_RE.match(raw_date.strip()):
                try:
                    parsed_date = date.fromisoformat(raw_date.strip())
                    if isinstance(raw_time, str) and TIME_RE.match(raw_time.strip()):
                        hh, mm = (int(part) for part in raw_time.strip().split(":"))
                        due_at = datetime(
                            parsed_date.year, parsed_date.month, parsed_date.day, hh, mm, tzinfo=tz,
                        ).astimezone(timezone.utc)
                        all_day = False
                    else:
                        due_at = datetime(
                            parsed_date.year, parsed_date.month, parsed_date.day, 0, 0, tzinfo=tz,
                        ).astimezone(timezone.utc)
                        all_day = True
                except ValueError:
                    due_at = None

            key = (title, due_at.isoformat() if due_at is not None else None, repeat, note)
            if key in existing_keys:
                skipped += 1
                continue
            existing_keys.add(key)
            db.add(Reminder(
                title=title, note=note, due_at=due_at, all_day=all_day, repeat=repeat,
                status="done" if done else "active",
                done_at=stamp if done else None,
                notified_at=stamp if done else None,
                source_kind="import", created_at=stamp, updated_at=stamp,
            ))
            imported += 1
    return {"imported": imported, "skipped": skipped}


# --- Suggestions CRUD ---

def list_suggestions(
    sessions: sessionmaker[Session], *, local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    with sessions() as db:
        rows = list(db.scalars(
            select(ReminderSuggestion)
            .where(ReminderSuggestion.status == "pending")
            .order_by(ReminderSuggestion.created_at.desc(), ReminderSuggestion.id.desc())
        ))
        return {"suggestions": [suggestion_dict(row, local_tz) for row in rows]}


def accept_suggestion(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    suggestion_id = _validate_id(params.get("id"))
    stamp = _utc(now or datetime.now(timezone.utc))

    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        suggestion = db.get(ReminderSuggestion, suggestion_id)
        if suggestion is None:
            raise ReminderValidationError(f"Unknown suggestion {suggestion_id}")
        if suggestion.status != "pending":
            raise ReminderValidationError(f"Suggestion {suggestion_id} is already {suggestion.status}")

        title = _validate_title(params["title"]) if "title" in params else suggestion.title
        note = _validate_note(params["note"]) if "note" in params else suggestion.note
        repeat = _validate_repeat(params["repeat"]) if "repeat" in params else suggestion.repeat
        if "due" in params:
            all_day_param = params.get("allDay") if "allDay" in params else None
            due_at, all_day = parse_due(params["due"], all_day_param, local_tz=local_tz)
        else:
            due_at = _utc(suggestion.due_at) if suggestion.due_at is not None else None
            all_day = _validate_bool(params["allDay"], "allDay") if "allDay" in params else bool(suggestion.all_day)

        reminder = Reminder(
            title=title, note=note, due_at=due_at, all_day=all_day, repeat=repeat,
            status="active", source_kind=suggestion.source_kind, source_ref=suggestion.source_ref,
            source_quote=suggestion.source_quote, created_at=stamp, updated_at=stamp,
        )
        db.add(reminder)
        db.flush()

        suggestion.status = "accepted"
        suggestion.decided_at = stamp
        suggestion.reminder_id = reminder.id
        db.flush()
        return {
            "reminder": reminder_dict(reminder, local_tz),
            "suggestion": suggestion_dict(suggestion, local_tz),
        }


def dismiss_suggestion(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    suggestion_id = _validate_id(params.get("id"))
    stamp = _utc(now or datetime.now(timezone.utc))

    with sessions.begin() as db:
        suggestion = db.get(ReminderSuggestion, suggestion_id)
        if suggestion is None:
            raise ReminderValidationError(f"Unknown suggestion {suggestion_id}")
        if suggestion.status != "pending":
            raise ReminderValidationError(f"Suggestion {suggestion_id} is already {suggestion.status}")
        suggestion.status = "dismissed"
        suggestion.decided_at = stamp
        db.flush()
        return {"suggestion": suggestion_dict(suggestion, local_tz)}


# --- Due & missed reminders ---

def check_due_reminders(
    sessions: sessionmaker[Session],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> list[dict[str, Any]]:
    """Find active reminders with due_at <= now and notified_at IS NULL, mark notified, and return them."""
    stamp = _utc(now or datetime.now(timezone.utc))
    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        due_rows = [row for row in db.scalars(
            select(Reminder)
            .where(Reminder.status == "active", Reminder.due_at.is_not(None),
                   Reminder.due_at <= stamp, Reminder.notified_at.is_(None))
            .order_by(Reminder.due_at.asc(), Reminder.id.asc())
        ) if _announce_at(row) <= stamp]
        if not due_rows:
            return []
        for row in due_rows:
            row.notified_at = stamp
        db.flush()
        return [reminder_dict(row, local_tz) for row in due_rows]


def _announce_at(row: Reminder) -> datetime:
    due = _utc(row.due_at)
    return due + timedelta(hours=ALL_DAY_NOTIFY_HOUR) if row.all_day else due


def overdue_reminders(
    sessions: sessionmaker[Session],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    """Announced but not done: the app shows these when it connects, since the reminders.due
    event of startup may come before the window listens (or the window was reloaded)."""
    stamp = _utc(now or datetime.now(timezone.utc))
    with sessions() as db:
        rows = [row for row in db.scalars(
            select(Reminder)
            .where(Reminder.status == "active", Reminder.due_at.is_not(None),
                   Reminder.due_at <= stamp, Reminder.notified_at.is_not(None))
            .order_by(Reminder.due_at.asc(), Reminder.id.asc())
        ) if _announce_at(row) <= stamp]
        return {"reminders": [reminder_dict(row, local_tz) for row in rows]}


# --- Email extraction (LLM, queued) ---

def _capture_meta(
    capture: BrowserCaptureRecord, resource: BrowserResource | None,
) -> tuple[str, str, dict[str, Any], str]:
    raw = capture.data if isinstance(capture.data, dict) else {}
    adapter = str(raw.get("adapter") or (resource.adapter if resource else ""))
    ctype = str(raw.get("type") or (resource.type if resource else ""))
    payload = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    title = str(raw.get("title") or (resource.title if resource else ""))
    return adapter, ctype, payload, title


def is_email_capture(sessions: sessionmaker[Session], capture_id: str) -> bool:
    with sessions() as db:
        if not _setting_bool(db, SETTING_FROM_EMAIL, True):
            return False
        if db.get(RuntimeState, f"{PROCESSED_EMAIL_PREFIX}{capture_id}") is not None:
            return False
        capture = db.get(BrowserCaptureRecord, capture_id)
        if capture is None:
            return False
        resource = db.get(BrowserResource, capture.resource_id)
        adapter, ctype, _, _ = _capture_meta(capture, resource)
        return adapter in EMAIL_ADAPTERS and ctype in ("email_viewed", "email_send_clicked")


def unprocessed_email_capture_ids(
    sessions: sessionmaker[Session], *, now: datetime | None = None, days: int = EMAIL_BACKFILL_DAYS,
) -> list[str]:
    stamp = _utc(now or datetime.now(timezone.utc))
    cutoff = stamp - timedelta(days=days)
    with sessions() as db:
        if not _setting_bool(db, SETTING_FROM_EMAIL, True):
            return []
        processed = {
            key[len(PROCESSED_EMAIL_PREFIX):]
            for key in db.scalars(
                select(RuntimeState.key).where(RuntimeState.key.like(f"{PROCESSED_EMAIL_PREFIX}%"))
            )
        }
        rows = db.execute(
            select(BrowserCaptureRecord, BrowserResource)
            .join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
            .where(BrowserResource.adapter.in_(EMAIL_ADAPTERS), BrowserCaptureRecord.occurred_at >= cutoff)
            .order_by(BrowserCaptureRecord.occurred_at.desc())
        ).all()
        pending: list[str] = []
        for capture, resource in rows:
            if capture.id in processed:
                continue
            adapter, ctype, _, _ = _capture_meta(capture, resource)
            if adapter in EMAIL_ADAPTERS and ctype in ("email_viewed", "email_send_clicked"):
                pending.append(capture.id)
        return pending


def _record_email_processed(
    db: Session, capture_id: str, *, status: str, stamp: datetime,
    created: int = 0, error: str | None = None, message_id: str | None = None,
) -> None:
    value: dict[str, Any] = {"status": status, "at": stamp.isoformat(timespec="seconds"), "created": created}
    if message_id:
        value["messageId"] = message_id
    if error:
        value["error"] = error[:200]
    db.merge(RuntimeState(key=f"{PROCESSED_EMAIL_PREFIX}{capture_id}", value=value))


def extract_email_suggestions(
    job: Any,
    sessions: sessionmaker[Session],
    capture_id: str,
    *,
    generate: Callable[..., Any] = structured,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, Any]:
    """Extract reminder suggestions from one Gmail or Outlook capture via the local LLM."""
    job.check("Reading email capture")
    tz = _local_tz(local_tz)
    stamp = _utc(now or datetime.now(timezone.utc))

    with sessions() as db:
        if not _setting_bool(db, SETTING_FROM_EMAIL, True):
            return {"processed": False, "created": 0, "skipped": "disabled"}
        if db.get(RuntimeState, f"{PROCESSED_EMAIL_PREFIX}{capture_id}") is not None:
            return {"processed": False, "created": 0, "skipped": "already_processed"}
        capture = db.get(BrowserCaptureRecord, capture_id)
        if capture is None:
            return {"processed": False, "created": 0, "skipped": "missing"}
        resource = db.get(BrowserResource, capture.resource_id)
        adapter, ctype, email_data, fallback_title = _capture_meta(capture, resource)
        if adapter not in EMAIL_ADAPTERS or ctype not in ("email_viewed", "email_send_clicked"):
            return {"processed": False, "created": 0, "skipped": "not_email"}

        occurred_utc = _utc(capture.occurred_at)
        subject = str(email_data.get("subject") or fallback_title or "").strip()
        body = str(email_data.get("body") or "")
        sender = str(email_data.get("sender") or email_data.get("to") or "").strip()
        message_id = str(email_data.get("messageId") or capture.id).strip() or capture.id

    if not subject and not body.strip():
        with sessions.begin() as db:
            _record_email_processed(db, capture_id, status="ok", stamp=stamp, created=0)
        return {"processed": True, "created": 0}
    if CODE_MAIL.search(subject):
        with sessions.begin() as db:
            _record_email_processed(db, capture_id, status="skipped", stamp=stamp, error="verification mail")
        return {"processed": True, "created": 0, "skipped": "verification_mail"}
    # The same mail opened again is a new capture: one model call per message is enough.
    if message_id != capture_id:
        with sessions() as db:
            seen = db.scalar(select(RuntimeState.key).where(
                RuntimeState.key.like(f"{PROCESSED_EMAIL_PREFIX}%"),
                func.json_extract(RuntimeState.value, "$.messageId") == message_id,
            ).limit(1))
        if seen is not None:
            with sessions.begin() as db:
                _record_email_processed(db, capture_id, status="skipped", stamp=stamp,
                                        error="message already read", message_id=message_id)
            return {"processed": True, "created": 0, "skipped": "same_message"}

    ref_local = occurred_utc.astimezone(tz)
    payload = {
        "source": "sent_email" if ctype == "email_send_clicked" else "received_email",
        "subject": subject[:300],
        "sender": sender[:200],
        "referenceDate": ref_local.date().isoformat(),
        "referenceWeekday": WEEKDAYS[ref_local.weekday()],
        "referenceTime": ref_local.strftime("%H:%M"),
        "body": body[:2500],
    }

    job.check("Extracting reminders from email")
    try:
        result = generate(EMAIL_PROMPT, payload, Extraction, tokens=320)
        if not isinstance(result, Extraction):
            result = Extraction.model_validate(result)
    except CancelledError:
        raise
    except (ValidationError, ValueError, RuntimeError, FileNotFoundError, TypeError) as error:
        with sessions.begin() as db:
            _record_email_processed(
                db, capture_id, status="error", stamp=stamp,
                error=f"{type(error).__name__}: {error}", message_id=message_id,
            )
        return {"processed": True, "created": 0, "error": type(error).__name__}

    job.check("Validating extracted reminders")
    haystack_norm = _norm_ws(f"{subject}\n{body}")
    source_kind = "email_sent" if ctype == "email_send_clicked" else "email"
    source_ref: dict[str, Any] = {
        "table": "browser_captures",
        "id": capture_id,
        "adapter": adapter,
        "messageId": message_id,
        "subject": subject[:200],
        "sender": sender[:200],
    }

    validated: list[dict[str, Any]] = []
    for item in result.items:
        norm_quote = _norm_ws(item.quote)
        if not norm_quote or norm_quote not in haystack_norm:
            continue

        parsed_date: date | None = None
        if item.date is not None:
            if not DATE_RE.match(item.date):
                continue
            try:
                parsed_date = date.fromisoformat(item.date)
            except ValueError:
                continue
            delta_days = (parsed_date - ref_local.date()).days
            # Not before the mail was read, nor before today (the backfill reads older mails).
            if delta_days < 0 or delta_days > MAX_AHEAD_DAYS or parsed_date < stamp.astimezone(tz).date():
                continue

        parsed_time: time | None = None
        if item.time is not None:
            match = TIME_RE.match(item.time)
            if not match:
                continue
            parsed_time = time(int(match.group(1)), int(match.group(2)))

        due_at: datetime | None = None
        all_day = False
        if parsed_date is not None:
            if parsed_time is not None:
                due_at = datetime.combine(parsed_date, parsed_time, tzinfo=tz).astimezone(timezone.utc)
                all_day = False
                if due_at <= stamp:  # earlier today: already over
                    continue
            else:
                due_at = datetime.combine(parsed_date, time(0, 0), tzinfo=tz).astimezone(timezone.utc)
                all_day = True

        title = item.title.strip()[:200]
        if not title:
            continue
        due_part = parsed_date.isoformat() if parsed_date is not None else "nodate"
        dedupe_key = f"email:{message_id}:{_norm_ws(title).lower()}:{due_part}"
        validated.append({
            "title": title,
            "kind": item.kind,
            "due_at": due_at,
            "all_day": all_day,
            "quote": item.quote.strip()[:300],
            "dedupe_key": dedupe_key,
        })

    created = 0
    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if db.get(RuntimeState, f"{PROCESSED_EMAIL_PREFIX}{capture_id}") is not None:
            return {"processed": False, "created": 0, "skipped": "already_processed"}
        seen_keys: set[str] = set()
        for entry in validated:
            key = entry["dedupe_key"]
            if key in seen_keys:
                continue
            seen_keys.add(key)
            if db.scalar(select(ReminderSuggestion.id).where(ReminderSuggestion.dedupe_key == key)) is not None:
                continue
            db.add(ReminderSuggestion(
                title=entry["title"],
                note="",
                due_at=entry["due_at"],
                all_day=entry["all_day"],
                repeat="once",
                kind=entry["kind"],
                source_kind=source_kind,
                source_ref=source_ref,
                source_quote=entry["quote"],
                status="pending",
                dedupe_key=key,
                created_at=stamp,
            ))
            created += 1
        _record_email_processed(db, capture_id, status="ok", stamp=stamp, created=created,
                                message_id=message_id)
    return {"processed": True, "created": created}


# --- YouTube rule suggestions (no LLM) ---

def _coming_saturday_10am(now_local: datetime, tz: tzinfo) -> datetime:
    days_ahead = (5 - now_local.weekday()) % 7
    candidate_date = now_local.date() + timedelta(days=days_ahead)
    candidate = datetime(candidate_date.year, candidate_date.month, candidate_date.day, 10, 0, tzinfo=tz)
    if candidate <= now_local:
        candidate_date = candidate_date + timedelta(days=7)
        candidate = datetime(candidate_date.year, candidate_date.month, candidate_date.day, 10, 0, tzinfo=tz)
    return candidate.astimezone(timezone.utc)


def _format_mmss(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def generate_video_suggestions(
    sessions: sessionmaker[Session],
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> int:
    """Create YouTube watch-later backlog and continue-watching suggestions without using the LLM."""
    tz = _local_tz(local_tz)
    stamp = _utc(now or datetime.now(timezone.utc))
    now_local = stamp.astimezone(tz)
    cutoff = stamp - timedelta(days=VIDEO_WINDOW_DAYS)

    with sessions() as db:
        if not _setting_bool(db, SETTING_FROM_VIDEOS, True):
            return 0
        rows = db.execute(
            select(BrowserCaptureRecord, BrowserResource)
            .join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
            .where(
                BrowserResource.adapter == "youtube",
                BrowserCaptureRecord.occurred_at >= cutoff,
                BrowserCaptureRecord.occurred_at <= stamp,
            )
            .order_by(BrowserCaptureRecord.occurred_at.asc())
        ).all()

    saves: dict[str, dict[str, Any]] = {}
    removals: dict[str, datetime] = {}
    watched_by_video: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for capture, resource in rows:
        adapter, ctype, data, fallback_title = _capture_meta(capture, resource)
        if adapter != "youtube":
            continue
        video_id = str(data.get("videoId") or "").strip()
        if not video_id:
            continue
        occurred = _utc(capture.occurred_at)
        video_title = str(data.get("videoTitle") or fallback_title or video_id).strip()
        video_url = str(data.get("videoUrl") or (resource.url if resource else ""))
        channel_name = str(data.get("channelName") or "")

        if ctype == "watch_later_saved":
            saves[video_id] = {
                "videoId": video_id,
                "title": video_title,
                "url": video_url,
                "channelName": channel_name,
                "occurredAt": occurred,
                "captureId": capture.id,
            }
        elif ctype == "playlist_removed":
            playlist_name = str(data.get("playlistName") or "").strip().casefold()
            if playlist_name in ("watch later", "watch_later", "daha sonra izle"):
                removals[video_id] = occurred
        elif ctype == "video_watched":
            watched_by_video[video_id].append({
                "captureId": capture.id,
                "videoId": video_id,
                "title": video_title,
                "url": video_url,
                "channelName": channel_name,
                "occurredAt": occurred,
                "completed": bool(data.get("completed", False)),
                "duration": _number(data.get("durationSeconds")),
                "watched": _number(data.get("watchedSeconds")),
            })

    candidates: list[dict[str, Any]] = []

    # Rule 1: Watch later backlog (>= 2 videos saved in last 30 days and not watched afterwards).
    unwatched_saved: list[dict[str, Any]] = []
    for video_id, saved in saves.items():
        removed_at = removals.get(video_id)
        if removed_at is not None and removed_at >= saved["occurredAt"]:
            continue
        was_watched = any(
            view["occurredAt"] >= saved["occurredAt"]
            and (view["completed"] or (view["duration"] > 0 and view["watched"] >= 0.8 * view["duration"]))
            for view in watched_by_video.get(video_id, ())
        )
        if not was_watched:
            unwatched_saved.append(saved)

    if len(unwatched_saved) >= 2:
        unwatched_saved.sort(key=lambda item: item["occurredAt"], reverse=True)
        iso_year, iso_week, _ = now_local.isocalendar()
        titles = [item["title"] for item in unwatched_saved]
        note_lines = "\n".join(f"- {title}" for title in titles)[:2000]
        candidates.append({
            "title": f"{len(unwatched_saved)} saved videos are waiting"[:200],
            "note": note_lines,
            "due_at": _coming_saturday_10am(now_local, tz),
            "all_day": False,
            "repeat": "once",
            "kind": "watch_later",
            "source_kind": "video",
            "source_ref": {
                "table": "browser_captures",
                "videoIds": [item["videoId"] for item in unwatched_saved],
                "videoTitle": f"{len(unwatched_saved)} Watch later videos",
                "titles": titles[:10],
                "count": len(unwatched_saved),
            },
            "source_quote": ", ".join(titles[:3])[:300],
            "dedupe_key": f"watch_later:{iso_year}-W{iso_week:02d}",
        })

    # Rule 2: Continue watching (20%-80% watched and no later viewing within 2 days, not completed later).
    for video_id, viewings in watched_by_video.items():
        viewings.sort(key=lambda item: item["occurredAt"])
        chosen: dict[str, Any] | None = None
        for idx in range(len(viewings) - 1, -1, -1):
            view = viewings[idx]
            duration = view["duration"]
            watched = view["watched"]
            ratio = (watched / duration) if duration > 0 else 0.0
            if view["completed"] or ratio > 0.80:
                chosen = None
                break
            if 0.20 <= ratio <= 0.80:
                window_end = view["occurredAt"] + CONTINUE_AFTER
                if window_end > stamp:
                    # Left off recently: the user may still come back without a reminder.
                    chosen = None
                    break
                later_within_2d = any(
                    view["occurredAt"] < nxt["occurredAt"] <= window_end
                    for nxt in viewings[idx + 1:]
                )
                if not later_within_2d:
                    chosen = {**view, "ratio": ratio}
                    break
        if chosen is not None:
            stopped = _format_mmss(chosen["watched"])
            pct = int(round(chosen["ratio"] * 100))
            title = f"Continue: {chosen['title'][:150]} (stopped at {stopped})"[:200]
            candidates.append({
                "title": title,
                "note": chosen["url"][:2000],
                "due_at": None,
                "all_day": False,
                "repeat": "once",
                "kind": "continue",
                "source_kind": "video",
                "source_ref": {
                    "table": "browser_captures",
                    "id": chosen["captureId"],
                    "videoId": video_id,
                    "videoTitle": chosen["title"][:200],
                    "videoUrl": chosen["url"],
                    "channelName": chosen["channelName"][:120],
                },
                "source_quote": f"{chosen['title']} ({pct}% watched, stopped at {stopped})"[:300],
                "dedupe_key": f"continue:{video_id}",
            })

    if not candidates:
        return 0

    created = 0
    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if not _setting_bool(db, SETTING_FROM_VIDEOS, True):
            return 0
        for entry in candidates:
            if db.scalar(
                select(ReminderSuggestion.id).where(ReminderSuggestion.dedupe_key == entry["dedupe_key"])
            ) is not None:
                continue
            db.add(ReminderSuggestion(
                title=entry["title"],
                note=entry["note"],
                due_at=entry["due_at"],
                all_day=entry["all_day"],
                repeat=entry["repeat"],
                kind=entry["kind"],
                source_kind=entry["source_kind"],
                source_ref=entry["source_ref"],
                source_quote=entry["source_quote"],
                status="pending",
                dedupe_key=entry["dedupe_key"],
                created_at=stamp,
            ))
            created += 1
    return created


# --- Calendar and course site deterministic suggestions (no LLM) ---

_COURSE_NOT_SUBMITTED_RE = re.compile(
    r"\b(?:not\s+submitted|no\s+attempt|no\s+attempts|no\s+submission|no\s+submissions|"
    r"never\s+submitted|nothing\s+has\s+been\s+submitted|draft|in\s+progress|"
    r"g[öo]nderilmedi|teslim\s+edilmedi|deneme\s+yok|g[öo]nderim\s+yok|"
    r"hen[üu]z\s+g[öo]nderim|taslak|devam\s+ediyor)\b",
    re.IGNORECASE,
)
_COURSE_SUBMITTED_RE = re.compile(
    r"\b(?:submitted|turned\s+in|finished|completed|"
    r"g[öo]nderildi|teslim\s+edildi|tamamland[ıi]|bitirildi)\b",
    re.IGNORECASE,
)


def _is_course_submitted(status: Any) -> bool:
    if not isinstance(status, str):
        return False
    text = _norm_ws(status).replace("İ", "i").replace("I", "i").lower()
    if not text:
        return False
    if _COURSE_NOT_SUBMITTED_RE.search(text):
        return False
    return bool(_COURSE_SUBMITTED_RE.search(text))


def _extract_cmid_from_url(url: str) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if "/mod/" not in parts.path:
        return ""
    ids = parse_qs(parts.query).get("id")
    if not ids:
        return ""
    candidate = ids[0].strip()
    return candidate if candidate.isdigit() else ""


def _parse_event_datetime(
    raw: Any, all_day: bool, tz: tzinfo,
) -> tuple[datetime, date, bool] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if DATE_RE.match(text):
        try:
            parsed_date = date.fromisoformat(text)
        except ValueError:
            return None
        due_utc = datetime(parsed_date.year, parsed_date.month, parsed_date.day, 0, 0, tzinfo=tz).astimezone(timezone.utc)
        return due_utc, parsed_date, True
    try:
        parsed_dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=tz)
    local_dt = parsed_dt.astimezone(tz)
    start_date = local_dt.date()
    if all_day:
        due_utc = datetime(start_date.year, start_date.month, start_date.day, 0, 0, tzinfo=tz).astimezone(timezone.utc)
        return due_utc, start_date, True
    return parsed_dt.astimezone(timezone.utc), start_date, False


def _format_calendar_time(
    start_utc: datetime, end_raw: Any, all_day: bool, tz: tzinfo,
) -> str:
    start_local = start_utc.astimezone(tz)
    if all_day:
        return f"{start_local.date().isoformat()} (All day)"
    start_label = start_local.strftime("%Y-%m-%d %H:%M")
    end_parsed = _parse_event_datetime(end_raw, False, tz) if end_raw else None
    if end_parsed is not None:
        end_local = end_parsed[0].astimezone(tz)
        if end_local.date() == start_local.date():
            return f"{start_label}–{end_local.strftime('%H:%M')}"
        return f"{start_label} – {end_local.strftime('%Y-%m-%d %H:%M')}"
    return start_label


def process_calendar_capture(
    sessions: sessionmaker[Session],
    capture_id: str,
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, int]:
    """Turn a Google Calendar capture into deterministic meeting suggestions (no LLM)."""
    tz = _local_tz(local_tz)
    stamp = _utc(now or datetime.now(timezone.utc))
    today_local = stamp.astimezone(tz).date()
    window_days = CALENDAR_WINDOW_DAYS  # narrowed to CALENDAR_VIEW_DAYS for views below
    horizon_utc = stamp + timedelta(days=window_days)
    horizon_date = today_local + timedelta(days=window_days)

    with sessions() as db:
        if not _setting_bool(db, SETTING_FROM_CALENDAR, True):
            return {"created": 0}
        capture = db.get(BrowserCaptureRecord, capture_id)
        if capture is None:
            return {"created": 0}
        resource = db.get(BrowserResource, capture.resource_id)
        adapter, ctype, data, fallback_title = _capture_meta(capture, resource)
        if adapter != "google_calendar" or ctype not in ("events_viewed", "event_viewed"):
            return {"created": 0}
        capture_url = str((capture.data or {}).get("url") or (resource.url if resource else ""))

    if ctype == "events_viewed":
        horizon_utc = stamp + timedelta(days=CALENDAR_VIEW_DAYS)
        horizon_date = today_local + timedelta(days=CALENDAR_VIEW_DAYS)
    raw_events = data.get("events") if ctype == "events_viewed" else [data]
    if not isinstance(raw_events, list):
        return {"created": 0}

    candidates: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for ev in raw_events[:MAX_CAPTURE_ITEMS]:
        if not isinstance(ev, dict):
            continue
        if ev.get("declined") is True or str(ev.get("response") or "").strip().lower() == "declined":
            continue
        event_id = str(ev.get("eventId") or "").strip()
        title = _norm_ws(str(ev.get("title") or (fallback_title if ctype == "event_viewed" else "")))[:200]
        if not event_id or not title:
            continue
        parsed = _parse_event_datetime(ev.get("start"), bool(ev.get("allDay", False)), tz)
        if parsed is None:
            continue
        due_utc, start_date, all_day = parsed
        if all_day:
            if start_date < today_local or start_date > horizon_date:
                continue
        else:
            if due_utc <= stamp or due_utc > horizon_utc:
                continue

        dedupe_key = f"calendar:{event_id}:{start_date.isoformat()}"
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        location = _norm_ws(str(ev.get("location") or ""))
        calendar_name = _norm_ws(str(ev.get("calendarName") or ""))
        note = " · ".join(part for part in (location, calendar_name) if part)[:2000]
        time_text = _norm_ws(str(ev.get("timeText") or "")) or _format_calendar_time(
            due_utc, ev.get("end"), all_day, tz,
        )
        quote = f"{title} — {time_text}"[:300]
        candidates.append({
            "title": title,
            "note": note,
            "due_at": due_utc,
            "all_day": all_day,
            "dedupe_key": dedupe_key,
            "source_quote": quote,
            "source_ref": {
                "table": "browser_captures",
                "id": capture_id,
                "eventId": event_id,
                "title": title[:200],
                "calendarName": calendar_name[:120],
                "location": location[:200],
                "url": capture_url[:500],
            },
        })

    if not candidates:
        return {"created": 0}

    created = 0
    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if not _setting_bool(db, SETTING_FROM_CALENDAR, True):
            return {"created": 0}
        for entry in candidates:
            if db.scalar(
                select(ReminderSuggestion.id).where(ReminderSuggestion.dedupe_key == entry["dedupe_key"])
            ) is not None:
                continue
            db.add(ReminderSuggestion(
                title=entry["title"],
                note=entry["note"],
                due_at=entry["due_at"],
                all_day=entry["all_day"],
                repeat="once",
                kind="meeting",
                source_kind="calendar",
                source_ref=entry["source_ref"],
                source_quote=entry["source_quote"],
                status="pending",
                dedupe_key=entry["dedupe_key"],
                created_at=stamp,
            ))
            created += 1
    return {"created": created}


def _dismiss_submitted_course_suggestions(
    db: Session,
    *,
    ids: set[str],
    cmids: set[str],
    stamp: datetime,
) -> int:
    if not ids and not cmids:
        return 0
    pending = list(db.scalars(
        select(ReminderSuggestion).where(
            ReminderSuggestion.source_kind == "course",
            ReminderSuggestion.status == "pending",
        )
    ))
    dismissed = 0
    for row in pending:
        ref = row.source_ref if isinstance(row.source_ref, dict) else {}
        ref_cmid = str(ref.get("cmid") or "").strip()
        ref_event_id = str(ref.get("eventId") or "").strip()
        matched = (
            (ref_cmid and ref_cmid in cmids)
            or (ref_event_id and ref_event_id in ids)
            or any(row.dedupe_key.startswith(f"course:{key_id}:") for key_id in ids)
            or any(row.dedupe_key.startswith(f"course:{cmid}:") for cmid in cmids)
        )
        if matched:
            row.status = "dismissed"
            row.decided_at = stamp
            dismissed += 1
    return dismissed


def process_course_capture(
    sessions: sessionmaker[Session],
    capture_id: str,
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> dict[str, int]:
    """Turn a Moodle course site capture into deadline suggestions and auto-dismiss submitted ones."""
    tz = _local_tz(local_tz)
    stamp = _utc(now or datetime.now(timezone.utc))
    today_local = stamp.astimezone(tz).date()
    horizon_utc = stamp + timedelta(days=COURSE_WINDOW_DAYS)
    horizon_date = today_local + timedelta(days=COURSE_WINDOW_DAYS)

    with sessions() as db:
        if not _setting_bool(db, SETTING_FROM_COURSES, True):
            return {"created": 0, "dismissed": 0}
        capture = db.get(BrowserCaptureRecord, capture_id)
        if capture is None:
            return {"created": 0, "dismissed": 0}
        resource = db.get(BrowserResource, capture.resource_id)
        adapter, ctype, data, fallback_title = _capture_meta(capture, resource)
        if adapter != "moodle" or ctype not in ("deadlines_viewed", "activity_viewed"):
            return {"created": 0, "dismissed": 0}
        capture_url = str((capture.data or {}).get("url") or (resource.url if resource else ""))

    raw_items: list[dict[str, Any]]
    if ctype == "deadlines_viewed":
        items = data.get("items")
        raw_items = [item for item in items[:MAX_CAPTURE_ITEMS] if isinstance(item, dict)] if isinstance(items, list) else []
    else:
        raw_items = [data] if isinstance(data, dict) else []

    candidates: list[dict[str, Any]] = []
    submitted_ids: set[str] = set()
    submitted_cmids: set[str] = set()
    seen_keys: set[str] = set()

    for item in raw_items:
        if ctype == "deadlines_viewed":
            item_type = str(item.get("type") or "").strip().lower()
            if item_type and item_type not in ("assignment", "quiz"):
                continue

        event_id = str(item.get("eventId") or "").strip()
        item_url = str(item.get("url") or capture_url or "").strip()
        cmid = str(item.get("cmid") or _extract_cmid_from_url(item_url) or "").strip()
        key_id = event_id or cmid
        if not key_id:
            continue

        submission_status = _norm_ws(str(item.get("submissionStatus") or ""))
        if _is_course_submitted(submission_status):
            if event_id:
                submitted_ids.add(event_id)
            if cmid:
                submitted_cmids.add(cmid)
                submitted_ids.add(cmid)
            continue

        activity_title = _norm_ws(str(item.get("title") or (fallback_title if ctype == "activity_viewed" else "")))
        course = _norm_ws(str(item.get("course") or ""))
        if not activity_title:
            continue

        raw_due = item.get("due") or item.get("closes") or item.get("cutoff")
        parsed = _parse_event_datetime(raw_due, False, tz)
        if parsed is None:
            continue
        due_utc, due_date, all_day = parsed
        if all_day:
            if due_date < today_local or due_date > horizon_date:
                continue
        else:
            if due_utc <= stamp or due_utc > horizon_utc:
                continue

        dedupe_key = f"course:{key_id}:{due_date.isoformat()}"
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        if course and not activity_title.lower().endswith(course.lower()):
            title = f"{activity_title} — {course}"[:200]
        else:
            title = activity_title[:200]
        due_display = due_utc.astimezone(tz).strftime("%Y-%m-%d" if all_day else "%Y-%m-%d %H:%M")
        quote = f"{title} — Due {due_display}"[:300]
        candidates.append({
            "title": title,
            "note": submission_status[:2000],
            "due_at": due_utc,
            "all_day": all_day,
            "dedupe_key": dedupe_key,
            "due_date": due_date.isoformat(),
            "cmid": cmid,
            "source_quote": quote,
            "source_ref": {
                "table": "browser_captures",
                "id": capture_id,
                "eventId": event_id,
                "cmid": cmid,
                "course": course[:200],
                "activity": activity_title[:200],
                "url": item_url[:500],
            },
        })

    if not candidates and not submitted_ids and not submitted_cmids:
        return {"created": 0, "dismissed": 0}

    created = 0
    dismissed = 0
    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if not _setting_bool(db, SETTING_FROM_COURSES, True):
            return {"created": 0, "dismissed": 0}
        dismissed = _dismiss_submitted_course_suggestions(
            db, ids=submitted_ids, cmids=submitted_cmids, stamp=stamp,
        )
        if candidates:
            existing_course_rows = list(db.scalars(
                select(ReminderSuggestion).where(ReminderSuggestion.source_kind == "course")
            ))
            existing_keys = {row.dedupe_key for row in existing_course_rows}
            existing_cmid_dates: set[tuple[str, str]] = set()
            for row in existing_course_rows:
                ref = row.source_ref if isinstance(row.source_ref, dict) else {}
                ref_cmid = str(ref.get("cmid") or "").strip()
                if ref_cmid and ":" in row.dedupe_key:
                    existing_cmid_dates.add((ref_cmid, row.dedupe_key.rsplit(":", 1)[-1]))

            for entry in candidates:
                key = entry["dedupe_key"]
                if key in existing_keys:
                    continue
                if entry["cmid"] and (entry["cmid"], entry["due_date"]) in existing_cmid_dates:
                    continue
                if db.scalar(select(ReminderSuggestion.id).where(ReminderSuggestion.dedupe_key == key)) is not None:
                    continue
                db.add(ReminderSuggestion(
                    title=entry["title"],
                    note=entry["note"],
                    due_at=entry["due_at"],
                    all_day=entry["all_day"],
                    repeat="once",
                    kind="deadline",
                    source_kind="course",
                    source_ref=entry["source_ref"],
                    source_quote=entry["source_quote"],
                    status="pending",
                    dedupe_key=key,
                    created_at=stamp,
                ))
                existing_keys.add(key)
                if entry["cmid"]:
                    existing_cmid_dates.add((entry["cmid"], entry["due_date"]))
                created += 1
    return {"created": created, "dismissed": dismissed}
