from datetime import timedelta
from unittest.mock import Mock, patch

from backend.context import pipeline, queries, review
from backend.database.main import Context, DesktopActivity, Segment, Reminder
from backend.server import notifications
from backend.tests.test_runtime import BASE, DatabaseTest, encode, job


def decision(action="unassigned", key=0, name=""):
    value = dict(action=action, reason="Example")
    if action == "new":
        value.update(name=name, continuation="Design, implementation and testing across releases")
    if action == "existing":
        value.update(context=key)
    return review.Choice.model_validate(value)


class GoalTests(DatabaseTest):
    def build(self):
        pipeline.run(self.sessions, encode, "test", now=BASE+timedelta(days=1))

    def check(self, generate):
        return review.run(self.sessions, "test", job(), generate, encode=encode)

    def test_split_before_assignment_and_no_replay(self):
        self.window("Core development", 0, 700)
        self.window("passport appointment", 720, 10)
        self.window("Core FAISS tutorial", 760, 90)
        # Force a bad initial merge, then let review see the real vectors.
        pipeline.run(self.sessions, lambda titles: [[1,0]] * len(titles), "test", now=BASE+timedelta(days=1))
        self.assertEqual(len(self.rows(Segment)), 1)

        def generate(prompt, data, schema, tokens):
            if schema == review.Correction:
                bad = next(i for i in data["activities"] if "passport" in i["title"])
                return schema.model_validate(dict(action="split", activities=[bad["number"]]))
            if "passport" in data["title"]:
                self.assertEqual(data["contexts"][0]["name"], "Building Core")
                return decision()
            self.assertNotIn("passport", str(data["activities"]))
            return decision("new", name="Building Core")

        result = self.check(generate)
        self.assertEqual((result["corrected"], result["created"], result["unassigned"]), (1,1,1))
        a, email, b = self.rows(DesktopActivity)
        self.assertEqual(a.segment_id, b.segment_id)
        self.assertNotEqual(a.segment_id, email.segment_id)
        self.assertIsNone(email.context_id)
        self.assertEqual(a.context_id, b.context_id)
        self.assertEqual(queries.list_segments(self.sessions, None, 10)[0]["seconds"], 10)
        self.assertEqual(sorted(s.active_seconds for s in self.rows(Segment)), [10,790])
        self.check(Mock(side_effect=AssertionError("replayed")))

    def test_conflicting_workspaces_reach_review_even_with_identical_vectors(self):
        self.window("retrieval.py - core - Visual Studio Code", 0, 120)
        self.window("retrieval.py - ml-lab - Visual Studio Code", 130, 120)
        self.build()
        generate = Mock(side_effect=[review.Correction.model_validate({"action": "keep"}), decision()])
        self.check(generate)
        payload = generate.call_args_list[0].args[1]
        self.assertEqual(payload["project_conflicts"], ["core", "ml-lab"])
        self.assertEqual({r for a in payload["activities"] for r in a["resources"]},
                         {"folder:core", "folder:ml-lab"})

    def test_failed_correction_still_classifies_intact_segment(self):
        self.window("Core code", 0, 60)
        self.window("passport", 80, 10)
        pipeline.run(self.sessions, lambda titles: [[1,0]] * len(titles), "test", now=BASE+timedelta(days=1))
        generate = Mock(side_effect=[ValueError("invalid selection"), decision("new", name="Core")])
        result = self.check(generate)
        self.assertEqual((result["correctionFailures"], result["created"], result["failed"]), (1,1,0))
        self.assertEqual(len(self.rows(Segment)), 1)
        self.assertEqual([a.context_id for a in self.rows(DesktopActivity)], [1,1])
        self.check(Mock(side_effect=AssertionError("unexpected retry")))

    def test_duplicate_proposal_does_not_create_or_attach(self):
        queries.save_goal(self.sessions, None, "Core", "Software")
        self.window("Core", 0)
        self.build()
        result = self.check(Mock(return_value=decision("new", name="CORE")))
        self.assertEqual(result["unassigned"], 1)
        self.assertEqual(len(self.rows(Context)), 1)
        self.assertIsNone(self.rows(Segment)[0].context_id)

    def test_grammar_variants(self):
        self.assertEqual(review.Correction.model_validate_json('{"action":"keep"}').root.action, "keep")
        with self.assertRaises(ValueError):
            review.Correction.model_validate_json('{"action":"keep","activities":[1]}')
        with self.assertRaises(ValueError):
            review.Choice.model_validate_json('{"action":"new","name":"Weather","reason":"One lookup"}')

    def test_model_can_override_anchor_and_choose_another_context(self):
        self.window("Core development", 0, 710)
        self.build()
        queries.move_segment(self.sessions, self.rows(Segment)[0].id, None)
        self.window("passport Erasmus", 5000, 60)
        self.build()
        with self.sessions.begin() as db:
            db.add(Context(name="Erasmus"))
            for row in db.query(Segment):
                row.anchor = "folder:work"
        def generate(prompt, data, schema, tokens):
            self.assertEqual(data["heuristic"]["context"], 1)
            return decision("existing", 2)
        self.check(generate)
        self.assertEqual([s.context_id for s in self.rows(Segment)], [1,2])
        self.assertEqual([s.assignment_method for s in self.rows(DesktopActivity)], ["user","model"])

    def test_invalid_result_retries_and_concurrent_edit_wins(self):
        self.window("Core code", 0, 900)
        self.build()
        self.assertEqual(self.check(Mock(return_value=decision("existing", 999)))["failed"], 1)
        self.assertEqual(self.rows(Context), [])
        def edit(*args, **kwargs):
            queries.move_segment(self.sessions, self.rows(Segment)[0].id, None)
            return decision("new", name="Should not exist")
        self.check(edit)
        self.assertEqual(self.rows(Segment)[0].assignment_method, "user")
        self.assertEqual(len(self.rows(Context)), 1)

    def test_open_and_ambiguous_work(self):
        self.window("Select File", 0, 700)
        self.batch()
        self.check(Mock(side_effect=AssertionError()))
        self.build()
        self.check(Mock(return_value=decision()))
        self.assertEqual(self.rows(Context), [])
        self.assertEqual(self.rows(Segment)[0].decisions[-1]["verdict"], "none")


