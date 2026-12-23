from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from backend.AI import tools
from backend.context.flow import Matching, threads
from backend.context.items import Item, Rows, build_items
from backend.context.representations import embed_items
from backend.context.review import Correction


class ActivityContentTests(TestCase):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def item(self, body, similarity=1.0):
        return Item(self.now, self.now, "point", "browser", "gmail", "Confirmation",
                    vec=np.array([similarity, (1 - similarity**2)**.5]), body_vec=body)

    def test_same_title_distinct_bodies_and_missing_content(self):
        pair = [self.item(np.array([1., 0.])), self.item(np.array([0., 1.]))]
        self.assertEqual(len(threads(pair, Matching(body_weight=0))), 1)
        self.assertEqual(len(threads(pair)), 2)
        pair[1].body_vec = None
        self.assertEqual(len(threads(pair)), 1)

    def test_related_content_can_bridge_only_above_floor(self):
        body = np.array([1., 0.])
        for similarity, expected in ((.62, 1), (.55, 2)):
            pair = [self.item(body), self.item(body, similarity)]
            self.assertEqual(len(threads(pair, Matching(body_weight=0))), 2)
            self.assertEqual(len(threads(pair)), expected)

    def test_workspace_conflict_is_a_soft_penalty(self):
        for anchor, similarity, expected in (
            ("repo:ml-lab", .76, 2), ("repo:ml-lab", .95, 1),
            ("folder:Core", .76, 1), ("doc:guide.pdf", .76, 1),
        ):
            pair = [self.item(None), self.item(None, similarity)]
            pair[0].anchors = {"folder:dev@host: /work/core"}
            pair[1].anchors = {anchor}
            self.assertEqual(len(threads(pair)), expected)

    def test_deduplicate_and_bound_excerpts(self):
        items = [self.item(None) for _ in range(3)]
        for item in items[:2]:
            item.content = {"accessible_text": "one two three four five six " * 100}
        items[2].content = {"body": "Loading..."}
        def encode(texts):
            self.assertEqual(len(texts), 2)
            self.assertEqual(max(map(len, texts)), 1200)
            return np.eye(2)
        embed_items(items, encode)
        self.assertIs(items[0].body_vec, items[1].body_vec)
        self.assertIsNone(items[2].body_vec)

    def test_same_page_name_different_focus_spans(self):
        rows = Rows()
        for i in range(3):
            start = self.now + timedelta(minutes=i)
            rows.desktop.append(dict(id=i, application="Firefox", window_title="Confirmation",
                                     started_at=start, ended_at=start + timedelta(seconds=30)))
        for i, seconds in enumerate((5, 125, 135, 600)):
            rows.captures.append(dict(id=i, type="email_view", adapter="gmail", title="Confirmation",
                                      occurred_at=self.now + timedelta(seconds=seconds), data={"body": str(i)}))
        items = build_items(rows).items
        self.assertEqual([i.content.get("body") for i in items], ["0", None, "1", "2", "3"])
        self.assertEqual([len(i.refs) for i in items], [2, 1, 2, 1, 1])

    @patch.object(tools.llm, "generate_response", return_value='{"action":"keep"}')
    def test_review_defaults_to_no_reasoning(self, generate):
        tools.structured("Review", {}, Correction)
        self.assertEqual(generate.call_args.kwargs["reasoning"], 0)
