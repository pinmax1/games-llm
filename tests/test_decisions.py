"""Proposal decisions only affect the chosen world, never the source result files."""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from chronicle import generation, store
from tests.test_generation import answer, response


class DecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "world.sqlite3"
        self.db = store.connect(self.path)
        self.addCleanup(self.db.close)
        store.initialize(self.db, store.read_json(store.STORY))
        store.finish(self.db, "q1", "q3", "q2", "q4")
        self.base = store.snapshot(self.db)
        record = generation.generate(self.base, call=lambda _: response(answer()))
        self.source, self.a = record["revision"], record["quest"]
        self.b = dict(self.a, title="Проверка клейма")
        self.key = store.decision_key(self.source, self.a)

    def decide(self, action, quest, source=None):
        current = store.revision(store.snapshot(self.db))
        store.decide(self.db, action, current, source or self.source, quest, "llama")

    def test_existing_generation_matches_comparison_before_and_after_replacement(self):
        store.add_plan(self.db, self.base, self.a, "ollama")
        state = store.snapshot(self.db)
        previous, pending = store.review_base(state)
        self.assertEqual(previous, self.base)
        self.assertEqual(store.revision(previous), self.source)
        self.assertEqual(store.decision_key(self.source, pending), self.key)
        self.assertEqual(state, store.snapshot(self.db))
        with self.assertRaises(store.Invalid):
            self.decide("accept", self.b)
        self.decide("replace", self.b)
        previous, pending = store.review_base(store.snapshot(self.db))
        self.assertEqual(previous, self.base)
        self.assertEqual(pending["title"], self.b["title"])
        self.assertEqual(pending["origin"], "llama")
        self.assertEqual(store.review_rejected(self.db), set())
        self.decide("replace", self.a)
        self.assertEqual(store.snapshot(self.db)["quests"][-2]["children"], ["q5"])

    def test_reject_restore_and_accept(self):
        with self.assertRaises(store.Invalid):
            self.decide("replace", self.a)
        self.decide("reject", self.a)
        with closing(store.connect(self.path)) as second:
            self.assertEqual(store.review_rejected(second), {self.key})
            self.assertEqual(store.snapshot(second), self.base)
        with self.assertRaises(store.Invalid):
            self.decide("accept", self.a)
        self.decide("restore", self.a)
        self.assertEqual(store.snapshot(self.db), self.base)
        self.decide("accept", self.a)
        state = store.snapshot(self.db)
        self.assertEqual(state["timeline"], self.base["timeline"])
        self.decide("reject", self.b)
        self.assertEqual(state, store.snapshot(self.db))
        self.decide("reject", state["quests"][-1])
        self.assertEqual(store.snapshot(self.db), self.base)
        self.assertEqual(store.review_rejected(self.db), {self.key, store.decision_key(self.source, self.b)})

    def test_finish_requires_exact_plan_and_commits_events_once(self):
        self.decide("accept", self.a)
        with self.assertRaises(store.Invalid):
            self.decide("finish", self.b)
        self.decide("finish", self.a)
        state = store.snapshot(self.db)
        self.assertEqual(state["quests"][-1]["status"], "completed")
        self.assertEqual(state["timeline"][-1]["quest_id"], "q5")
        self.assertEqual(len(state["timeline"]), len(self.base["timeline"]) + 1)
        self.assertEqual(store.review_base(state), (state, None))
        for action in ("reject", "finish", "replace"):
            with self.subTest(action=action), self.assertRaises(store.Invalid):
                self.decide(action, self.a, store.revision(state))
        self.assertEqual(store.snapshot(self.db), state)

    def test_authored_plans_are_protected(self):
        store.add_plan(self.db, self.base, self.a)
        state = store.snapshot(self.db)
        self.assertEqual(store.review_base(state), (state, None))
        for action in ("reject", "finish", "replace"):
            with self.subTest(action=action), self.assertRaises(store.Invalid):
                self.decide(action, self.a, store.revision(state))
        self.assertEqual(store.snapshot(self.db), state)
        self.assertEqual(store.review_rejected(self.db), set())

    def test_stale_source_or_invalid_replacement_does_not_remove_plan(self):
        self.decide("accept", self.a)
        state = store.snapshot(self.db)
        for action in ("reject", "replace", "finish"):
            with self.subTest(action=action), self.assertRaises(store.Invalid):
                self.decide(action, self.a if action != "replace" else self.b, "old revision")
        with self.assertRaises(store.Invalid):
            self.decide("replace", dict(self.b, parents=["unknown"]))
        self.assertEqual(store.snapshot(self.db), state)
        self.assertEqual(store.review_rejected(self.db), set())

    def test_same_size_replacement_blocks_stale_tabs_and_inflight_generation(self):
        self.decide("accept", self.a)
        stale = store.snapshot(self.db)
        self.decide("replace", self.b)
        with self.assertRaises(store.Invalid):
            store.decide(self.db, "replace", store.revision(stale), self.source, self.a)
        independent = dict(self.a, id="q6", title="Другое поручение", events=[
            {"description": "На мыс пришёл гость.", "entities": [], "relations": []}])
        store.validate_next(stale, independent)
        with self.assertRaises(store.Invalid):
            store.add_plan(self.db, stale, independent)
        self.assertEqual(store.snapshot(self.db)["quests"][-1]["title"], self.b["title"])
