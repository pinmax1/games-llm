"""Run one local Qwen model at a time, via verified GGUF files or Ollama."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import generation
from .store import Invalid, require

HOME = Path(__file__).resolve().parents[1] / ".local"
EXE = HOME / "llama" / "llama-server.exe"
ARCHIVE = HOME / "vulkan.zip"
BUILD = "b13435"
ZIP_URL = (f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/"
           f"llama-{BUILD}-bin-win-vulkan-x64.zip")
ZIP_HASH = "3944d9c22ea564b768eff65086dd701686912b9d4c4f88306dff6fe9c35fffc4"
EXE_HASH = "5112dd775d8689f0fb4383c5353db9ac1e652ef98639b82b508fc306df721c4e"
LICENSE_HASH = "d18a5cc71b84bc4af394a31116bd3932b42241de70c77d2b76d69a314ec8aa12"
REGISTRY = "https://registry.ollama.ai/v2/library/qwen3/blobs/sha256:"


@dataclass(frozen=True)
class Model:
    label: str
    size: int
    digest: str
    reasoning_budget: int = 0

    @property
    def path(self):
        return HOME / (self.label.replace(" ", "-") + "-Q4_K_M.gguf")

    def installed(self):
        # Keep the picker fast. Verify the entire file before starting inference.
        return EXE.is_file() and self.path.is_file() and self.path.stat().st_size == self.size


# Small to large. The browser can only request a known model ID, never a path or URL.
MODELS = {
    "qwen3:1.7b": Model("Qwen3 1.7B", 1359279776,
                        "3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6"),
    # This registry tag contains Qwen3 4B Thinking 2507. Its template always opens
    # a reasoning block, even with enable_thinking=false. Reserve space for JSON.
    "qwen3:4b": Model("Qwen3 4B", 2497280480,
                      "3e4cb14174460404e7a233e531675303b2fbf7749c02f91864fe311ab6344e4f", 384),
    "qwen3:8b": Model("Qwen3 8B", 5225374496,
                      "a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f"),
}


def ollama_models():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:11434/api/tags", timeout=2) as reply:
            return {m["name"] for m in json.load(reply)["models"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def available_models(engine):
    if engine != "ollama":
        portable = [key for key, spec in MODELS.items() if spec.installed()]
        if portable or engine == "llama":
            return portable
    tags = ollama_models() or set()
    return [key for key in MODELS if key in tags]


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(path, url, expected):
    if path.exists():
        require(sha(path) == expected, f"Неверная контрольная сумма {path}. Проверь файл.")
        return
    temp = path.with_suffix(path.suffix + ".partial")
    offset = temp.stat().st_size if temp.exists() else 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
    print(f"Загружаю {path.name}", flush=True)
    with urllib.request.urlopen(request, timeout=180) as reply:
        mode = "ab" if offset and reply.status == 206 else "wb"
        if mode == "ab":
            require(reply.headers.get("Content-Range", "").startswith(f"bytes {offset}-"),
                    "Сервер вернул другую часть файла.")
        with temp.open(mode) as f:
            while chunk := reply.read(1024**2):
                f.write(chunk)
    require(sha(temp) == expected, f"Не совпала контрольная сумма {temp}. Установка прервана.")
    temp.replace(path)


def install(model=generation.MODEL):
    require(os.name == "nt", "Портативная сборка предназначена для Windows x64.")
    spec = MODELS[model]
    HOME.mkdir(exist_ok=True)
    _download(HOME / "Qwen-LICENSE.txt", REGISTRY + LICENSE_HASH, LICENSE_HASH)
    _download(spec.path, REGISTRY + spec.digest, spec.digest)
    if (EXE.exists() and sha(EXE) == EXE_HASH
            and all((EXE.parent / name).is_file()
                    for name in ("llama.dll", "llama-server-impl.dll", "ggml.dll", "ggml-vulkan.dll"))):
        return
    _download(ARCHIVE, ZIP_URL, ZIP_HASH)
    with zipfile.ZipFile(ARCHIVE) as z:
        z.extractall(EXE.parent)
    require(EXE.is_file() and sha(EXE) == EXE_HASH, "Не удалось проверить распакованный llama-server.exe.")


def choose_device():
    output = subprocess.run([str(EXE), "--list-devices"], capture_output=True, timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    devices = (output.stdout + output.stderr).decode(errors="replace")
    matches = re.findall(r"(Vulkan\d+): ([^\r\n]+)", devices)
    requested = os.environ.get("CHRONICLE_DEVICE")
    if requested == "none" or (not requested and not matches):
        return "none", "CPU"
    if requested:
        require(requested in dict(matches), f"Нет устройства {requested}. Доступны {matches}.")
        return requested, dict(matches)[requested]
    return next((d for d in matches if "NVIDIA" in d[1]), matches[0])


def _translate(body):
    opts = body["options"]
    budget = MODELS[body["model"]].reasoning_budget
    return {
        "model": body["model"], "messages": body["messages"], "stream": False,
        "max_tokens": opts["num_predict"] + budget, "temperature": opts["temperature"],
        "top_p": opts["top_p"], "seed": opts["seed"], "cache_prompt": False,
        "chat_template_kwargs": {"enable_thinking": bool(budget)},
        "response_format": {"type": "json_object", "schema": body["format"]},
    }


class Client:
    def __init__(self, base, key):
        self.base = base
        self.key = key
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(self, route, body=None, timeout=300):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        req = urllib.request.Request(self.base + route, data=data, headers=headers)
        with self.opener.open(req, timeout=timeout) as response:
            return json.load(response)

    def __call__(self, body):
        try:
            reply = self.api("/v1/chat/completions", _translate(body))
        except urllib.error.HTTPError as ex:
            raise Invalid(f"llama.cpp HTTP {ex.code}. {ex.read(500).decode(errors='replace')}") from ex
        choice = reply["choices"][0]
        usage = reply.get("usage", {})
        return {"message": {"content": choice["message"].get("content") or ""},
                "done_reason": choice["finish_reason"], "timings": reply.get("timings", {}),
                "prompt_eval_count": usage.get("prompt_tokens"), "eval_count": usage.get("completion_tokens")}


@contextmanager
def backend(name="auto", model=generation.MODEL):
    spec = MODELS.get(model)
    if name == "auto":
        name = "llama" if spec and spec.installed() else "ollama"
    if name == "ollama":
        yield generation.chat, "ollama"
        return
    require(spec, f"Нет портативной сборки {model}.")
    require(spec.installed(), f"Выполни python run_qwen.py --install --model {model} --check")
    require(sha(EXE) == EXE_HASH, "Не совпала контрольная сумма llama-server.exe. Повтори --install.")
    require(sha(spec.path) == spec.digest, f"Не совпала контрольная сумма {spec.path.name}.")
    device, description = choose_device()
    print(f"llama.cpp {BUILD} · {description} · {spec.path.name}", flush=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = Client(f"http://127.0.0.1:{port}", secrets.token_urlsafe(32))
    args = [str(EXE), "--offline", "-m", str(spec.path), "-a", model, "--host", "127.0.0.1",
            "--port", str(port), "-dev", device, "-ngl", "0" if device == "none" else "99",
            "-c", "8192", "-np", "1", "--no-webui", "--no-slots", "--no-cache-prompt"]
    if spec.reasoning_budget:
        args += ["--reasoning", "on", "--reasoning-budget", str(spec.reasoning_budget)]
    else:
        args += ["--reasoning", "off"]
    log = HOME / "server.log"
    started = time.monotonic()
    with log.open("wb") as stream:
        process = subprocess.Popen(args, env=dict(os.environ, LLAMA_API_KEY=client.key),
                                   stdout=stream, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            while time.monotonic() - started < 150:
                if process.poll() is not None:
                    raise Invalid(f"llama.cpp остановился. См. {log}. Попробуй CHRONICLE_DEVICE=none.")
                try:
                    if client.api("/health", timeout=2).get("status") == "ok":
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(.35)
            else:
                raise Invalid(f"Сервер не запустился за 150 с. См. {log}.")
            client.info = dict(build=BUILD, device=device, gpu=description, sha256=spec.digest,
                               context=8192, thinking=bool(spec.reasoning_budget),
                               reasoning_budget=spec.reasoning_budget,
                               startup_s=round(time.monotonic() - started, 3))
            yield client, "llama"
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
