"""Linux desktop alerts. Notification stdout must never reach the JSON-lines transport."""
import html
import subprocess
import sys
from datetime import timedelta

from pydantic import Field
from sqlalchemy import select

from backend.AI.tools import Call, Strict, read_reminders
from backend.database.main import Reminder, RuntimeState
from . import settings
from .reminders import _utc


def send(title, body, *, sound=False):
    if not sys.platform.startswith("linux"):
        return False
    try:
        args = ["notify-send", "--app-name=Core", "--print-id", "--expire-time=9000"]
        if not sound:
            args.append("--hint=boolean:suppress-sound:true")
        clean = lambda value: " ".join(value.replace("\0", "").split())[:240]
        result = subprocess.run([*args, "--", clean(title), html.escape(clean(body))],
                                capture_output=True, timeout=4, check=True)
        return result.stdout.strip().isdigit()
    except (OSError, subprocess.SubprocessError):
        return False


def enabled(now):
    prefs = settings.preferences()
    start, end = prefs["quietStart"], prefs["quietEnd"]
    current = _utc(now).astimezone().strftime("%H:%M")
    quiet = start <= current < end if start <= end else current >= start or current < end
    return prefs["desktopAlerts"] and not (prefs["quietEnabled"] and quiet)


def alert(now, title, body):
    return enabled(now) and send(title, body, sound=settings.preferences()["soundCue"])


def assistance(now, item):
    if item and item.get("status") == "new":
        alert(now, "Core · New in For you", item["title"])


def list_upcoming(db, now):
    """Read-only reminders.list_upcoming tool. Only active deadlines within 48 hours."""
    now = _utc(now)
    return [dict(id=row.id, title=row.title, due=_utc(row.due_at).astimezone().isoformat(timespec="minutes"),
                 all_day=row.all_day)
            for row in db.scalars(select(Reminder).where(
                Reminder.status == "active", Reminder.due_at > now, Reminder.due_at <= now + timedelta(hours=48)
            ).order_by(Reminder.due_at, Reminder.id).limit(12))]


class DeadlineReview(Strict):
    reminder_id: int = Field(ge=0)


def review_upcoming(sessions, job, now, generate, clock):
    job.check("Reading upcoming reminders")
    if not enabled(now):
        return False
    key = "notifications:upcoming"
    with sessions() as db:
        call = Call(tool="reminders.list_upcoming")
        rows = read_reminders(call, lambda: list_upcoming(db, now))
        state = db.get(RuntimeState, key)
        seen = state.value if state else {}
    pending = [row for row in rows if seen.get(str(row["id"])) != row["due"]]
    if not pending:
        return False
    choice = generate(
        "Choose one important approaching deadline worth a heads-up now. Return its reminder_id, "
        "or 0 if none warrant an alert. Routine events rarely warrant an early warning.",
        {"tool": call.tool, "results": pending}, DeadlineReview, tokens=48)
    job.check()
    chosen = next((r for r in pending if r["id"] == choice.reminder_id), None)
    if not chosen:
        return False
    now = clock()
    with sessions() as db:
        current = list_upcoming(db, now)
    if chosen not in current:
        return False
    due = chosen["due"][:10 if chosen["all_day"] else 16].replace("T", " ")
    if not alert(now, "Core · Due " + due, chosen["title"]):
        return False
    seen[str(chosen["id"])] = chosen["due"]
    with sessions.begin() as db:
        db.merge(RuntimeState(key=key, value={str(r["id"]): r["due"] for r in current
                                               if seen.get(str(r["id"])) == r["due"]}))
    return True
