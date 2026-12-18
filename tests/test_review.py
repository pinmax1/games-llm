"""Use the real loopback API and SQLite in a temporary project. Only Qwen is simulated."""
import json
import tempfile
import threading
import unittest
from contextlib import closing, nullcontext, redirect_stdout
from http.client import HTTPConnection
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from chronicle import generation, review, store
from tests.test_generation import answer, response


class ReviewTests(unittest.TestCase):
    def setUp(self):
        # Never probe the developer's GPU, weights or Ollama during HTTP tests.
        available = patch.object(review.local, "available_models", return_value=[generation.MODEL])
        self.models = available.start()
        self.addCleanup(available.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.library = review.Library(tmp.name)
        folder = self.library.root / "beacon"
        folder.mkdir()
        (folder / "world.json").write_bytes(store.STORY.read_bytes())
        self.desk = self.library.open("beacon")
        self.initial = store.read_json(folder / "state.json")
        self.raw = self.desk.root / "compare_20261218_111111_123" / "raw"
        self.raw.mkdir(parents=True)
        variants = [answer(), dict(answer(), title="Колодец"), {}]
        for i, variant in enumerate(variants, 1):
            record = generation.generate(self.initial, attempts=1, seed=i,
                                         call=lambda _: response(variant))
            record["backend"] = "llama"
            (self.raw / f"R{i:03d}.json").write_text(store.pack(record), encoding="utf-8")
        self.httpd = review.server(self.library, 0)
        self.addCleanup(self.httpd.server_close)
        threading.Thread(target=self.httpd.serve_forever, args=(.03,), daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.host = f"127.0.0.1:{self.httpd.server_port}"
        self.data = self.request("/api/state")
        a, b, _ = self.data["runs"][0]["items"]
        self.a, self.b = a["key"], b["key"]

    def request(self, path, payload=None, expected=200, story="beacon", **headers):
        if story:
            path += ("&" if "?" in path else "?") + urlencode({"story": story})
        body = None if payload is None else store.pack(payload).encode("utf-8")
        defaults = {} if body is None else {
            "Origin": "http://" + self.host, "Content-Type": "application/json",
            "X-Quest-Token": self.desk.token}
        with closing(HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)) as http:
            http.request("GET" if body is None else "POST", path, body, defaults | headers)
            reply = http.getresponse()
            text = reply.read().decode("utf-8")
            self.assertEqual(reply.status, expected, text[:400])
            if reply.headers.get_content_type() == "text/html":
                return text
            result = json.loads(text)
            if expected >= 400:
                self.assertIn("error", result)
            return result

    def act(self, action, key, expected=200, **extra):
        payload = {"action": action, "version": self.data["version"], "key": key, **extra}
        with redirect_stdout(StringIO()):
            result = self.request("/api/action", payload, expected)
        if expected == 200:
            self.data = result["data"]
            self.assertEqual(self.data, self.request("/api/state"))
        return result

    def test_second_launch_reopens_existing_site(self):
        root = self.library.root / "beacon" / ".."
        with patch.object(store, "EXAMPLES", root), \
                patch.object(review.LibraryServer, "serve_forever") as serve, \
                patch.object(review.webbrowser, "open") as browser, redirect_stdout(StringIO()):
            review.serve(port=self.httpd.server_port)
            serve.assert_not_called()
            browser.assert_called_once_with(f"http://{self.host}/")

    def test_second_launch_does_not_open_another_copy(self):
        info = self.request("/api/stories", story=None)
        self.assertRegex(info["library_id"], r"^[0-9a-f]{64}$")
        self.assertNotIn(self.library.root.name, store.pack(info))
        with tempfile.TemporaryDirectory() as other, patch.object(store, "EXAMPLES", Path(other)), \
                patch.object(review.LibraryServer, "serve_forever") as serve, \
                patch.object(review.webbrowser, "open") as browser:
            with self.assertRaisesRegex(store.Invalid, "другой копией.*--port"):
                review.serve(port=self.httpd.server_port, story="beacon")
            serve.assert_not_called()
            browser.assert_not_called()
            self.assertEqual(list(Path(other).iterdir()), [])

    def test_select_replace_finish_and_open_world(self):
        original = (self.raw / "R001.json").read_bytes()
        self.assertIn(self.desk.token, self.request("/"))
        self.act("accept", self.a, quest={"id": "ignored", "title": "wrong"})
        self.assertEqual(self.data["pending"]["quest"]["title"], answer()["title"])
        self.act("accept", self.b, 409)
        old = self.data["version"]
        self.act("replace", self.b)
        self.act("finish", self.a, 409, version=old)
        self.act("finish", self.a, 409)
        self.assertEqual(self.data["pending"]["key"], self.b)
        state = store.read_json(self.desk.path.with_name("state.json"))
        self.assertEqual(state["timeline"], self.initial["timeline"])
        self.assertEqual(state["quests"][-1]["status"], "available")
        self.assertIn("Колодец", self.request("/?view=world"))
        self.act("finish", self.b)
        self.assertIsNone(self.data["pending"])
        self.assertEqual([i["status"] for i in self.data["runs"][0]["items"]],
                         ["stale", "completed", "invalid"])
        self.act("finish", self.b, 409)
        self.act("reject", self.b, 409)
        self.act("accept", self.a, 409)
        with closing(store.connect(self.desk.path)) as db:
            state = store.snapshot(db)
        self.assertEqual(state["timeline"][-1]["quest_id"], "q5")
        self.assertEqual(len(state["timeline"]), len(self.initial["timeline"]) + 1)
        self.assertEqual((self.raw / "R001.json").read_bytes(), original)
        self.assertEqual(self.desk.path.with_name("world.json").read_bytes(), store.STORY.read_bytes())
        self.assertEqual(store.read_json(self.desk.path.with_name("state.json")), state)
        self.assertEqual(list(self.library.root.rglob("*.html")), [])

    def test_reject_restore_and_reject_pending(self):
        before = self.data
        self.act("reject", self.a)
        self.assertEqual(before["revision"], self.data["revision"])
        self.assertNotEqual(before["version"], self.data["version"])
        self.assertEqual(self.data["runs"][0]["items"][0]["status"], "rejected")
        self.act("accept", self.b, 409, version=before["version"])
        self.act("accept", self.a, 409)
        self.act("restore", self.a)
        self.assertEqual(self.data, before)
        self.act("accept", self.a)
        self.act("reject", self.a)
        self.assertIsNone(self.data["pending"])
        self.assertEqual(self.data["revision"], before["revision"])
        self.act("accept", self.b)
        self.assertEqual(self.data["pending"]["key"], self.b)

    def test_missing_original_run_still_shows_pending_plan(self):
        self.act("accept", self.a)
        (self.raw / "R001.json").rename(self.raw / "moved.json")
        self.data = self.request("/api/state")
        self.assertEqual(self.data["pending"]["key"], self.a)
        self.act("finish", self.a)
        self.assertIsNone(self.data["pending"])

    def test_reject_plan_after_source_removed_keeps_recoverable_copy(self):
        self.act("accept", self.a)
        (self.raw / "R001.json").rename(self.raw / "moved.json")
        self.act("reject", self.a)
        self.assertIsNone(self.data["pending"])
        self.act("restore", self.a)
        self.act("accept", self.a)
        self.assertEqual(self.data["pending"]["key"], self.a)

    def test_identical_proposals_share_decisions_across_batches(self):
        repeat = self.desk.root / "generate_20261218_111112_123"
        repeat.mkdir()
        (repeat / "R001.json").write_bytes((self.raw / "R001.json").read_bytes())
        self.data = self.request("/api/state")
        for action, status in (("reject", "rejected"), ("restore", "ready"), ("accept", "planned")):
            self.act(action, self.a)
            self.assertEqual([run["items"][0]["status"] for run in self.data["runs"]], [status, status])

    def test_invalid_missing_and_corrupt_records_cannot_be_accepted(self):
        invalid = self.data["runs"][0]["items"][-1]
        self.assertEqual(invalid["status"], "invalid")
        self.assertTrue(invalid["attempts"][0]["error"])
        self.act("accept", invalid["key"], 409)
        self.act("accept", "../R001.json", 409)
        (self.raw / "R001.json").write_text("{", encoding="utf-8")
        self.assertTrue(self.request("/api/state")["warnings"])
        self.act("accept", self.a, 409)
        self.assertIsNone(self.request("/api/state")["pending"])

    def test_requests_require_local_host_origin_json_and_session_token(self):
        payload = dict(action="accept", key=self.a, version=self.data["version"])
        self.request("/api/state", expected=403, Host="other.invalid")
        for headers in ({"Host": "other.invalid"}, {"Origin": "null"},
                        {"Origin": "https://other.invalid"}, {"X-Quest-Token": "bad"},
                        {"Content-Type": "text/plain"}):
            with self.subTest(headers=headers):
                self.request("/api/action", payload, 403, **headers)
        self.request("/world.sqlite3", expected=404)
        self.assertEqual(self.data, self.request("/api/state"))

    def test_generated_text_cannot_close_the_embedded_data_block(self):
        record = store.read_json(self.raw / "R003.json")
        unsafe = "</script><script>alert('unsafe')</script>"
        record["attempts"][0]["answer"] = unsafe
        record["system"] = unsafe
        record["request"] = unsafe
        record["attempts"][0]["correction"] = [{"role": "user", "content": unsafe}]
        (self.raw / "R003.json").write_text(store.pack(record), encoding="utf-8")
        page = self.request("/")
        self.assertIn("alert('unsafe')", page)
        self.assertNotIn(unsafe, page)

    def test_prompts_match_saved_messages_and_attempt_schemas(self):
        replies = iter([response({}), response(answer())])
        record = generation.generate(self.initial, attempts=2, seed=3, call=lambda _: next(replies))
        record.update(system="Ранняя инструкция", request="Прежние факты мира")
        path = self.raw / "R003.json"
        path.write_text(store.pack(record), encoding="utf-8")
        item = self.request("/api/state")["runs"][0]["items"][2]
        self.assertEqual(item["system"], record["system"])
        self.assertEqual(item["request"], record["request"])
        self.assertNotEqual(item["attempts"][0]["format"], item["attempts"][1]["format"])
        for saved, shown in zip(record["attempts"], item["attempts"]):
            self.assertEqual(shown["correction"], saved["correction"])
            self.assertEqual(shown["format"], saved["format"])
        for a in record["attempts"]:
            del a["correction"], a["format"]
        path.write_text(store.pack(record), encoding="utf-8")
        legacy = self.request("/api/state")["runs"][0]["items"][2]
        self.assertEqual(legacy["attempts"][0]["format"], record["schema"])
        self.assertIsNone(legacy["attempts"][1]["format"])
        self.assertIsNone(legacy["attempts"][1]["correction"])
        self.assertEqual(legacy["request"], record["request"])

    def test_generating_an_alternative_keeps_selected_quest(self):
        self.act("accept", self.a)
        reply = response(dict(answer(), title="Ключ у причала"))
        with patch.object(review.local, "backend", return_value=nullcontext((lambda _: reply, "llama"))):
            run = self.act("generate", None)["run"]
        folder = self.desk.root / run
        self.assertFalse((folder / "quests.html").exists())
        self.assertEqual(store.read_json(folder / "input.json"), self.initial)
        self.assertEqual(self.data["pending"]["key"], self.a)
        generated = next(r for r in self.data["runs"] if r["id"] == run)["items"][0]
        self.assertEqual(generated["status"], "ready")
        self.act("replace", generated["key"])
        self.assertEqual(self.data["pending"]["quest"]["title"], "Ключ у причала")

    def test_select_model_for_this_request_and_preserve_run_metadata(self):
        self.models.return_value = [generation.MODEL, "qwen3:4b", "qwen3:8b"]
        page = self.request("/")
        boot = json.loads(page.split('id="boot">')[1].split('</script>')[0])
        self.assertEqual([m["id"] for m in boot["models"]], self.models.return_value)
        self.assertEqual(boot["defaultModel"], "qwen3:8b")
        requested = []

        def fake(body):
            requested.append(body["model"])
            return response(dict(answer(), title="Ключ у причала"))

        with patch.object(review.local, "backend", return_value=nullcontext((fake, "llama"))) as backend:
            run = self.act("generate", None, model="qwen3:4b")["run"]
            backend.assert_called_once_with("auto", "qwen3:4b")
            self.assertEqual(requested, ["qwen3:4b"])
            self.assertEqual(store.read_json(self.desk.root / run / "R001.json")["model"], "qwen3:4b")
            saved = self.request("/api/state")["runs"]
            self.assertEqual(saved[0]["items"][0]["model"], "qwen3:4b")
            self.assertEqual(saved[-1]["items"][0]["model"], generation.MODEL)
            self.act("generate", None)
            self.assertEqual(requested, ["qwen3:4b", "qwen3:8b"])

    def test_unavailable_models_cannot_launch_or_change_a_story(self):
        before = self.data
        with patch.object(review.local, "backend") as backend:
            for model in ["qwen3:8b", "remote:cloud", "../file", ["qwen3:1.7b"]]:
                self.act("generate", None, expected=409, model=model)
            self.models.return_value = []
            self.act("generate", None, expected=409)
            self.assertIn('"models":[]', self.request("/"))
            backend.assert_not_called()
        self.assertEqual(self.request("/api/state"), before)

    def test_previous_unchanged_link_error_rechecked_without_editing_original(self):
        path = self.raw / "R003.json"
        record = store.read_json(path)
        edge = next(r for r in self.initial["relations"] if store.edge_key(r) == ("iva", "arden", "trust"))
        raw = dict(answer(), title="След среди камней", entities=[], relations=[edge])
        record["attempts"][-1].update(answer=store.pack(raw),
                                      error="Связь ('iva', 'arden', 'trust') осталась без изменений.")
        path.write_text(store.pack(record), encoding="utf-8")
        original = path.read_bytes()
        source = self.raw.parent / "input.json"
        source.write_text(store.pack(dict(self.initial, title="Другой мир")), encoding="utf-8")
        self.assertEqual(self.request("/api/state")["runs"][0]["items"][2]["status"], "invalid")
        source.write_text(store.pack(self.initial), encoding="utf-8")
        item = self.request("/api/state")["runs"][0]["items"][2]
        self.assertTrue(item["attempts"][-1]["rechecked"])
        self.assertEqual(item["status"], "ready")
        self.act("accept", item["key"])
        self.act("finish", item["key"])
        self.assertEqual(self.data["runs"][0]["items"][2]["status"], "completed")
        self.assertEqual(path.read_bytes(), original)

    def test_library_discovery_lazy_open_and_isolated_actions(self):
        other = self.library.root / "Новая история + номер 2"
        other.mkdir()
        seed = other / "world.json"
        seed.write_bytes(store.STORY.read_bytes())
        self.assertIn(other.name, self.request("/", story=None))
        self.assertEqual(list(other.iterdir()), [seed])
        cards = self.request("/api/stories", story=None)["stories"]
        self.assertNotIn("completed", next(card for card in cards if card["id"] == other.name))
        data = self.request("/api/state", story=other.name)
        self.assertEqual(data["runs"], [])
        self.assertTrue((other / "results").is_dir())
        self.assertEqual(store.read_json(other / "state.json"), self.initial)
        # Two identical stories can have the same version and decision key.
        second = self.library.open(other.name)
        second.save_choice(self.initial, store.read_json(self.raw / "R001.json"))
        payload = dict(action="accept", key=self.a, version=data["version"])
        self.request("/api/action", payload, 403, story=other.name)
        self.request("/api/action", payload, story=other.name, **{"X-Quest-Token": second.token})
        self.assertEqual(self.data, self.request("/api/state"))
        reopened = review.Library(self.library.root).open(other.name)
        self.assertEqual(reopened.state()["pending"]["key"], self.a)
        self.assertEqual(seed.read_bytes(), store.STORY.read_bytes())
        self.assertEqual(list(other.rglob("*.html")), [])

    def test_invalid_folders_do_not_break_list_or_create_partial_saves(self):
        bad = self.library.root / "broken"
        bad.mkdir()
        seed = bad / "world.json"
        seed.write_text("{", encoding="utf-8")
        cards = self.request("/api/stories", story=None)["stories"]
        self.assertEqual([item["id"] for item in cards], ["beacon", "broken"])
        self.assertIn("error", cards[1])
        for name in (None, "broken", "missing", "../beacon", "..\\beacon", str(bad)):
            self.request("/api/state", expected=400, story=name)
        self.assertEqual(list(bad.iterdir()), [seed])
        seed.write_bytes(store.STORY.read_bytes())
        self.assertEqual(self.request("/api/state", story="broken")["version"], self.data["version"])
