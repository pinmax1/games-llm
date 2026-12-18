"""Model selection uses installed, verified files and explicit local Ollama tags."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chronicle import local, store


class LocalModelsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        exe = root / "llama-server.exe"
        exe.touch()
        paths = patch.multiple(local, HOME=root, EXE=exe, EXE_HASH=hashlib.sha256(b"").hexdigest())
        paths.start()
        self.addCleanup(paths.stop)

    def test_server_binary_checked_before_device_probe(self):
        spec = local.Model("Qwen3 4B", 4, hashlib.sha256(b"gguf").hexdigest())
        spec.path.write_bytes(b"gguf")
        local.EXE.write_bytes(b"unexpected")
        with patch.dict(local.MODELS, {"qwen3:4b": spec}), patch.object(local, "choose_device") as probe:
            with self.assertRaisesRegex(store.Invalid, "llama-server.exe"):
                with local.backend("llama", "qwen3:4b"):
                    self.fail("unexpected server binary was started")
            probe.assert_not_called()

    def test_partial_download_not_selectable_and_same_length_corruption_rejected(self):
        spec = local.Model("Qwen3 4B", 4, hashlib.sha256(b"gguf").hexdigest())
        with patch.dict(local.MODELS, {"qwen3:4b": spec}):
            spec.path.with_suffix(".gguf.partial").write_bytes(b"gguf")
            spec.path.write_bytes(b"g")
            self.assertEqual(local.available_models("llama"), [])
            spec.path.write_bytes(b"oops")
            with self.assertRaisesRegex(store.Invalid, "контрольная сумма"):
                with local.backend("llama", "qwen3:4b"):
                    self.fail("corrupted weights reached the model")
            spec.path.write_bytes(b"gguf")
            with patch.object(local, "ollama_models") as tags:
                self.assertEqual(local.available_models("auto"), ["qwen3:4b"])
                tags.assert_not_called()

    def test_ollama_picker_excludes_unknown_and_remote_tags(self):
        tags = {"qwen3:8b", "qwen3:4b", "qwen3:cloud", "other:latest"}
        with patch.object(local, "ollama_models", return_value=tags):
            for engine in ("auto", "ollama"):
                self.assertEqual(local.available_models(engine), ["qwen3:4b", "qwen3:8b"])
            self.assertEqual(local.available_models("llama"), [])
        with patch.object(local, "ollama_models", return_value=None):
            self.assertEqual(local.available_models("auto"), [])

    def test_model_file_names_follow_the_registry(self):
        for key, tag in [("qwen3:1.7b", "1.7B"), ("qwen3:4b", "4B"), ("qwen3:8b", "8B")]:
            spec = local.MODELS[key]
            self.assertEqual(spec.path.name, f"Qwen3-{tag}-Q4_K_M.gguf")
            self.assertRegex(spec.digest, r"^[0-9a-f]{64}$")

    def test_thinking_checkpoint_has_an_extra_budget_before_json(self):
        opts = dict(num_predict=900, temperature=0.75, top_p=0.9, seed=7)
        for key, budget in [("qwen3:1.7b", 0), ("qwen3:4b", 384), ("qwen3:8b", 0)]:
            request = local._translate(dict(model=key, messages=[], format={}, options=opts))
            self.assertEqual(request["model"], key)
            self.assertEqual(request["max_tokens"], 900 + budget)
            self.assertEqual(request["chat_template_kwargs"]["enable_thinking"], bool(budget))
