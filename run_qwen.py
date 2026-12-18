"""Start the local story library or run a Qwen experiment for one story."""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from chronicle import local, proposals, review
from chronicle.__main__ import run_model
from chronicle.generation import MODEL, generate
from chronicle.store import (EXAMPLES, STORY, add_plan, connect, finish, play_opening,
                             require, save_state, snapshot)

HOST = "127.0.0.1:11434"


def installed():
    executable = shutil.which("ollama")
    if not executable and os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        candidate = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ollama" / "ollama.exe"
        if candidate.is_file():
            executable = str(candidate)
    return executable


def start_ollama(install, model):
    exe = installed()
    tags = local.ollama_models()
    if tags is not None and model in tags:
        return
    if not exe and install and os.name == "nt" and shutil.which("winget"):
        print("Устанавливаю Ollama через WinGet.", flush=True)
        subprocess.run(["winget", "install", "--id", "Ollama.Ollama", "--exact", "--source", "winget"],
                       check=True)
        exe = installed()
        tags = local.ollama_models()
    if not exe:
        sys.exit(f"Локальная модель {model} недоступна. На Windows x64 выполни "
                 f"python run_qwen.py --install --model {model} или установи Ollama с https://ollama.com/download")
    env = dict(os.environ, OLLAMA_HOST=HOST)
    if tags is None:
        print("Запускаю локальный сервер Ollama.", flush=True)
        subprocess.Popen([exe, "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for _ in range(30):
            time.sleep(1)
            tags = local.ollama_models()
            if tags is not None:
                break
    if tags is None:
        sys.exit("Локальная Ollama не отвечает. Проверь запуск ollama serve.")
    if model not in tags:
        require(install, f"В Ollama нет {model}. Для загрузки выполни "
                f"python run_qwen.py --backend ollama --install --model {model}.")
        print(f"Загружаю {model} для локального запуска.", flush=True)
        subprocess.run([exe, "pull", model], env=env, check=True)


def check(engine, folder, model, seed, attempts):
    dest = folder / "results" / datetime.now().strftime("check_%Y%m%d_%H%M%S_%f")
    dest.mkdir(parents=True)
    print(f"Проверка в отдельной базе. Результаты  {dest}", flush=True)
    with closing(connect(dest / "check.sqlite3")) as db:
        play_opening(db, folder / "world.json")
        before = snapshot(db)
        with local.backend(engine, model) as (call, name):
            record = generate(before, model=model, call=call, seed=seed, attempts=attempts)
            record["backend"] = name
        (dest / "generation.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        for i, a in enumerate(record["attempts"], 1):
            print(f"Попытка {i} · {a['seconds']} с · {a['output_tokens']} выходных токенов · "
                  f"{a['error'] or 'проверка структуры пройдена'}")
        quest = record["quest"]
        require(quest, "Ответы получены, но ни один не прошёл формальную проверку.")
        add_plan(db, before, quest, name)
        require(snapshot(db)["timeline"] == before["timeline"], "План преждевременно изменил мир.")
        finish(db, quest["id"])
        after = snapshot(db)
        require(after["timeline"][-1]["quest_id"] == quest["id"] and
                db.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and
                not db.execute("PRAGMA foreign_key_check").fetchall(), "Ошибка применения квеста.")
        print(f"Новый квест · {quest['title']}\n{quest['description']}\n{quest['events'][0]['description']}")
        save_state(db, dest / "check.sqlite3")


def main():
    parser = argparse.ArgumentParser(description="Летопись · локальный сайт с историями из examples.")
    parser.add_argument("--backend", choices=["auto", "llama", "ollama"], default="auto")
    parser.add_argument("--model", choices=local.MODELS, help="Модель для установки, проверки, сравнения "
                        "или начального выбора на сайте.")
    parser.add_argument("--install", action="store_true", help="Скачать проверенные файлы Qwen и llama.cpp в .local. "
                        "С --backend ollama установить Ollama через WinGet при необходимости.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Проверить реальную модель на отдельном мире.")
    action.add_argument("--review", action="store_true", help="Открыть локальный сайт (по умолчанию).")
    parser.add_argument("--no-browser", action="store_true", help="Запустить сайт без открытия вкладки.")
    parser.add_argument("--port", type=int, default=proposals.DEFAULT_PORT,
                        help="Порт локального сайта.")
    action.add_argument("--compare", type=int, metavar="N", help="Провести N парных сравнений после стартовых квестов.")
    parser.add_argument("--seed", type=int, help="Начальное зерно для --compare (420) или --check (2026).")
    parser.add_argument("--attempts", type=int, choices=range(1, 6),
                        help="Лимит вызовов на вариант в --compare и --check, по умолчанию 3.")
    parser.add_argument("--scenario", type=Path, metavar="DIR",
                        help="Папка истории в examples, например examples/tram.")
    parser.add_argument("--style", choices=["quest", "example", "clue"], default="quest",
                        help="quest — новый квест, example — квест с образцом. Проверка всегда использует quest.")
    args = parser.parse_args()
    experiment = args.check or args.compare is not None
    if args.compare is not None and args.compare <= 0:
        parser.error("Число пар должно быть положительным.")
    if not experiment and (args.seed is not None or args.attempts is not None):
        parser.error("--seed и --attempts применимы только к --compare и --check.")
    if not 1 <= args.port <= 65535:
        parser.error("Порт должен быть от 1 до 65535.")
    seed = args.seed if args.seed is not None else (2026 if args.check else 420)
    attempts = args.attempts or 3
    folder = STORY.parent
    if args.scenario:
        folder = args.scenario.resolve()
        if folder.parent != EXAMPLES or not (folder / "world.json").is_file():
            parser.error("Укажи папку с world.json в examples, например --scenario examples/tram.")
    model = args.model or MODEL
    if args.backend != "ollama" and args.install:
        local.install(model)
    engine = args.backend
    if engine == "auto" and experiment:
        engine = "llama" if local.MODELS[model].installed() else "ollama"
    if engine == "ollama" and (args.install or experiment):
        start_ollama(args.install, model)
    if args.check:
        check(engine, folder, model, seed, attempts)
        return
    if args.compare is not None:
        with closing(connect(":memory:")) as db:
            play_opening(db, folder / "world.json")
            settings = argparse.Namespace(
                command="compare", model=model, parents=None, seed=seed, runs=args.compare,
                attempts=attempts, style=args.style, db=folder / "world.sqlite3")
            with local.backend(engine, model) as (call, name):
                run_model(db, settings, call, name)
        return
    review.serve(engine, args.style, args.port, not args.no_browser,
                 story=folder.name if args.scenario else None, model=args.model)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except (OSError, sqlite3.Error, KeyError, ValueError) as error:
        sys.exit(str(error))