class NotificationTests(DatabaseTest):
    @patch("backend.server.notifications.send", return_value=True)
    @patch("backend.server.notifications.enabled", return_value=True)
    def test_deadlines_filter_dedupe_and_ready_only(self, enabled, send):
        with self.sessions.begin() as db:
            db.add_all([Reminder(title="Report", due_at=BASE+timedelta(hours=47)),
                        Reminder(title="Later", due_at=BASE+timedelta(days=4)),
                        Reminder(title="Done", due_at=BASE+timedelta(hours=2), status="done")])
        generate = Mock(return_value=notifications.DeadlineReview(reminder_id=1))
        def check():
            return notifications.review_upcoming(self.sessions,job(),BASE,generate,lambda:BASE)
        self.assertTrue(check())
        self.assertFalse(check())
        self.assertEqual(generate.call_count, 1)
        self.assertEqual([r["title"] for r in generate.call_args.args[1]["results"]], ["Report"])
        notifications.assistance(BASE, {"status":"needs_approval"})
        send.assert_called_once()
        notifications.assistance(BASE, {"status":"new", "title":"Review notes"})
        self.assertEqual(send.call_count, 2)

    def test_quiet_hours(self):
        now = BASE.astimezone().replace(hour=23)
        prefs = dict(desktopAlerts=True,quietEnabled=True,quietStart="22:00",quietEnd="08:00")
        with patch.object(notifications.settings, "preferences", return_value=prefs):
            self.assertFalse(notifications.enabled(now))
            self.assertFalse(notifications.enabled(now.replace(hour=3)))
            self.assertTrue(notifications.enabled(now.replace(hour=12)))

    def test_reminder_tool_rejects_parameters_and_supports_chat(self):
        from backend.AI import tools
        call = tools.Call(tool="reminders.list_upcoming")
        reader = Mock(return_value=[dict(id=1, title="Report", due="2026-12-01T12:00", all_day=False)])
        answer = tools.run(job(), "Deadlines?", None, None, None, reminders=reader,
                           generate=Mock(side_effect=[call, tools.Answer(answer="Report [1]")]))
        self.assertEqual(answer["sources"][0]["title"], "Report")
        with self.assertRaises(ValueError):
            tools.read_reminders(tools.Call(tool=call.tool, query="delete"), reader)
        reader.assert_called_once()

    @patch("backend.server.notifications.enabled", return_value=True)
    @patch("backend.server.notifications.send")
    def test_reminder_completed_during_review_is_not_sent(self, send, enabled):
        with self.sessions.begin() as db:
            db.add(Reminder(title="Proposal", due_at=BASE+timedelta(days=1)))
        def complete(*args, **kwargs):
            with self.sessions.begin() as db:
                db.get(Reminder, 1).status = "done"
            return notifications.DeadlineReview(reminder_id=1)
        self.assertFalse(notifications.review_upcoming(self.sessions, job(), BASE, complete, lambda:BASE))
        send.assert_not_called()


