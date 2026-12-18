"""Deterministic fixtures, never submitted as model responses in the experiment."""
import csv
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from chronicle import __main__ as cli
from chronicle import generation as g
from chronicle import store
from chronicle.viewer import render


def answer():
    return {
        "title": "Соль на растворе",
        "description": "Арден просит найти мастера по печати на замурованном входе в грот.",
        "event": "Каменщица Нара признала печать и показала Ардену вентиляционный колодец.",
        "entities": [{"id": "new1", "kind": "character", "name": "Нара",
                      "description": "Каменщица из порта, работала в штольнях."}],
        "relations": [
            {"source": "new1", "target": "grotto", "kind": "knows",
             "description": "Нара знает второй путь в грот.", "score": None},
            {"source": "arden", "target": "grotto", "kind": "goal",
             "description": "Арден готовит спуск через колодец к команде.", "score": None},
        ],
    }


def response(obj):
    return {"message": {"content": store.pack(obj)}, "done_reason": "stop",
            "prompt_eval_count": 123, "eval_count": 98}


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(":memory:")
        self.addCleanup(self.db.close)
        store.initialize(self.db, store.read_json(store.STORY))
        store.finish(self.db, "q1", "q3", "q2")

    def test_graph_frontier_and_no_future(self):
        state = store.snapshot(self.db)
        parents = g.select_parents(state)
        self.assertCountEqual(parents, ["q2", "q3"])
        ctx = g.context(state, parents)
        self.assertNotIn("грот", store.pack(ctx).lower())
        self.assertNotIn("q4", store.pack(ctx))
        self.assertEqual([e["quest"] for e in ctx["история"]], ["q1", "q3", "q2"])
        self.assertIn("самозванцем", store.pack(ctx))
        self.assertNotIn("самозванцем", store.pack(g.context(state, parents, False)))
        with self.assertRaises(store.Invalid):
            g.select_parents(state, ["q4"])

    def test_retry_after_bad_relation_and_invalid_json(self):
        store.finish(self.db, "q4")
        state = store.snapshot(self.db)
        bad = answer()
        bad["relations"][0]["target"] = "missing"
        queue = iter([{"message": {"content": "??"}}, response(bad), response(answer())])
        requests = []

        def send(body):
            requests.append(body)
            return next(queue)
        out = g.generate(state, seed=10, call=send)
        self.assertIsNotNone(out["quest"])
        self.assertEqual(out["quest"]["parents"], ["q4"])
        self.assertEqual([req["options"]["seed"] for req in requests], [10, 11, 12])
        self.assertIn("missing", requests[-1]["messages"][-1]["content"])
        self.assertEqual(out["quest"]["events"][0]["relations"][0]["source"], "q5_new1")
        self.assertEqual(state, store.snapshot(self.db))
        store.add_plan(self.db, state, out["quest"], "ollama")
        store.finish(self.db, "q5")
        done = store.snapshot(self.db)
        self.assertEqual(done["timeline"][-1]["entities"][0]["name"], "Нара")
        self.assertEqual(g.select_parents(done), ["q5"])
        self.assertIn("колодец", store.pack(g.context(done, ["q5"])))

    def test_no_unrelated_or_invalid_links(self):
        store.finish(self.db, "q4")
        state = store.snapshot(self.db)
        ctx = g.context(state, ["q4"])
        for src, dst in [("new2", "grotto"), ("echo", "bell"), ("new1", "new1")]:
            obj = answer()
            obj["relations"] = [dict(obj["relations"][0], source=src, target=dst)]
            with self.assertRaises(store.Invalid):
                g.proposal(state, ctx, obj)
        bad = {"message": {"content": store.pack(answer())}, "done_reason": "length"}
        result = g.generate(state, call=lambda _: bad)
        self.assertIsNone(result["quest"])
        self.assertEqual(len(result["attempts"]), 3)
        self.assertEqual(state, store.snapshot(self.db))

    def test_event_can_reference_unchanged_numeric_and_text_relations(self):
        store.finish(self.db, "q4")
        before = store.snapshot(self.db)
        edges = [r for r in before["relations"] if store.edge_key(r) in {
            ("iva", "arden", "trust"), ("arden", "grotto", "goal")}]
        self.assertEqual(len(edges), 2)
        obj = dict(answer(), entities=[], relations=edges,
                   event="Ива и Арден нашли на кладке подпись мастера.")
        record = g.generate(before, call=lambda _: response(obj))
        self.assertEqual(len(record["attempts"]), 1)
        self.assertIsNone(record["attempts"][0]["error"])
        store.add_plan(self.db, before, record["quest"], "llama")
        store.finish(self.db, "q5")
        after = store.snapshot(self.db)
        self.assertCountEqual(before["relations"], after["relations"])
        event = after["timeline"][-1]
        self.assertEqual(event["description"], obj["event"])
        self.assertEqual(len(event["changes"]), 2)
        for change in event["changes"]:
            self.assertEqual(change["before"], change["after"])
            self.assertEqual(change["delta"], None if change["after"]["score"] is None else 0)
        self.assertIn(obj["event"], g.context(after, ["q5"])["продолжить"][0]["results"])
        for bad in ([edges[0], edges[0]], [dict(next(r for r in edges if r["score"] is not None), score=None)]):
            with self.assertRaises(store.Invalid):
                g.proposal(before, record["context"], dict(obj, relations=bad))

    def test_serialized_text_cannot_close_script(self):
        state = store.snapshot(self.db)
        state["title"] = "</script><script>alert(1)</script>"
        self.assertNotIn(state["title"], render(state))

    def test_third_attempt_limits_numeric_changes_to_valid_edges(self):
        store.finish(self.db, "q4")
        state = store.snapshot(self.db)
        out = g.generate(state, call=lambda _: response({}), attempts=3)
        formats = [a["format"]["properties"] for a in out["attempts"]]
        self.assertEqual(formats[0]["entities"]["maxItems"], 2)
        self.assertEqual(formats[1]["entities"]["maxItems"], 0)
        choices = formats[2]["relations"]["items"]["anyOf"]
        kinds = {c["properties"]["kind"]["enum"][0]: c["properties"]["score"] for c in choices}
        self.assertEqual(kinds["goal"], {"type": "null"})
        self.assertEqual(kinds["trust"]["type"], "integer")
        self.assertEqual(state, store.snapshot(self.db))

    def test_default_and_legacy_requests_allow_general_quests_on_every_attempt(self):
        store.finish(self.db, "q4")
        for kwargs in ({}, {"style": "clue"}):
            with self.subTest(kwargs=kwargs):
                result = g.generate(store.snapshot(self.db), call=lambda _: response({}), **kwargs)
                self.assertEqual(result["style"], "quest")
                self.assertIn("новый квест", result["system"])
                self.assertIn("задание", result["request"])
                messages = [result["system"], result["request"]]
                messages.extend(msg["content"] for a in result["attempts"] for msg in a["correction"])
                self.assertNotRegex(" ".join(messages).lower(), "улик|расследован|находк|фэнтези")

    def test_local_http_compare_add_and_finish(self):
        """Real HTTP transport, simulated Ollama daemon at a private ephemeral port."""
        records = []

        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                records.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(store.pack(response(answer())).encode())

        api = HTTPServer(("127.0.0.1", 0), Fake)
        self.addCleanup(api.server_close)
        threading.Thread(target=api.serve_forever, kwargs={"poll_interval": .03}, daemon=True).start()
        self.addCleanup(api.shutdown)
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            path = Path(tmp) / "game.sqlite3"
            dest = Path(tmp) / "trials"
            dest.mkdir()

            def run(*args):
                with patch.object(sys, "argv", ["chronicle", "--db", str(path), *args]):
                    cli.main()

            run("init", "--played")
            original = store.read_json(path.with_suffix(".json"))
            with patch.object(g, "URL", f"http://127.0.0.1:{api.server_port}/api/chat"), \
                    patch.object(cli, "results_dir", return_value=dest):
                run("compare", "--runs", "1", "--backend", "ollama")
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0]["options"], records[1]["options"])
            self.assertEqual(records[0]["format"], records[1]["format"])
            self.assertCountEqual(["история" in r["messages"][1]["content"] for r in records], [True, False])
            with (dest / "metrics.csv").open(encoding="utf-8-sig") as file:
                self.assertEqual([r["valid"] for r in csv.DictReader(file, delimiter=";")], ["1", "1"])
            self.assertNotIn("history", (dest / "blind.csv").read_text(encoding="utf-8"))
            run("view")
            self.assertEqual(original, store.read_json(path.with_suffix(".json")))
            run("add", str(dest / "raw" / "R001.json"))
            with self.assertRaises(store.Invalid):
                run("add", str(dest / "raw" / "R002.json"))
            run("finish", "q5")
            self.assertEqual(store.read_json(path.with_suffix(".json"))["timeline"][-1]["quest_id"], "q5")
            self.assertIn("Соль на растворе", path.with_suffix(".html").read_text(encoding="utf-8"))
