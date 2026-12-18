"""Check the public launch commands without downloading weights or changing saves."""
import csv
import sys
import tempfile
import unittest
from contextlib import closing, nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import run_qwen
from chronicle import __main__ as cli
from chronicle import generation, local, store
from tests.test_generation import answer, response


class LauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.story = self.root / "beacon" / "world.json"
        self.story.parent.mkdir()
        self.story.write_bytes(store.STORY.read_bytes())

    def launch(self, *args):
        with patch.object(sys, "argv", ["run_qwen.py", *args]), redirect_stdout(StringIO()), \
                redirect_stderr(StringIO()), patch.object(run_qwen, "STORY", self.story):
            run_qwen.main()

    def test_compare_pairs_and_budget_from_command_line(self):
        def fake(body):
            quest = answer()
            quest.update(entities=[], relations=quest["relations"][1:])
            return response(quest) if body["options"]["seed"] % 2 else response({})

        with patch.object(local, "backend", return_value=nullcontext((fake, "llama"))):
            self.launch("--backend", "llama", "--compare", "2", "--seed", "0", "--attempts", "2")
        folder, = (self.story.parent / "results").iterdir()
        self.assertFalse(self.story.with_suffix(".sqlite3").exists())
        config = store.read_json(folder / "run.json")
        self.assertEqual(config["revision"], store.revision(store.read_json(folder / "input.json")))
        self.assertEqual((config["pairs"], config["attempts"], config["seed"]), (2, 2, 0))
        with (folder / "metrics.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter=";"))
        self.assertCountEqual([(r["seed"], r["history"]) for r in rows],
                              [("0", "0"), ("0", "1"), ("2", "0"), ("2", "1")])
        self.assertTrue(all(r["calls"] == "2" and r["first_valid"] == "0" and r["valid"] == "1"
                            for r in rows))
        self.assertEqual(store.read_json(folder / "summary.json")["paired"]["n"], 2)

    def test_check_default_seed_and_budget(self):
        with patch.object(run_qwen, "check") as check:
            self.launch("--check", "--backend", "llama")
            check.assert_called_once_with("llama", self.story.parent, "qwen3:1.7b", 2026, 3)

    def test_compare_from_save_keeps_pending_plan_and_matches_review_input(self):
        path = self.root / "game.sqlite3"
        with closing(store.connect(path)) as db:
            store.play_opening(db, self.story)
            before = store.snapshot(db)
            ctx = generation.context(before, ["q4"])
            store.add_plan(db, before, generation.proposal(before, ctx, answer()), "llama")
            planned = store.snapshot(db)
        args = ["chronicle", "--db", str(path), "compare", "--runs", "1"]
        engine = nullcontext((lambda _: response(answer()), "llama"))
        with patch.object(sys, "argv", args), patch.object(cli, "backend", return_value=engine), \
                redirect_stdout(StringIO()):
            cli.main()
        folder, = (self.root / "results").iterdir()
        self.assertEqual(store.read_json(folder / "input.json"), before)
        self.assertEqual(store.read_json(folder / "summary.json")["paired"]["rates"]["valid"]["n"], 1)
        with closing(store.connect(path)) as db:
            self.assertEqual(store.snapshot(db), planned)

    def test_invalid_args_fail_before_installation(self):
        with patch.object(local, "install") as install:
            for args in (("--compare", "0"), ("--check", "--attempts", "6"), ("--seed", "1")):
                with self.subTest(args=args), self.assertRaises(SystemExit):
                    self.launch("--install", *args)
            install.assert_not_called()

    def test_no_model_download_without_explicit_install(self):
        with patch.object(run_qwen, "installed", return_value="ollama"), \
                patch.object(local, "ollama_models", return_value=set()), \
                patch.object(run_qwen.subprocess, "run") as process:
            with self.assertRaisesRegex(store.Invalid, "--install"):
                self.launch("--backend", "ollama", "--compare", "1")
            process.assert_not_called()
            with redirect_stdout(StringIO()):
                run_qwen.start_ollama(True, "qwen3:4b")
            self.assertEqual(process.call_args.args[0], ["ollama", "pull", "qwen3:4b"])

    def test_explicit_story_and_played_can_be_combined(self):
        db = self.root / "test.sqlite3"
        story = store.EXAMPLES / "tram" / "world.json"
        args = ["chronicle", "--db", str(db), "init", "--story", str(story), "--played"]
        with patch.object(sys, "argv", args), redirect_stdout(StringIO()):
            cli.main()
        state = store.read_json(db.with_suffix(".json"))
        self.assertEqual(state["title"], store.read_json(story)["title"])
        self.assertTrue(all(q["status"] == "completed" for q in state["quests"]))
