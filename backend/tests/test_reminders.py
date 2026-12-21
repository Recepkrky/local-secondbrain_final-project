"""Tests for reminders CRUD, due/missed notifications, email LLM extraction, and YouTube rules."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.activity.browser.schema import MOODLE_HOST
from backend.database.main import (
    BrowserCaptureRecord,
    BrowserResource,
    Reminder,
    ReminderSuggestion,
    RuntimeState,
    initialize_database,
)
from backend.database.migrations import REMINDERS_SOURCES_REVISION
from backend.server.http import create_app
from backend.server.jobs import Job, LINK
from backend.server.main import Output, Server
from backend.server import reminders as reminder_store

TZ_PLUS3 = timezone(timedelta(hours=3))


def _dummy_job() -> Job:
    return Job(key="test", priority=2, work=lambda _: None, created=0.0)


def _add_capture(
    sessions: sessionmaker,
    *,
    capture_id: str,
    adapter: str,
    ctype: str,
    occurred_at: datetime,
    data: dict[str, Any],
    title: str = "",
    url: str = "https://example.com",
    item_id: str | None = None,
) -> None:
    key = f"item:{item_id}" if item_id else f"event:{capture_id}"
    payload = {
        "schemaVersion": 1,
        "id": capture_id,
        "itemId": item_id,
        "mainType": "item" if item_id else "event",
        "adapter": adapter,
        "type": ctype,
        "occurredAt": occurred_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "url": url,
        "title": title,
        "data": data,
    }
    with sessions.begin() as db:
        resource = db.scalar(select(BrowserResource).where(BrowserResource.identity_key == key))
        if resource is None:
            resource = BrowserResource(
                identity_key=key,
                event_id=capture_id,
                item_id=item_id,
                main_type="item" if item_id else "event",
                adapter=adapter,
                type=ctype,
                occurred_at=occurred_at.astimezone(timezone.utc),
                url=url,
                title=title,
                data=data,
            )
            db.add(resource)
            db.flush()
        else:
            resource.event_id = capture_id
            resource.type = ctype
            resource.occurred_at = occurred_at.astimezone(timezone.utc)
            resource.title = title or resource.title
            resource.data = data
            db.flush()
        db.add(BrowserCaptureRecord(
            id=capture_id,
            resource_id=resource.id,
            occurred_at=occurred_at.astimezone(timezone.utc),
            payload_hash=f"hash-{capture_id}",
            data=payload,
        ))


class RemindersServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.engine = create_engine(f"sqlite:///{Path(self.temporary.name) / 'test.db'}")
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.stream = io.StringIO()
        self.server = Server(Output(self.stream), self.sessions, search_engine=None)
        self.server.jobs.resources = lambda: {"optionalAllowed": True}
        self.now = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
        self.server._now = lambda: self.now

    def tearDown(self) -> None:
        self.server.close()
        self.engine.dispose()
        self.temporary.cleanup()

    def messages(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req: dict[str, Any] = {"id": 1, "method": method}
        if params is not None:
            req["params"] = params
        future = self.server.handle_line(json.dumps(req))
        assert future is not None
        future.result(timeout=10)
        return [m for m in self.messages() if "id" in m][-1]

    def test_crud_validation_filtering_and_events(self) -> None:
        # Invalid inputs return invalid_params.
        for method, params in (
            ("reminders.create", {"title": "   "}),
            ("reminders.create", {"title": "x" * 201}),
            ("reminders.create", {"title": "ok", "note": "n" * 2001}),
            ("reminders.create", {"title": "ok", "repeat": "monthly"}),
            ("reminders.create", {"title": "ok", "due": "not-a-date"}),
            ("reminders.create", {"title": "ok", "allDay": "yes"}),
            ("reminders.list", {"from": "bad-date"}),
            ("reminders.list", {"from": "2026-12-25", "to": "2026-12-20"}),
            ("reminders.list", {"includeDone": "yes"}),
            ("reminders.update", {"id": 999, "title": "missing"}),
            ("reminders.complete", {"id": 1, "done": "yes"}),
            ("reminders.delete", {"id": 999}),
            ("reminders.settings.set", {}),
            ("reminders.settings.set", {"fromEmail": "yes"}),
        ):
            reply = self.call(method, params)
            self.assertEqual(reply["error"]["code"], "invalid_params", (method, params, reply))

        # Create timed, all-day, and undated reminders.
        created = self.call("reminders.create", {
            "title": "Submit thesis",
            "note": "Check citations",
            "due": "2026-12-21T14:30:00+03:00",
            "allDay": False,
            "repeat": "once",
        })["result"]["reminder"]
        self.assertEqual(created["title"], "Submit thesis")
        self.assertEqual(created["status"], "active")
        self.assertEqual(created["sourceKind"], "manual")
        self.assertFalse(created["allDay"])
        self.assertIsNotNone(datetime.fromisoformat(created["due"]).utcoffset())

        all_day = self.call("reminders.create", {
            "title": "Demo day",
            "due": "2026-12-24",
        })["result"]["reminder"]
        self.assertTrue(all_day["allDay"])

        undated = self.call("reminders.create", {"title": "Buy notebook"})["result"]["reminder"]
        self.assertIsNone(undated["due"])

        # Range query returns only matching dated reminders.
        in_range = self.call("reminders.list", {"from": "2026-12-20", "to": "2026-12-22"})["result"]["reminders"]
        self.assertEqual([r["title"] for r in in_range], ["Submit thesis"])

        all_active = self.call("reminders.list")["result"]["reminders"]
        self.assertEqual([r["title"] for r in all_active], ["Submit thesis", "Demo day", "Buy notebook"])

        # Update title & due.
        updated = self.call("reminders.update", {
            "id": created["id"], "title": "Submit final thesis", "due": "2026-12-22T16:00:00+03:00",
        })["result"]["reminder"]
        self.assertEqual(updated["title"], "Submit final thesis")

        # Complete once reminder: hidden when includeDone=False, visible when includeDone=True.
        done = self.call("reminders.complete", {"id": created["id"], "done": True})["result"]["reminder"]
        self.assertEqual(done["status"], "done")
        self.assertIsNotNone(done["doneAt"])
        self.assertEqual(len(self.call("reminders.list", {"includeDone": False})["result"]["reminders"]), 2)
        self.assertEqual(len(self.call("reminders.list", {"includeDone": True})["result"]["reminders"]), 3)

        # Reopen.
        reopened = self.call("reminders.complete", {"id": created["id"], "done": False})["result"]["reminder"]
        self.assertEqual(reopened["status"], "active")
        self.assertIsNone(reopened["doneAt"])

        # Delete.
        deleted = self.call("reminders.delete", {"id": undated["id"]})["result"]
        self.assertEqual(deleted, {"deleted": True, "id": undated["id"]})
        self.assertEqual(len(self.call("reminders.list", {"includeDone": True})["result"]["reminders"]), 2)

        # Every mutation emitted reminders.updated.
        actions = [m["data"]["action"] for m in self.messages() if m.get("event") == "reminders.updated"]
        self.assertEqual(actions, ["create", "create", "create", "update", "complete", "complete", "delete"])

    def test_repeat_completion_advances_and_clears_notified_at(self) -> None:
        daily = reminder_store.create_reminder(
            self.sessions,
            {"title": "Standup", "due": "2026-12-19T10:00:00+03:00", "repeat": "daily"},
            now=self.now, local_tz=TZ_PLUS3,
        )["reminder"]
        weekly = reminder_store.create_reminder(
            self.sessions,
            {"title": "Weekly review", "due": "2026-12-19T11:00:00+03:00", "repeat": "weekly"},
            now=self.now, local_tz=TZ_PLUS3,
        )["reminder"]

        # Mark both notified first.
        due = reminder_store.check_due_reminders(
            self.sessions, now=datetime(2026, 12, 19, 12, 0, tzinfo=TZ_PLUS3), local_tz=TZ_PLUS3,
        )
        self.assertEqual(len(due), 2)

        next_daily = reminder_store.complete_reminder(
            self.sessions, {"id": daily["id"], "done": True}, now=self.now, local_tz=TZ_PLUS3,
        )["reminder"]
        self.assertEqual(next_daily["status"], "active")
        self.assertIsNone(next_daily["doneAt"])
        self.assertIsNone(next_daily["notifiedAt"])
        self.assertEqual(next_daily["due"], "2026-12-20T10:00:00+03:00")

        next_weekly = reminder_store.complete_reminder(
            self.sessions, {"id": weekly["id"], "done": True}, now=self.now, local_tz=TZ_PLUS3,
        )["reminder"]
        self.assertEqual(next_weekly["status"], "active")
        self.assertIsNone(next_weekly["notifiedAt"])
        self.assertEqual(next_weekly["due"], "2026-12-26T11:00:00+03:00")

    def test_due_and_missed_notifications_with_fake_clock(self) -> None:
        # Overdue reminder created before startup.
        past = self.call("reminders.create", {
            "title": "Missed call", "due": "2026-12-19T08:00:00+00:00",
        })["result"]["reminder"]
        upcoming = self.call("reminders.create", {
            "title": "Soon meeting", "due": "2026-12-19T09:15:00+00:00",
        })["result"]["reminder"]

        # Startup check emits only the overdue one with missed=True.
        self.server.recording = True
        self.server.start()
        due_events = [m["data"] for m in self.messages() if m.get("event") == "reminders.due"]
        self.assertEqual(len(due_events), 1)
        self.assertTrue(due_events[0]["missed"])
        self.assertEqual([r["id"] for r in due_events[0]["reminders"]], [past["id"]])

        # Checking again at the same clock emits nothing (already notified).
        self.assertEqual(self.server.check_due_reminders(missed=False), [])

        # Advance fake clock past the upcoming reminder -> fires with missed=False.
        self.now = datetime(2026, 12, 19, 9, 20, tzinfo=timezone.utc)
        fired = self.server.check_due_reminders(missed=False)
        self.assertEqual([r["id"] for r in fired], [upcoming["id"]])
        due_events = [m["data"] for m in self.messages() if m.get("event") == "reminders.due"]
        self.assertEqual(len(due_events), 2)
        self.assertFalse(due_events[1]["missed"])

        # Snoozing by updating due clears notified_at so it fires again at the snoozed time.
        self.call("reminders.update", {"id": upcoming["id"], "due": "2026-12-19T09:30:00+00:00"})
        self.assertEqual(self.server.check_due_reminders(missed=False), [])
        self.now = datetime(2026, 12, 19, 9, 31, tzinfo=timezone.utc)
        fired_again = self.server.check_due_reminders(missed=False)
        self.assertEqual([r["id"] for r in fired_again], [upcoming["id"]])

    def test_late_repeat_all_day_morning_overdue_list_and_past_or_code_mails(self) -> None:
        # A daily reminder completed five days late moves to its next occurrence after now.
        daily = reminder_store.create_reminder(
            self.sessions, {"title": "Water plants", "due": "2026-12-14T10:00:00+03:00", "repeat": "daily"},
            now=self.now, local_tz=TZ_PLUS3,
        )["reminder"]
        late = reminder_store.complete_reminder(
            self.sessions, {"id": daily["id"], "done": True}, now=self.now, local_tz=TZ_PLUS3,
        )["reminder"]
        self.assertEqual(late["due"], "2026-12-20T10:00:00+03:00")  # now is 19 Dec 12:00 +03:00

        # An all-day reminder is announced at 09:00 local, not at midnight.
        all_day = reminder_store.create_reminder(
            self.sessions, {"title": "Submit form", "due": "2026-12-20"}, now=self.now, local_tz=TZ_PLUS3,
        )["reminder"]
        early = datetime(2026, 12, 20, 8, 59, tzinfo=TZ_PLUS3)
        morning = datetime(2026, 12, 20, 9, 0, tzinfo=TZ_PLUS3)
        self.assertNotIn(all_day["id"], [r["id"] for r in reminder_store.check_due_reminders(
            self.sessions, now=early, local_tz=TZ_PLUS3)])
        self.assertEqual(reminder_store.overdue_reminders(self.sessions, now=early)["reminders"], [])
        self.assertIn(all_day["id"], [r["id"] for r in reminder_store.check_due_reminders(
            self.sessions, now=morning, local_tz=TZ_PLUS3)])
        # Announced and not done: listed for the app when it connects, until done.
        self.assertIn(all_day["id"], [r["id"] for r in reminder_store.overdue_reminders(
            self.sessions, now=morning)["reminders"]])
        self.now = morning.astimezone(timezone.utc)  # the server method, at the same clock
        self.assertIn(all_day["id"], [r["id"] for r in self.call("reminders.overdue")["result"]["reminders"]])
        reminder_store.complete_reminder(self.sessions, {"id": all_day["id"], "done": True}, now=morning)
        self.assertNotIn(all_day["id"], [r["id"] for r in reminder_store.overdue_reminders(
            self.sessions, now=morning)["reminders"]])

        # The backfill reads a mail viewed four days ago: its "today 19:00" is over now.
        viewed = datetime(2026, 12, 15, 9, 45, tzinfo=TZ_PLUS3)
        body = "Our training will take place online today at 19:00."
        _add_capture(self.sessions, capture_id="cap-old", adapter="gmail", ctype="email_viewed",
                     occurred_at=viewed, data={"messageId": "m-old", "subject": "Training", "body": body})
        _add_capture(self.sessions, capture_id="cap-code", adapter="gmail", ctype="email_viewed",
                     occurred_at=viewed, data={"messageId": "m-code", "subject": "Your verification code",
                                               "body": "Enter the verification code 123456 today."})
        calls: list[dict[str, Any]] = []

        def generate(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            calls.append(payload)
            return reminder_store.Extraction(items=[reminder_store.ExtractedItem(
                title="Online training", kind="meeting", date="2026-12-15", time="19:00",
                quote="online today at 19:00")])

        old = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-old", generate=generate, now=self.now, local_tz=TZ_PLUS3)
        self.assertEqual(old, {"processed": True, "created": 0})
        code = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-code", generate=generate, now=self.now, local_tz=TZ_PLUS3)
        self.assertEqual(code["skipped"], "verification_mail")
        self.assertEqual(len(calls), 1)  # the code mail never reached the model
        self.assertEqual(reminder_store.list_suggestions(self.sessions)["suggestions"], [])

    def test_continue_waits_until_the_video_was_left_for_two_days(self) -> None:
        watched = self.now - timedelta(hours=8)
        _add_capture(self.sessions, capture_id="v1", adapter="youtube", ctype="video_watched",
                     occurred_at=watched, data={"videoId": "abc", "videoTitle": "Talk", "durationSeconds": 1000,
                                                "watchedSeconds": 400, "completed": False})
        self.assertEqual(reminder_store.generate_video_suggestions(self.sessions, now=self.now), 0)
        later = watched + timedelta(days=2, minutes=1)
        self.assertEqual(reminder_store.generate_video_suggestions(self.sessions, now=later), 1)
        titles = [s["title"] for s in reminder_store.list_suggestions(self.sessions)["suggestions"]]
        self.assertEqual(titles, ["Continue: Talk (stopped at 06:40)"])

    def test_import_deduplicates_legacy_reminders(self) -> None:
        legacy = [
            {"title": "Dentist", "date": "2026-12-22", "time": "14:00", "repeat": "Once", "note": "Clinic", "done": False},
            {"title": "Dentist", "date": "2026-12-22", "time": "14:00", "repeat": "Once", "note": "Clinic", "done": False},
            {"title": "Standup", "date": "2026-12-20", "time": "09:30", "repeat": "Daily", "note": "", "done": True},
            {"title": "   ", "date": "2026-12-20", "time": "09:30"},
        ]
        first = self.call("reminders.import", {"items": legacy})["result"]
        self.assertEqual(first, {"imported": 2, "skipped": 2})

        second = self.call("reminders.import", {"items": legacy})["result"]
        self.assertEqual(second, {"imported": 0, "skipped": 4})

        stored = self.call("reminders.list", {"includeDone": True})["result"]["reminders"]
        self.assertEqual(len(stored), 2)
        self.assertTrue(all(r["sourceKind"] == "import" for r in stored))
        by_title = {r["title"]: r for r in stored}
        self.assertEqual(by_title["Dentist"]["status"], "active")
        self.assertEqual(by_title["Standup"]["status"], "done")
        self.assertEqual(by_title["Standup"]["repeat"], "daily")

    def test_email_extraction_validation_clipping_dedupe_and_error_handling(self) -> None:
        # Reference: Friday 2026-12-18 15:00 +03:00 (12:00 UTC).
        ref_utc = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        long_quote = "Please submit the quarterly report by tomorrow at 14:00 " + ("details " * 50)
        _add_capture(
            self.sessions,
            capture_id="cap-email-1",
            adapter="gmail",
            ctype="email_viewed",
            occurred_at=ref_utc,
            title="Report deadline",
            data={
                "messageId": "msg-100",
                "subject": "Quarterly report",
                "sender": "boss@example.com",
                "body": f"Hi,\n{long_quote}\nAlso we met yesterday about the old draft.\nFar future task in 2029.",
            },
        )

        seen_payloads: list[dict[str, Any]] = []

        def fake_generate(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            seen_payloads.append(payload)
            # Validate through the real schema (exercises mode="before" clipping for long title/quote and >3 items).
            raw = {
                "items": [
                    {
                        # Valid item with long title (>200) and long quote (>300) -> clipped, substring still matches!
                        "title": "Submit quarterly report " + ("x" * 220),
                        "kind": "deadline",
                        "date": "2026-12-19",  # tomorrow relative to 2026-12-18
                        "time": "14:00",
                        "quote": long_quote,
                    },
                    {
                        # Hallucinated quote (not in subject+body) -> dropped.
                        "title": "Call someone",
                        "kind": "todo",
                        "date": "2026-12-20",
                        "time": None,
                        "quote": "This sentence is not in the email",
                    },
                    {
                        # Past date relative to referenceDate 2026-12-18 -> dropped.
                        "title": "Old meeting",
                        "kind": "meeting",
                        "date": "2026-12-17",
                        "time": "10:00",
                        "quote": "we met yesterday about the old draft",
                    },
                    {
                        # 4th item -> clipped by Extraction.clip_items.
                        "title": "Fourth item",
                        "kind": "todo",
                        "date": "2026-12-22",
                        "time": None,
                        "quote": "Quarterly report",
                    },
                ]
            }
            return schema.model_validate(raw)

        res = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-email-1",
            generate=fake_generate, now=self.now, local_tz=TZ_PLUS3,
        )
        self.assertEqual(res, {"processed": True, "created": 1})
        self.assertEqual(seen_payloads[0]["referenceDate"], "2026-12-18")
        self.assertEqual(seen_payloads[0]["referenceWeekday"], "Friday")

        suggestions = reminder_store.list_suggestions(self.sessions, local_tz=TZ_PLUS3)["suggestions"]
        self.assertEqual(len(suggestions), 1)
        s = suggestions[0]
        self.assertEqual(len(s["title"]), 200)
        self.assertEqual(len(s["sourceQuote"]), 300)
        self.assertEqual(s["due"], "2026-12-19T14:00:00+03:00")
        self.assertEqual(s["sourceKind"], "email")
        self.assertEqual(s["sourceTitle"], "Quarterly report")

        # Reprocessing the same capture skips without calling generate again.
        calls_before = len(seen_payloads)
        res2 = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-email-1",
            generate=fake_generate, now=self.now, local_tz=TZ_PLUS3,
        )
        self.assertEqual(res2["skipped"], "already_processed")
        self.assertEqual(len(seen_payloads), calls_before)

        # A SECOND capture of the same messageId (the mail opened again) does not call the model.
        _add_capture(
            self.sessions,
            capture_id="cap-email-1b",
            adapter="gmail",
            ctype="email_viewed",
            occurred_at=ref_utc + timedelta(minutes=5),
            data={
                "messageId": "msg-100",
                "subject": "Quarterly report",
                "sender": "boss@example.com",
                "body": f"Hi,\n{long_quote}",
            },
        )
        res3 = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-email-1b",
            generate=fake_generate, now=self.now, local_tz=TZ_PLUS3,
        )
        self.assertEqual(res3, {"processed": True, "created": 0, "skipped": "same_message"})
        self.assertEqual(len(seen_payloads), calls_before)
        self.assertEqual(len(reminder_store.list_suggestions(self.sessions)["suggestions"]), 1)

        # Far future (>400 days) and invalid time are dropped.
        _add_capture(
            self.sessions,
            capture_id="cap-email-bad-dates",
            adapter="gmail",
            ctype="email_send_clicked",
            occurred_at=ref_utc,
            data={
                "subject": "Promise",
                "to": "alice@example.com",
                "body": "Yarın göndereceğim. Also 2029 task and bad time.",
            },
        )

        def fake_sent(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            return schema.model_validate({
                "items": [
                    {"title": "Send doc", "kind": "commitment", "date": "2026-12-19", "time": None, "quote": "Yarın göndereceğim"},
                    {"title": "Too far", "kind": "todo", "date": "2029-01-01", "time": None, "quote": "2029 task"},
                    {"title": "Bad time", "kind": "todo", "date": "2026-12-20", "time": "25:99", "quote": "bad time"},
                ]
            })

        res_sent = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-email-bad-dates",
            generate=fake_sent, now=self.now, local_tz=TZ_PLUS3,
        )
        self.assertEqual(res_sent, {"processed": True, "created": 1})
        sent_sug = [x for x in reminder_store.list_suggestions(self.sessions)["suggestions"] if x["sourceKind"] == "email_sent"][0]
        self.assertTrue(sent_sug["allDay"])
        self.assertEqual(sent_sug["kind"], "commitment")

        # Invalid JSON / model error is recorded once and never retried.
        _add_capture(
            self.sessions,
            capture_id="cap-email-broken",
            adapter="gmail",
            ctype="email_viewed",
            occurred_at=ref_utc,
            data={"messageId": "msg-bad", "subject": "Broken", "sender": "x@y.com", "body": "Something"},
        )
        broken_calls = 0

        def bad_generate(*args: Any, **kwargs: Any) -> Any:
            nonlocal broken_calls
            broken_calls += 1
            raise ValueError("Invalid JSON from model")

        first_err = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-email-broken", generate=bad_generate, now=self.now,
        )
        self.assertEqual(first_err["error"], "ValueError")
        second_err = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-email-broken", generate=bad_generate, now=self.now,
        )
        self.assertEqual(second_err["skipped"], "already_processed")
        self.assertEqual(broken_calls, 1)
        self.assertNotIn("cap-email-broken", reminder_store.unprocessed_email_capture_ids(self.sessions, now=self.now))

    def test_settings_toggles_stop_email_and_video_jobs(self) -> None:
        self.assertEqual(
            self.call("reminders.settings.get")["result"],
            {"fromEmail": True, "fromVideos": True, "fromCalendar": True, "fromCourses": True},
        )
        self.call("reminders.settings.set", {"fromEmail": False, "fromVideos": False})
        self.assertEqual(
            self.call("reminders.settings.get")["result"],
            {"fromEmail": False, "fromVideos": False, "fromCalendar": True, "fromCourses": True},
        )

        self.server.recording = True
        _add_capture(
            self.sessions,
            capture_id="cap-disabled-email",
            adapter="gmail",
            ctype="email_viewed",
            occurred_at=self.now - timedelta(hours=1),
            data={"messageId": "m-off", "subject": "Task", "sender": "a@b.com", "body": "Do this tomorrow"},
        )
        _add_capture(
            self.sessions,
            capture_id="cap-disabled-yt",
            adapter="youtube",
            ctype="video_watched",
            occurred_at=self.now - timedelta(hours=1),
            item_id="youtube:v-off",
            data={"videoId": "v-off", "videoTitle": "Lecture", "videoUrl": "https://youtu.be/v-off",
                  "durationSeconds": 600, "watchedSeconds": 300, "completed": False},
        )

        called = False

        def fail_if_called(*args: Any, **kwargs: Any) -> Any:
            nonlocal called
            called = True
            raise AssertionError("Should not call LLM when fromEmail is False")

        self.server._email_generate = fail_if_called
        self.assertIsNone(self.server.queue_email_capture("cap-disabled-email"))
        self.assertEqual(reminder_store.unprocessed_email_capture_ids(self.sessions, now=self.now), [])
        self.assertEqual(self.server.run_video_suggestions(), 0)
        self.assertFalse(called)

        # Turning fromEmail back on submits a LINK-priority job with key reminder-email-<id>.
        self.call("reminders.settings.set", {"fromEmail": True})
        _add_capture(
            self.sessions,
            capture_id="cap-enabled-email",
            adapter="gmail",
            ctype="email_viewed",
            occurred_at=self.now,
            data={"messageId": "m-on", "subject": "Sync", "sender": "a@b.com", "body": "Meet tomorrow at 11:00"},
        )
        self.server._email_generate = lambda prompt, payload, schema, tokens=256: schema.model_validate({
            "items": [{"title": "Sync meeting", "kind": "meeting", "date": "2026-12-20",
                       "time": "11:00", "quote": "Meet tomorrow at 11:00"}]
        })
        job = self.server.queue_email_capture("cap-enabled-email")
        assert job is not None
        self.assertEqual(job.key, "reminder-email-cap-enabled-email")
        self.assertEqual(job.priority, LINK)
        job.future.result(timeout=10)
        titles = [s["title"] for s in self.call("reminders.suggestions")["result"]["suggestions"]]
        self.assertIn("Sync meeting", titles)

        # Also verify on_browser_capture triggers queuing for non-duplicate Gmail captures.
        _add_capture(
            self.sessions,
            capture_id="cap-hook-email",
            adapter="gmail",
            ctype="email_viewed",
            occurred_at=self.now,
            data={"messageId": "m-hook", "subject": "Hook", "sender": "a@b.com", "body": "Send notes tomorrow"},
        )
        self.server._email_generate = lambda prompt, payload, schema, tokens=256: schema.model_validate({
            "items": [{"title": "Send notes", "kind": "todo", "date": "2026-12-20",
                       "time": None, "quote": "Send notes tomorrow"}]
        })
        self.server.on_browser_capture({"id": "cap-hook-email", "resourceId": 1, "duplicate": False, "updated": True})
        with self.server.jobs.condition:
            hook_job = self.server.jobs.active.get("reminder-email-cap-hook-email")
        if hook_job is not None:
            hook_job.future.result(timeout=10)
        titles = [s["title"] for s in self.call("reminders.suggestions")["result"]["suggestions"]]
        self.assertIn("Send notes", titles)

    def test_youtube_watch_later_and_continue_rules_and_accept_dismiss_never_recreate(self) -> None:
        # Now: Wednesday 2026-12-16 14:00 +03:00 -> coming Saturday is 2026-12-19 10:00 +03:00.
        now = datetime(2026, 12, 16, 14, 0, tzinfo=TZ_PLUS3)

        # 1. Watch later: 3 saved videos, 1 watched afterwards (>=80%) -> 2 remain -> creates weekly suggestion.
        for vid, title, days_ago in (("wl1", "Rust Async Deep Dive", 5), ("wl2", "SQLite Internals", 3), ("wl3", "Watched Talk", 4)):
            _add_capture(
                self.sessions, capture_id=f"save-{vid}", adapter="youtube", ctype="watch_later_saved",
                occurred_at=now - timedelta(days=days_ago), item_id=f"youtube:{vid}",
                title=title, data={"videoId": vid, "videoTitle": title, "videoUrl": f"https://youtu.be/{vid}"},
            )
        _add_capture(
            self.sessions, capture_id="watch-wl3", adapter="youtube", ctype="video_watched",
            occurred_at=now - timedelta(days=2), item_id="youtube:wl3", title="Watched Talk",
            data={"videoId": "wl3", "videoTitle": "Watched Talk", "videoUrl": "https://youtu.be/wl3",
                  "durationSeconds": 1000, "watchedSeconds": 850, "completed": False},
        )

        # 2. Continue watching:
        # - vid-keep: 50% watched (300/600), no later viewing -> suggests "Continue: ... (stopped at 05:00)"
        _add_capture(
            self.sessions, capture_id="w-keep", adapter="youtube", ctype="video_watched",
            occurred_at=now - timedelta(days=3), item_id="youtube:vid-keep", title="Linear Algebra",
            data={"videoId": "vid-keep", "videoTitle": "Linear Algebra", "videoUrl": "https://youtu.be/vid-keep",
                  "durationSeconds": 600, "watchedSeconds": 300, "completed": False},
        )
        # - vid-finished: 40% watched, then watched to completion 1 day later -> NO suggestion.
        _add_capture(
            self.sessions, capture_id="w-fin-1", adapter="youtube", ctype="video_watched",
            occurred_at=now - timedelta(days=4), item_id="youtube:vid-fin", title="Done Video",
            data={"videoId": "vid-fin", "videoTitle": "Done Video", "videoUrl": "https://youtu.be/vid-fin",
                  "durationSeconds": 600, "watchedSeconds": 240, "completed": False},
        )
        _add_capture(
            self.sessions, capture_id="w-fin-2", adapter="youtube", ctype="video_watched",
            occurred_at=now - timedelta(days=3), item_id="youtube:vid-fin", title="Done Video",
            data={"videoId": "vid-fin", "videoTitle": "Done Video", "videoUrl": "https://youtu.be/vid-fin",
                  "durationSeconds": 600, "watchedSeconds": 590, "completed": True},
        )
        # - vid-short: 10% watched -> NO suggestion.
        _add_capture(
            self.sessions, capture_id="w-short", adapter="youtube", ctype="video_watched",
            occurred_at=now - timedelta(days=1), item_id="youtube:vid-short", title="Short Click",
            data={"videoId": "vid-short", "videoTitle": "Short Click", "videoUrl": "https://youtu.be/vid-short",
                  "durationSeconds": 600, "watchedSeconds": 60, "completed": False},
        )

        created = reminder_store.generate_video_suggestions(self.sessions, now=now, local_tz=TZ_PLUS3)
        self.assertEqual(created, 2)
        suggestions = reminder_store.list_suggestions(self.sessions, local_tz=TZ_PLUS3)["suggestions"]
        by_kind = {s["kind"]: s for s in suggestions}
        self.assertEqual(set(by_kind), {"watch_later", "continue"})

        wl = by_kind["watch_later"]
        self.assertEqual(wl["title"], "2 saved videos are waiting")
        self.assertIn("Rust Async Deep Dive", wl["note"])
        self.assertIn("SQLite Internals", wl["note"])
        self.assertNotIn("Watched Talk", wl["note"])
        self.assertEqual(wl["due"], "2026-12-19T10:00:00+03:00")

        cont = by_kind["continue"]
        self.assertEqual(cont["title"], "Continue: Linear Algebra (stopped at 05:00)")
        self.assertEqual(cont["sourceKind"], "video")

        # Accept watch_later (with inline edit) and dismiss continue.
        accepted = self.call("reminders.accept", {
            "id": wl["id"], "title": "Weekend YouTube watch", "repeat": "weekly",
        })["result"]
        self.assertEqual(accepted["reminder"]["title"], "Weekend YouTube watch")
        self.assertEqual(accepted["reminder"]["sourceKind"], "video")
        self.assertEqual(accepted["suggestion"]["reminderId"], accepted["reminder"]["id"])

        dismissed = self.call("reminders.dismiss", {"id": cont["id"]})["result"]["suggestion"]
        self.assertEqual(dismissed["status"], "dismissed")

        # Deleting the created reminder must not violate FK and neither suggestion may come back.
        self.call("reminders.delete", {"id": accepted["reminder"]["id"]})
        self.assertEqual(reminder_store.generate_video_suggestions(self.sessions, now=now, local_tz=TZ_PLUS3), 0)
        self.assertEqual(self.call("reminders.suggestions")["result"]["suggestions"], [])

    def test_outlook_emails_go_through_extraction_like_gmail(self) -> None:
        self.server.recording = True
        ref_utc = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        _add_capture(
            self.sessions,
            capture_id="cap-outlook-in",
            adapter="outlook",
            ctype="email_viewed",
            occurred_at=ref_utc,
            url="https://outlook.office.com/mail/inbox/id/out-1",
            data={
                "account": "me@yildiz.edu.tr",
                "messageId": "out-msg-1",
                "subject": "Advisor review",
                "sender": {"email": "advisor@yildiz.edu.tr", "name": "Advisor"},
                "recipients": [{"email": "me@yildiz.edu.tr", "name": "Me"}],
                "body": "Please bring the revised draft on Monday at 10:30.",
            },
        )
        _add_capture(
            self.sessions,
            capture_id="cap-outlook-sent",
            adapter="outlook",
            ctype="email_send_clicked",
            occurred_at=ref_utc,
            url="https://outlook.live.com/mail/0/inbox",
            data={
                "subject": "Lab slides",
                "to": [{"email": "team@yildiz.edu.tr", "name": "Team"}],
                "cc": [],
                "bcc": [],
                "body": "I will share the slides tomorrow.",
            },
        )

        self.assertTrue(reminder_store.is_email_capture(self.sessions, "cap-outlook-in"))
        self.assertTrue(reminder_store.is_email_capture(self.sessions, "cap-outlook-sent"))
        pending = reminder_store.unprocessed_email_capture_ids(self.sessions, now=self.now)
        self.assertIn("cap-outlook-in", pending)
        self.assertIn("cap-outlook-sent", pending)

        def fake_generate(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            if payload["source"] == "sent_email":
                return schema.model_validate({
                    "items": [{
                        "title": "Share lab slides", "kind": "commitment",
                        "date": "2026-12-20", "time": None, "quote": "I will share the slides tomorrow.",
                    }],
                })
            return schema.model_validate({
                "items": [{
                    "title": "Bring revised draft", "kind": "meeting",
                    "date": "2026-12-21", "time": "10:30",
                    "quote": "bring the revised draft on Monday at 10:30.",
                }],
            })

        self.server._email_generate = fake_generate
        self.server.on_browser_capture({"id": "cap-outlook-in", "resourceId": 1, "duplicate": False, "updated": True})
        with self.server.jobs.condition:
            job1 = self.server.jobs.active.get("reminder-email-cap-outlook-in")
        if job1 is not None:
            job1.future.result(timeout=10)

        res_sent = reminder_store.extract_email_suggestions(
            _dummy_job(), self.sessions, "cap-outlook-sent",
            generate=fake_generate, now=self.now, local_tz=TZ_PLUS3,
        )
        self.assertEqual(res_sent, {"processed": True, "created": 1})

        suggestions = reminder_store.list_suggestions(self.sessions, local_tz=TZ_PLUS3)["suggestions"]
        by_source = {s["sourceKind"]: s for s in suggestions}
        self.assertEqual(by_source["email"]["title"], "Bring revised draft")
        self.assertEqual(by_source["email"]["sourceRef"]["adapter"], "outlook")
        self.assertEqual(by_source["email_sent"]["title"], "Share lab slides")

        # Toggling fromEmail off stops Outlook captures too.
        self.call("reminders.settings.set", {"fromEmail": False})
        _add_capture(
            self.sessions,
            capture_id="cap-outlook-off",
            adapter="outlook",
            ctype="email_viewed",
            occurred_at=self.now,
            url="https://outlook.office365.com/mail/inbox/id/out-2",
            data={"messageId": "out-msg-2", "subject": "Ignored", "body": "Do tomorrow"},
        )
        self.assertFalse(reminder_store.is_email_capture(self.sessions, "cap-outlook-off"))

    def test_calendar_views_suggest_only_the_coming_week_opened_events_a_month(self) -> None:
        now = datetime(2026, 12, 19, 12, 0, tzinfo=TZ_PLUS3)
        event = {"eventId": "ev-later", "title": "Project Review", "start": "2026-12-31T10:00:00+03:00",
                 "end": "2026-12-31T11:00:00+03:00", "allDay": False}
        _add_capture(self.sessions, capture_id="cal-view", adapter="google_calendar", ctype="events_viewed",
                     occurred_at=now, url="https://calendar.google.com/calendar/u/0/r/month",
                     data={"view": "month", "events": [event]})
        self.assertEqual(reminder_store.process_calendar_capture(
            self.sessions, "cal-view", now=now, local_tz=TZ_PLUS3)["created"], 0)  # 12 days ahead, from a view
        _add_capture(self.sessions, capture_id="cal-open", adapter="google_calendar", ctype="event_viewed",
                     occurred_at=now, url="https://calendar.google.com/calendar/u/0/r/eventedit/x",
                     data=event, item_id="ev-later")
        self.assertEqual(reminder_store.process_calendar_capture(
            self.sessions, "cal-open", now=now, local_tz=TZ_PLUS3)["created"], 1)  # opened by the user

    def test_calendar_suggestions_rules_dedupe_moved_declined_and_toggle(self) -> None:
        self.server.recording = True
        now = datetime(2026, 12, 19, 12, 0, tzinfo=TZ_PLUS3)
        self.now = now.astimezone(timezone.utc)

        _add_capture(
            self.sessions,
            capture_id="cal-1",
            adapter="google_calendar",
            ctype="events_viewed",
            occurred_at=now,
            url="https://calendar.google.com/calendar/u/0/r/week",
            data={
                "view": "week",
                "events": [
                    {
                        "eventId": "ev-future",
                        "title": "Team Standup",
                        "start": "2026-12-22T10:00:00+03:00",
                        "end": "2026-12-22T10:30:00+03:00",
                        "allDay": False,
                        "calendarName": "Work",
                        "location": "Room 4",
                    },
                    {
                        "eventId": "ev-allday",
                        "title": "Thesis Demo",
                        "start": "2026-12-24T00:00:00+03:00",
                        "end": "2026-12-25T00:00:00+03:00",
                        "allDay": True,
                        "calendarName": "University",
                    },
                    {
                        "eventId": "ev-past",
                        "title": "Past Meeting",
                        "start": "2026-12-18T10:00:00+03:00",
                        "end": "2026-12-18T11:00:00+03:00",
                        "allDay": False,
                    },
                    {
                        "eventId": "ev-far",
                        "title": "Next Quarter Planning",
                        "start": "2027-02-15T10:00:00+03:00",
                        "end": "2027-02-15T11:00:00+03:00",
                        "allDay": False,
                    },
                    {
                        "eventId": "ev-declined",
                        "title": "Skipped Sync",
                        "start": "2026-12-23T15:00:00+03:00",
                        "end": "2026-12-23T16:00:00+03:00",
                        "allDay": False,
                        "response": "declined",
                    },
                ],
            },
        )

        # Runs synchronously via on_browser_capture without touching the LLM queue.
        self.server.on_browser_capture({"id": "cal-1", "resourceId": 1, "duplicate": False, "updated": True})
        suggestions = reminder_store.list_suggestions(self.sessions, local_tz=TZ_PLUS3)["suggestions"]
        by_title = {s["title"]: s for s in suggestions}
        self.assertEqual(set(by_title), {"Team Standup", "Thesis Demo"})

        standup = by_title["Team Standup"]
        self.assertEqual(standup["kind"], "meeting")
        self.assertEqual(standup["sourceKind"], "calendar")
        self.assertEqual(standup["sourceTitle"], "Team Standup")
        self.assertEqual(standup["due"], "2026-12-22T10:00:00+03:00")
        self.assertFalse(standup["allDay"])
        self.assertIn("Room 4", standup["note"])
        self.assertIn("Work", standup["note"])
        self.assertIn("Team Standup", standup["sourceQuote"])

        demo = by_title["Thesis Demo"]
        self.assertTrue(demo["allDay"])
        self.assertEqual(demo["sourceKind"], "calendar")

        # Dismissing keeps the event from returning on identical capture.
        self.call("reminders.dismiss", {"id": standup["id"]})
        _add_capture(
            self.sessions,
            capture_id="cal-1-repeat",
            adapter="google_calendar",
            ctype="events_viewed",
            occurred_at=now + timedelta(minutes=5),
            url="https://calendar.google.com/calendar/u/0/r/week",
            data={
                "events": [{
                    "eventId": "ev-future",
                    "title": "Team Standup",
                    "start": "2026-12-22T10:00:00+03:00",
                    "end": "2026-12-22T10:30:00+03:00",
                    "allDay": False,
                }],
            },
        )
        self.assertEqual(
            reminder_store.process_calendar_capture(self.sessions, "cal-1-repeat", now=now, local_tz=TZ_PLUS3),
            {"created": 0},
        )

        # Moving the same event to a new date creates a new suggestion.
        _add_capture(
            self.sessions,
            capture_id="cal-moved",
            adapter="google_calendar",
            ctype="event_viewed",
            occurred_at=now + timedelta(minutes=10),
            item_id="b" * 64,
            url="https://calendar.google.com/calendar/u/0/r/week",
            data={
                "eventId": "ev-future",
                "title": "Team Standup",
                "start": "2026-12-23T10:00:00+03:00",
                "end": "2026-12-23T10:30:00+03:00",
                "allDay": False,
                "response": "accepted",
            },
        )
        self.assertEqual(
            reminder_store.process_calendar_capture(self.sessions, "cal-moved", now=now, local_tz=TZ_PLUS3),
            {"created": 1},
        )
        updated_sugs = reminder_store.list_suggestions(self.sessions, local_tz=TZ_PLUS3)["suggestions"]
        self.assertIn("2026-12-23T10:00:00+03:00", [s["due"] for s in updated_sugs])

        # Turning fromCalendar off produces nothing.
        self.call("reminders.settings.set", {"fromCalendar": False})
        _add_capture(
            self.sessions,
            capture_id="cal-off",
            adapter="google_calendar",
            ctype="event_viewed",
            occurred_at=now + timedelta(minutes=15),
            item_id="c" * 64,
            url="https://calendar.google.com/calendar/u/0/r/week",
            data={
                "eventId": "ev-off",
                "title": "Ignored Meeting",
                "start": "2026-12-25T11:00:00+03:00",
                "allDay": False,
            },
        )
        self.assertEqual(
            reminder_store.process_calendar_capture(self.sessions, "cal-off", now=now, local_tz=TZ_PLUS3),
            {"created": 0},
        )

    def test_course_suggestions_rules_submitted_auto_dismiss_and_toggle(self) -> None:
        self.server.recording = True
        now = datetime(2026, 12, 19, 12, 0, tzinfo=TZ_PLUS3)
        self.now = now.astimezone(timezone.utc)

        # 1. Upcoming deadlines: future assignment & quiz kept; past, >120d, and type='other' skipped.
        _add_capture(
            self.sessions,
            capture_id="moodle-deadlines",
            adapter="moodle",
            ctype="deadlines_viewed",
            occurred_at=now,
            url=f"https://{MOODLE_HOST}/calendar/view.php?view=upcoming",
            data={
                "source": "upcoming",
                "items": [
                    {
                        "eventId": "ev-hw2",
                        "title": "Homework 2",
                        "course": "BLM3021 Operating Systems",
                        "type": "assignment",
                        "due": "2026-12-25T23:59:00+03:00",
                        "url": f"https://{MOODLE_HOST}/mod/assign/view.php?id=4567",
                    },
                    {
                        "eventId": "ev-quiz1",
                        "title": "Quiz 1",
                        "course": "BLM3041 Compilers",
                        "type": "quiz",
                        "due": "2027-01-10T20:00:00+03:00",
                        "url": f"https://{MOODLE_HOST}/mod/quiz/view.php?id=8901",
                    },
                    {
                        "eventId": "ev-past",
                        "title": "Old Homework",
                        "course": "BLM3021",
                        "type": "assignment",
                        "due": "2026-12-10T23:59:00+03:00",
                        "url": f"https://{MOODLE_HOST}/mod/assign/view.php?id=111",
                    },
                    {
                        "eventId": "ev-too-far",
                        "title": "Summer Project",
                        "course": "BLM4000",
                        "type": "assignment",
                        "due": "2027-06-01T23:59:00+03:00",
                        "url": f"https://{MOODLE_HOST}/mod/assign/view.php?id=222",
                    },
                    {
                        "eventId": "ev-forum",
                        "title": "Announcement",
                        "course": "BLM3041",
                        "type": "other",
                        "due": "2026-12-24T12:00:00+03:00",
                        "url": f"https://{MOODLE_HOST}/mod/forum/view.php?id=333",
                    },
                ],
            },
        )
        self.server.on_browser_capture({"id": "moodle-deadlines", "resourceId": 1, "duplicate": False, "updated": True})

        suggestions = reminder_store.list_suggestions(self.sessions, local_tz=TZ_PLUS3)["suggestions"]
        by_title = {s["title"]: s for s in suggestions}
        self.assertEqual(
            set(by_title),
            {"Homework 2 — BLM3021 Operating Systems", "Quiz 1 — BLM3041 Compilers"},
        )
        hw = by_title["Homework 2 — BLM3021 Operating Systems"]
        self.assertEqual(hw["kind"], "deadline")
        self.assertEqual(hw["sourceKind"], "course")
        self.assertEqual(hw["sourceTitle"], "BLM3021 Operating Systems")

        # Accept Quiz 1 into an active reminder; leave Homework 2 pending.
        quiz = by_title["Quiz 1 — BLM3041 Compilers"]
        accepted_quiz = self.call("reminders.accept", {"id": quiz["id"]})["result"]["reminder"]
        self.assertEqual(accepted_quiz["sourceKind"], "course")

        # 2. Visiting Homework 2 while unsubmitted (same cmid=4567, same due date) does NOT duplicate it.
        _add_capture(
            self.sessions,
            capture_id="moodle-hw2-open",
            adapter="moodle",
            ctype="activity_viewed",
            occurred_at=now + timedelta(minutes=5),
            item_id="d" * 64,
            url=f"https://{MOODLE_HOST}/mod/assign/view.php?id=4567",
            data={
                "cmid": "4567",
                "activityType": "assignment",
                "title": "Homework 2",
                "course": "BLM3021 Operating Systems",
                "due": "2026-12-25T23:59:00+03:00",
                "submissionStatus": "Draft (not submitted)",
                "gradingStatus": "Not graded",
            },
        )
        self.assertEqual(
            reminder_store.process_course_capture(self.sessions, "moodle-hw2-open", now=now, local_tz=TZ_PLUS3),
            {"created": 0, "dismissed": 0},
        )

        # 3. Visiting a brand-new already-submitted assignment creates NO suggestion (Turkish label).
        _add_capture(
            self.sessions,
            capture_id="moodle-already-sub",
            adapter="moodle",
            ctype="activity_viewed",
            occurred_at=now + timedelta(minutes=6),
            item_id="e" * 64,
            url=f"https://{MOODLE_HOST}/mod/assign/view.php?id=9999",
            data={
                "cmid": "9999",
                "title": "Ödev 1",
                "course": "BLM3011",
                "due": "2026-12-28T23:59:00+03:00",
                "submissionStatus": "Notlandırma için gönderildi",
            },
        )
        self.assertEqual(
            reminder_store.process_course_capture(self.sessions, "moodle-already-sub", now=now, local_tz=TZ_PLUS3),
            {"created": 0, "dismissed": 0},
        )

        # 4. Submitting Homework 2 auto-dismisses the pending suggestion (decided_at set).
        _add_capture(
            self.sessions,
            capture_id="moodle-hw2-submitted",
            adapter="moodle",
            ctype="activity_viewed",
            occurred_at=now + timedelta(minutes=10),
            item_id="d" * 64,
            url=f"https://{MOODLE_HOST}/mod/assign/view.php?id=4567",
            data={
                "cmid": "4567",
                "title": "Homework 2",
                "course": "BLM3021 Operating Systems",
                "due": "2026-12-25T23:59:00+03:00",
                "submissionStatus": "Submitted for grading",
                "gradingStatus": "Not graded",
            },
        )
        self.server.on_browser_capture({
            "id": "moodle-hw2-submitted", "resourceId": 2, "duplicate": False, "updated": True,
        })
        self.assertEqual(reminder_store.list_suggestions(self.sessions)["suggestions"], [])
        with self.sessions() as db:
            hw_row = db.get(ReminderSuggestion, hw["id"])
            self.assertEqual(hw_row.status, "dismissed")
            self.assertIsNotNone(hw_row.decided_at)

        # 5. Finishing Quiz 1 does NOT touch the already-accepted reminder.
        _add_capture(
            self.sessions,
            capture_id="moodle-quiz1-finished",
            adapter="moodle",
            ctype="activity_viewed",
            occurred_at=now + timedelta(minutes=12),
            item_id="f" * 64,
            url=f"https://{MOODLE_HOST}/mod/quiz/view.php?id=8901",
            data={
                "cmid": "8901",
                "title": "Quiz 1",
                "course": "BLM3041 Compilers",
                "closes": "2027-01-10T20:00:00+03:00",
                "submissionStatus": "Tamamlandı",
            },
        )
        self.assertEqual(
            reminder_store.process_course_capture(self.sessions, "moodle-quiz1-finished", now=now, local_tz=TZ_PLUS3),
            {"created": 0, "dismissed": 0},
        )
        with self.sessions() as db:
            quiz_rem = db.get(Reminder, accepted_quiz["id"])
            self.assertEqual(quiz_rem.status, "active")

        # 6. Turning fromCourses off creates nothing.
        self.call("reminders.settings.set", {"fromCourses": False})
        _add_capture(
            self.sessions,
            capture_id="moodle-off",
            adapter="moodle",
            ctype="activity_viewed",
            occurred_at=now + timedelta(minutes=15),
            item_id="1" * 64,
            url=f"https://{MOODLE_HOST}/mod/assign/view.php?id=7777",
            data={
                "cmid": "7777",
                "title": "Lab 9",
                "course": "BLM1001",
                "due": "2026-12-30T23:59:00+03:00",
                "submissionStatus": "Deneme yok",
            },
        )
        self.assertEqual(
            reminder_store.process_course_capture(self.sessions, "moodle-off", now=now, local_tz=TZ_PLUS3),
            {"created": 0, "dismissed": 0},
        )

    def test_receiver_accepts_new_adapters_only_from_allowed_hosts(self) -> None:
        engine = create_engine(
            f"sqlite:///{Path(self.temporary.name) / 'http.db'}",
            connect_args={"check_same_thread": False},
        )
        sessions = sessionmaker(bind=engine)
        try:
            with TestClient(create_app(sessions), base_url="http://127.0.0.1") as client:
                def post(adapter: str, url: str, main_type: str = "event", ctype: str = "events_viewed") -> int:
                    payload = {
                        "schemaVersion": 1,
                        "id": str(uuid4()),
                        "itemId": "a" * 64 if main_type == "item" else None,
                        "mainType": main_type,
                        "adapter": adapter,
                        "type": ctype,
                        "occurredAt": "2026-12-19T10:00:00.000Z",
                        "url": url,
                        "title": "Test",
                        "data": {"ok": True},
                    }
                    return client.post(
                        "/events", json=payload, headers={"X-Second-Brain": "browser-extension"},
                    ).status_code

                for adapter, good_url, bad_url in (
                    ("outlook", "https://outlook.office.com/mail/inbox", "https://mail.google.com/mail/u/0/"),
                    ("outlook", "https://outlook.office365.com/mail/inbox", "https://evil.example/mail/"),
                    ("outlook", "https://outlook.live.com/mail/0/inbox", "http://outlook.live.com/mail/0/inbox"),
                    ("outlook", "https://outlook.cloud.microsoft/mail/inbox", "https://cloud.microsoft.evil.example/mail/"),
                    ("google_calendar", "https://calendar.google.com/calendar/u/0/r/week", "https://google.com/calendar/"),
                    ("moodle", f"https://{MOODLE_HOST}/calendar/view.php?view=upcoming", "https://other.edu.tr/calendar/view.php"),
                ):
                    self.assertEqual(post(adapter, good_url), 200, (adapter, good_url))
                    self.assertEqual(post(adapter, bad_url), 422, (adapter, bad_url))
        finally:
            engine.dispose()


class RemindersSourcesMigrationTest(unittest.TestCase):
    def test_v10_migration_rebuilds_tables_keeps_rows_and_allows_calendar_and_course(self) -> None:
        from contextlib import closing

        old_reminders_ddl = """CREATE TABLE reminders (
            id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
            title VARCHAR(200) NOT NULL,
            note VARCHAR(2000) DEFAULT '' NOT NULL,
            due_at DATETIME,
            all_day BOOLEAN DEFAULT 0 NOT NULL,
            repeat VARCHAR DEFAULT 'once' NOT NULL,
            status VARCHAR DEFAULT 'active' NOT NULL,
            done_at DATETIME,
            notified_at DATETIME,
            source_kind VARCHAR DEFAULT 'manual' NOT NULL,
            source_ref JSON,
            source_quote VARCHAR(300),
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            CHECK (length(trim(title)) > 0 AND length(title) <= 200),
            CHECK (length(note) <= 2000),
            CHECK (repeat IN ('once','daily','weekly')),
            CHECK (status IN ('active','done')),
            CHECK (source_kind IN ('manual','email','email_sent','video','import')),
            CHECK (source_quote IS NULL OR length(source_quote) <= 300)
        )"""
        old_suggestions_ddl = """CREATE TABLE reminder_suggestions (
            id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
            title VARCHAR(200) NOT NULL,
            note VARCHAR(2000) DEFAULT '' NOT NULL,
            due_at DATETIME,
            all_day BOOLEAN DEFAULT 0 NOT NULL,
            repeat VARCHAR DEFAULT 'once' NOT NULL,
            kind VARCHAR(32) NOT NULL,
            source_kind VARCHAR(32) NOT NULL,
            source_ref JSON,
            source_quote VARCHAR(300),
            status VARCHAR DEFAULT 'pending' NOT NULL,
            decided_at DATETIME,
            dedupe_key VARCHAR NOT NULL UNIQUE,
            reminder_id INTEGER REFERENCES reminders (id) ON DELETE SET NULL,
            created_at DATETIME NOT NULL,
            CHECK (length(trim(title)) > 0 AND length(title) <= 200),
            CHECK (length(note) <= 2000),
            CHECK (repeat IN ('once','daily','weekly')),
            CHECK (kind IN ('deadline','meeting','todo','commitment','watch_later','continue')),
            CHECK (source_kind IN ('manual','email','email_sent','video','import')),
            CHECK (source_quote IS NULL OR length(source_quote) <= 300),
            CHECK (status IN ('pending','accepted','dismissed'))
        )"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v9.db"
            engine = create_engine(f"sqlite:///{path}")
            initialize_database(engine)
            engine.dispose()

            # Take the database back to v9 CHECK constraints with populated reminder & suggestion rows.
            with closing(sqlite3.connect(path)) as raw:
                raw.execute("PRAGMA foreign_keys=OFF")
                raw.execute("DROP TABLE reminder_suggestions")
                raw.execute("DROP TABLE reminders")
                raw.execute(old_reminders_ddl)
                raw.execute(old_suggestions_ddl)
                raw.execute("DELETE FROM core_schema_version WHERE revision=?", (REMINDERS_SOURCES_REVISION,))
                raw.execute(
                    "INSERT INTO reminders (id, title, note, due_at, all_day, repeat, status, source_kind, created_at, updated_at) "
                    "VALUES (5, 'Existing manual', 'Keep note', '2026-12-25 10:00:00', 0, 'once', 'active', 'manual', "
                    "'2026-12-19 09:00:00', '2026-12-19 09:00:00')"
                )
                raw.execute(
                    "INSERT INTO reminders (id, title, note, due_at, all_day, repeat, status, source_kind, created_at, updated_at) "
                    "VALUES (6, 'Accepted email', '', '2026-12-26 11:00:00', 0, 'once', 'active', 'email', "
                    "'2026-12-19 09:00:00', '2026-12-19 09:00:00')"
                )
                raw.execute(
                    "INSERT INTO reminder_suggestions (id, title, note, kind, source_kind, status, dedupe_key, reminder_id, created_at) "
                    "VALUES (10, 'Accepted email', '', 'todo', 'email', 'accepted', 'email:m1:accepted:2026-12-26', 6, '2026-12-19 09:00:00')"
                )
                raw.execute(
                    "INSERT INTO reminder_suggestions (id, title, note, kind, source_kind, status, dedupe_key, reminder_id, created_at) "
                    "VALUES (11, 'Pending video', '', 'continue', 'video', 'pending', 'continue:v1', NULL, '2026-12-19 09:00:00')"
                )
                raw.commit()
                # Confirm old v9 schema rejects 'calendar'.
                with self.assertRaises(sqlite3.IntegrityError):
                    raw.execute(
                        "INSERT INTO reminders (title, source_kind, created_at, updated_at) "
                        "VALUES ('Blocked', 'calendar', '2026-12-19 09:00:00', '2026-12-19 09:00:00')"
                    )

            engine = create_engine(f"sqlite:///{path}")
            try:
                initialize_database(engine)
                initialize_database(engine)  # idempotent

                [backup] = list(Path(directory).glob("v9.db.before-reminder-sources-*.db"))
                with closing(sqlite3.connect(backup)) as copy:
                    self.assertEqual(copy.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    self.assertEqual(copy.execute("SELECT count(*) FROM reminders").fetchone()[0], 2)

                with sessionmaker(engine)() as db:
                    r5 = db.get(Reminder, 5)
                    r6 = db.get(Reminder, 6)
                    s10 = db.get(ReminderSuggestion, 10)
                    s11 = db.get(ReminderSuggestion, 11)
                    self.assertEqual((r5.title, r5.note, r5.source_kind), ("Existing manual", "Keep note", "manual"))
                    self.assertEqual((r6.title, r6.source_kind), ("Accepted email", "email"))
                    # FK link must survive table rebuild (not cleared by ON DELETE SET NULL).
                    self.assertEqual((s10.status, s10.reminder_id), ("accepted", 6))
                    self.assertEqual((s11.status, s11.source_kind), ("pending", "video"))

                with engine.connect() as conn:
                    revisions = {r for (r,) in conn.exec_driver_sql("SELECT revision FROM core_schema_version")}
                    self.assertIn(REMINDERS_SOURCES_REVISION, revisions)
                    self.assertEqual(conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertEqual(conn.exec_driver_sql("PRAGMA foreign_keys").scalar(), 1)

                # New source_kind values ('calendar', 'course') succeed on both tables; invalid still fails.
                with sessionmaker(engine).begin() as db:
                    db.add(Reminder(title="Cal event", source_kind="calendar"))
                    db.add(Reminder(title="Course due", source_kind="course"))
                    db.add(ReminderSuggestion(
                        title="Cal sug", kind="meeting", source_kind="calendar", dedupe_key="calendar:e1:2026-12-22",
                    ))
                    db.add(ReminderSuggestion(
                        title="Course sug", kind="deadline", source_kind="course", dedupe_key="course:c1:2026-12-25",
                    ))
                with self.assertRaises(IntegrityError), sessionmaker(engine).begin() as db:
                    db.add(Reminder(title="Invalid", source_kind="unknown"))
            finally:
                engine.dispose()


if __name__ == "__main__":
    unittest.main()