class RepairTests(DatabaseTest):
    def test_goal_lifecycle(self):
        goal = queries.save_goal(self.sessions, None, "Exchange", "Courses abroad")["id"]
        self.window("Passport", 0, 2)
        pipeline.run(self.sessions, encode, "test", now=BASE+timedelta(days=1))
        segment = self.rows(Segment)[0]
        queries.move_segment(self.sessions, segment.id, goal)
        queries.save_goal(self.sessions, goal, None, "Porto")
        self.assertEqual(queries.list_contexts(self.sessions)["contexts"][0]["description"], "Porto")
        queries.delete_goal(self.sessions, goal)
        self.assertFalse(self.rows(Context))
        self.assertIsNone(self.rows(Segment)[0].context_id)
        self.assertEqual(self.rows(DesktopActivity)[0].segment_id, segment.id)

    def test_explicit_action_required(self):
        with self.assertRaises(ValueError):
            review.Correction(separate=[], target=40)
        with self.assertRaises(ValueError):
            review.SingleCorrection(action="split", separate=[1], target=0)

    def test_limit_invalid_retries(self):
        self.window("Core development", 0)
        pipeline.run(self.sessions, encode, "test", now=BASE+timedelta(days=1))
        generate = Mock(return_value=decision("existing", 999))
        for _ in range(4):
            review.run(self.sessions, "test", job(), generate, encode=encode)
        self.assertEqual(generate.call_count, 2)

    def repair(self, action):
        self.window("Core development", 0)
        self.window("Search", 80)
        self.window("Passport", 160)
        def vectors(texts):
            return [[1.,0.] if "Core" in t else [.6,.8] for t in texts]
        pipeline.run(self.sessions, vectors, "test", now=BASE+timedelta(days=1))
        self.assertEqual(len(self.rows(Segment)), 2)
        def generate(prompt, data, schema, tokens):
            if schema == review.Correction:
                return schema.model_validate(dict(action=action, target=data["neighbors"][0]["id"],
                              **({"activities":[1]} if action == "move" else {})))
            return decision()
        results = review.run(self.sessions, "test", job(), generate, encode=vectors)
        self.assertEqual(results["corrected"], 1)
        self.assertEqual(sum(s.active_seconds for s in self.rows(Segment)), 180)
        self.assertEqual(len(self.rows(DesktopActivity)), 3)
        return [s.segment_id for s in self.rows(DesktopActivity)]

    def test_merge(self):
        self.assertEqual(len(set(self.repair("merge"))), 1)

    def test_move(self):
        a,b,c = self.repair("move")
        self.assertNotEqual(b,c)
        self.assertIn(a,[b,c])
