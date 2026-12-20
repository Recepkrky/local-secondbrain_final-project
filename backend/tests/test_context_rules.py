import unittest
import numpy as np
from backend.context.context_rules import ContextView, decide

class ContextRuleTests(unittest.TestCase):
    def test_shared_anchor_and_different_anchor_rules(self):
        view = ContextView(1)
        view.add(np.array([1., 0.]), 600, "repo:core", False)
        self.assertEqual(decide(np.array([0., 1.]), "repo:core", 1, [view], False).method, "rule")
        self.assertIsNone(decide(np.array([1., 0.]), "repo:other", 1, [view], False).context_id)

    def test_brief_work_can_join_but_cannot_open_context(self):
        view = ContextView(1)
        view.add(np.array([1., 0.]), 600, None, False)
        self.assertEqual(decide(np.array([1., 0.]), None, 1, [view], False).context_id, 1)
        self.assertFalse(decide(np.array([0., 1.]), None, 1, [], True).create)

    def test_ambiguous_similarity_remains_unassigned(self):
        views = [ContextView(1), ContextView(2)]
        for view in views:
            view.add(np.array([1., 0.]), 600, None, False)
        self.assertIsNone(decide(np.array([1., 0.]), None, 1, views, False).context_id)
