"""Regression tests for the quest DAG, event stream, and current world."""
import unittest
from contextlib import closing

from chronicle import store


def followup():
    return {
        "id": "q5", "title": "След на кладке", "description": "Узнать клеймо мастера.",
        "parents": ["q4"],
        "events": [{
            "description": "На камне нашли подпись Миры.",
            "entities": [{"id": "mira", "kind": "character", "name": "Мира",
                          "description": "Каменщица из порта."}],
            "relations": [{"source": "mira", "target": "grotto", "kind": "seal",
                           "description": "Мира закрыла вход в грот.", "score": None}],
        }],
    }


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(":memory:")
        self.addCleanup(self.db.close)
        store.initialize(self.db, store.read_json(store.STORY))

    def test_links_and_unlocking(self):
        state = store.snapshot(self.db)
        self.assertEqual(len(state["timeline"]), 1)
        self.assertIsNone(state["timeline"][0]["quest_id"])
        self.assertEqual({e["id"] for e in state["entities"]}, {"iva", "tim", "bell", "beacon"})
        quests = {q["id"]: q for q in state["quests"]}
        self.assertCountEqual(quests["q1"]["children"], ["q2", "q3"])
        self.assertCountEqual(quests["q4"]["parents"], ["q2", "q3"])
        for step, expected in [(None, ["q1"]), ("q1", ["q2", "q3"]), ("q3", ["q2"]),
                               ("q2", ["q4"]), ("q4", [])]:
            if step:
                store.finish(self.db, step)
            self.assertCountEqual([q["id"] for q in store.snapshot(self.db)["quests"]
                                   if q["status"] == "available"], expected)

    def test_parallel_branches_preserve_world_and_record_actual_order(self):
        store.finish(self.db, "q1", "q2", "q3", "q4")
        a = store.snapshot(self.db)
        with closing(store.connect(":memory:")) as other:
            story = store.read_json(store.STORY)
            story["quests"].reverse()  # input order need not be topological
            store.initialize(other, story)
            store.finish(other, "q1", "q3", "q2", "q4")
            b = store.snapshot(other)
        self.assertCountEqual(a["entities"], b["entities"])
        self.assertCountEqual(a["relations"], b["relations"])
        for state, pair in [(a, ["q2", "q3"]), (b, ["q3", "q2"])]:
            events = state["timeline"]
            self.assertEqual([e["quest_id"] for e in events], [None, "q1", *pair, "q4", "q4"])
            self.assertEqual([e["seq"] for e in events], list(range(1, 7)))
            self.assertEqual([e["id"] for e in events[-1]["entities"]], ["grotto"])

    def test_numeric_and_text_history(self):
        store.finish(self.db, "q1", "q2", "q3", "q4")
        state = store.snapshot(self.db)

        def history(key):
            return [c for e in state["timeline"] for c in e["changes"]
                    if store.edge_key(c["after"]) == key]

        trust = history(("iva", "arden", "trust"))
        self.assertIsNone(trust[0]["before"])
        self.assertEqual([c["after"]["score"] for c in trust], [-40, 25, 80])
        self.assertEqual([c["delta"] for c in trust], [None, 65, 55])
        resonance = history(("echo", "bell", "resonance"))
        self.assertEqual(len(resonance), 2)
        self.assertIsNone(resonance[-1]["delta"])
        self.assertNotEqual(resonance[0]["after"]["description"], resonance[1]["after"]["description"])
        for changes in (trust, resonance):
            for old, new in zip(changes, changes[1:]):
                self.assertEqual(new["before"], old["after"])
            self.assertIn(changes[-1]["after"], state["relations"])
            self.assertNotIn(changes[0]["after"], state["relations"])

    def test_finish_batch_rolls_back(self):
        initial = store.snapshot(self.db)
        for ids in [("q1", "q2", "q4"), ("q1", "q1"), ("q1", "unknown")]:
            with self.subTest(ids=ids), self.assertRaises(store.Invalid):
                store.finish(self.db, *ids)
            self.assertEqual(store.snapshot(self.db), initial)

    def test_proposal_and_completion_are_separate(self):
        store.finish(self.db, "q1", "q2", "q3", "q4")
        before = store.snapshot(self.db)
        store.add_plan(self.db, before, followup())
        planned = store.snapshot(self.db)
        self.assertEqual(planned["quests"][-1]["status"], "available")
        self.assertEqual(planned["quests"][-2]["children"], ["q5"])
        for field in ("entities", "relations", "timeline"):
            self.assertEqual(before[field], planned[field])
        with self.assertRaises(store.Invalid):  # stale proposal from the same world revision
            store.add_plan(self.db, before, dict(followup(), id="q6", title="Следы"))
        with self.assertRaises(store.Invalid):  # same new entity reserved by q5
            store.add_plan(self.db, planned, dict(followup(), id="q6", title="Следы"))
        store.finish(self.db, "q5")
        done = store.snapshot(self.db)
        self.assertEqual(done["timeline"][-1]["quest_id"], "q5")
        self.assertIn(followup()["events"][0]["entities"][0], done["entities"])

    def test_invalid_plans_leave_no_traces(self):
        store.finish(self.db, "q1", "q2", "q3", "q4")
        state = store.snapshot(self.db)
        for changes in [dict(target="unknown"), dict(target="mira"), dict(score=20),
                        dict(target="iva", score=101), dict(target="iva", score=True)]:
            q = followup()
            q["events"][0]["relations"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(store.Invalid):
                store.add_plan(self.db, state, q)
        self.assertEqual(store.snapshot(self.db), state)

    def test_bad_dependencies_roll_back_schema_and_data(self):
        for fault in ("cycle", "missing", "parallel_write", "missing_ancestor"):
            story = store.read_json(store.STORY)
            q1, q2, q3, q4 = story["quests"]
            if fault == "cycle":
                q1["parents"] = ["q4"]
            elif fault == "missing":
                q4["parents"] = ["missing"]
            elif fault == "parallel_write":
                trust = q2["events"][0]["relations"][0]
                q3["events"][0]["relations"].append(dict(trust, score=45))
            else:
                q3["parents"] = []  # q3 uses the sword introduced by q1
            with self.subTest(fault=fault), closing(store.connect(":memory:")) as db:
                with self.assertRaises(store.Invalid):
                    store.initialize(db, story)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0], 0)

    def test_followup_requires_causal_ancestry(self):
        q = followup()
        event = q["events"][0]
        event["entities"] = []
        store.finish(self.db, "q1", "q2", "q3", "q4")
        state = store.snapshot(self.db)
        # New node from q4, last update in q4, and indirect dependency on q3.
        for source, target, kind, score in (("arden", "grotto", "visit", None),
                                             ("iva", "arden", "trust", 95),
                                             ("echo", "bell", "resonance", None)):
            event["relations"] = [dict(source=source, target=target, kind=kind, score=score,
                                       description="Изменённая связь")]
            with self.subTest(kind=kind):
                with self.assertRaises(store.Invalid):
                    store.validate_next(state, dict(q, parents=["q1"]))
                store.validate_next(state, q)
