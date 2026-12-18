"""Scenarios can start with one event or with authored quests in a chosen order."""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from chronicle import generation, store


class OpeningTests(unittest.TestCase):
    def test_seed_only_can_generate_choose_and_complete_first_quest(self):
        seed = dict(title="Сад", initial=dict(description="В саду растёт дуб.", relations=[], entities=[
            dict(id="oak", kind="place", name="Дуб", description="Ветви низко над землёй.")]))
        answer = dict(title="Гнездо", description="Загляни в ветви.", event="На дубе нашли гнездо.",
                      entities=[dict(id="new1", kind="item", name="Гнездо", description="Спрятано в ветках.")],
                      relations=[dict(source="oak", target="new1", kind="contains",
                                      description="На дубе есть гнездо.", score=None)])
        replies = iter([{}, answer])
        with tempfile.TemporaryDirectory() as tmp, closing(store.connect(":memory:")) as db:
            path = Path(tmp) / "world.json"
            path.write_text(store.pack(seed), encoding="utf-8")
            store.play_opening(db, path)
            before = store.snapshot(db)
            record = generation.generate(before, call=lambda _: {"message": {"content": store.pack(next(replies))}})
            self.assertEqual(record["context"]["сущности"], seed["initial"]["entities"])
            self.assertEqual(record["context"]["продолжить"], [])
            for attempt in record["attempts"]:
                self.assertEqual(attempt["format"]["properties"]["entities"]["minItems"], 1)
            repair = record["attempts"][1]["format"]["properties"]["relations"]["items"]["properties"]
            self.assertEqual(repair["source"]["enum"], ["oak"])
            self.assertEqual(repair["target"]["enum"], ["new1"])
            self.assertEqual(repair["score"], {"type": "null"})
            quest = record["quest"]
            self.assertEqual((quest["id"], quest["parents"]), ("q1", []))
            store.decide(db, "accept", store.revision(before), record["revision"], quest)
            planned = store.snapshot(db)
            self.assertEqual(store.review_base(planned)[0], before)
            store.decide(db, "finish", store.revision(planned), record["revision"], quest)
            self.assertEqual(generation.select_parents(store.snapshot(db)), ["q1"])
            self.assertEqual(store.read_json(path), seed)

    def test_opening_respects_dependencies_and_separate_play_order(self):
        def quest(key, *parents):
            return dict(id=key, title=key, description=key, parents=list(parents),
                        events=[dict(description=key, entities=[], relations=[])])

        seed = dict(title="История", initial=dict(description="Старт", entities=[], relations=[]),
                    quests=[quest("q2", "q1"), quest("q1"), quest("q3")])
        for order in (None, ["q1", "q3", "q2"]):
            with self.subTest(order=order), closing(store.connect(":memory:")) as db:
                story = dict(seed, play_order=order) if order else seed
                store.initialize(db, story, played=True)
                state = store.snapshot(db)
                self.assertEqual([q["id"] for q in state["quests"]], ["q1", "q2", "q3"])
                self.assertEqual([e["quest_id"] for e in state["timeline"][1:]], order or ["q1", "q2", "q3"])
        for order in (["q1"], ["q1", "q2", "q2"], ["q2", "q1", "q3"]):
            with self.subTest(order=order), closing(store.connect(":memory:")) as db:
                with self.assertRaises(store.Invalid):
                    store.initialize(db, dict(seed, play_order=order), played=True)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0], 0)
