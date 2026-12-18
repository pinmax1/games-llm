"""Run from the games-llm directory with python -m chronicle --help."""
import argparse
import csv
import json
import random
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import generation as llm
from . import evaluation
from .local import backend
from .store import (EXAMPLES, STORY, Invalid, add_plan, connect, finish, initialize,
                    pack, play_opening, read_json, require, review_base, revision, save_state, snapshot)
from .viewer import render

DEFAULT_DB = STORY.with_suffix(".sqlite3")


def export(db, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    state = save_state(db, dest)
    if dest.suffix.lower() == ".html" or not dest.resolve().is_relative_to(EXAMPLES):
        dest.with_suffix(".html").write_text(render(state), encoding="utf-8")
        print(f"Снимок мира  {dest.with_suffix('.html').resolve()}")
    print(f"\n{state['title']}  |  {len(state['entities'])} сущностей, {len(state['relations'])} связей, "
          f"{len(state['timeline'])} записей в журнале")
    for q in state["quests"]:
        status = {"locked": "закрыт", "completed": "пройден", "available": "доступен"}[q["status"]]
        print(f"  {q['id']}  {status:9}  {q['title']}")


def results_dir(command, root):
    dest = root / datetime.now().strftime(command + "_%Y%m%d_%H%M%S_%f")
    dest.mkdir(parents=True, exist_ok=False)
    print(f"Результаты  {dest.resolve()}", flush=True)
    return dest


def safe_cell(value):
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def table(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        csvout = csv.DictWriter(file, fieldnames=list(rows[0]), delimiter=";")
        csvout.writeheader()
        csvout.writerows(rows)


def run_model(db, args, call, engine):
    state = snapshot(db)
    compare = args.command == "compare"
    runs = args.runs if compare else 1
    require(runs > 0, "Нужен хотя бы один повтор.")
    if compare:
        # Match the input used for alternatives in the proposal viewer.
        state, _ = review_base(state)
    parents = llm.select_parents(state, args.parents)
    dest = results_dir(args.command, args.db.parent / "results")
    raw = dest / "raw" if compare else dest
    raw.mkdir(exist_ok=True)
    (dest / "input.json").write_text(pack(state), encoding="utf-8")
    if compare:
        config = dict(model=args.model, backend=engine, revision=revision(state), parents=parents,
                      style="quest" if args.style == "clue" else args.style,
                      pairs=runs, seed=args.seed, attempts=args.attempts)
        (dest / "run.json").write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    trials = [(args.seed + i * args.attempts, h) for i in range(runs)
              for h in ([False, True] if compare else [not args.no_history])]
    rng = random.Random(args.seed)
    rng.shuffle(trials)
    metrics, blind = [], []
    for i, (seed, history) in enumerate(trials, 1):
        token = f"R{i:03d}"
        print(f"{i}/{len(trials)}  {args.model}  seed={seed}  история={history}", flush=True)
        record = llm.generate(state, parents=parents, history=history, model=args.model,
                              seed=seed, attempts=args.attempts, call=call, style=args.style)
        record["backend"] = engine
        (raw / f"{token}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        q = record["quest"]
        attempts = record["attempts"]
        if not compare:
            require(q, f"Квест не прошёл проверку. {attempts[-1]['error']}")
            add_plan(db, state, q, engine)
            print(f"\n{q['id']} · {q['title']}\n{q['description']}")
            print(f"Это план. Чтобы применить события, выполни python -m chronicle "
                  f'--db "{args.db}" finish {q["id"]}')
            return
        metrics.append(dict(id=token, seed=seed, history=int(history), valid=int(bool(q)),
                            first_valid=int(not attempts[0]["error"]), calls=len(attempts),
                            seconds=round(sum(a["seconds"] for a in attempts), 3),
                            input_tokens=total(attempts, "input_tokens"),
                            output_tokens=total(attempts, "output_tokens"),
                            error=safe_cell(attempts[-1]["error"] or "")))
        if q:
            e = q["events"][0]
            blind.append(dict(id=token, title=safe_cell(q["title"]), goal=safe_cell(q["description"]),
                              outcome=safe_cell(e["description"]), effects=pack(e["relations"]),
                              new_entities=pack(e["entities"]), **dict.fromkeys(evaluation.REVIEW_FIELDS, "")))
        table(dest / "metrics.csv", metrics)
        if blind:
            table(dest / "blind.csv", blind)
    evaluation.summarize(dest)
    for history in (0, 1):
        rows = [r for r in metrics if r["history"] == history]
        print(f"История={history}  прошло формальную проверку {sum(r['valid'] for r in rows)}/{runs}")
    print("Сюжетную связь оценивает читатель. В граф ничего не добавлено.")


def total(attempts, key):
    return sum(a[key] for a in attempts) if all(a[key] is not None for a in attempts) else ""


def parser():
    top = argparse.ArgumentParser(description="Два графа и история событий RPG.")
    top.add_argument("--db", type=Path, default=DEFAULT_DB, help="По умолчанию examples/beacon/world.sqlite3.")
    sub = top.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo", help="Демо без модели и без изменения базы.")
    demo.add_argument("--out", type=Path, default=DEFAULT_DB.parent / "results/demo/demo.html")
    init = sub.add_parser("init", help="Создать новый мир.")
    init.add_argument("--story", type=Path, help="Свой JSON-сценарий.")
    init.add_argument("--played", action="store_true", help="Сразу пройти стартовые квесты.")
    sub.add_parser("view", help="Обновить снимок рядом с базой.")
    sub.add_parser("score", help="Пересчитать оценки из metrics.csv и blind.csv.").add_argument(
        "directory", type=Path)
    sub.add_parser("finish", help="Пройти квесты в указанном порядке.").add_argument("ids", nargs="+")
    sub.add_parser("add", help="Добавить план из JSON или прошедшую проверку генерацию.").add_argument(
        "file", type=Path)
    for command, desc in (("generate", "Создать продолжение на локальной модели и добавить как план."),
                          ("compare", "Парные генерации с историей и без неё, без изменения мира."),
                          ("context", "Посмотреть факты, которые получит модель, без генерации.")):
        p = sub.add_parser(command, help=desc)
        p.add_argument("--parents", nargs="+", help="По умолчанию все последние пройденные ветки.")
        if command != "compare":
            p.add_argument("--no-history", action="store_true", help="Не подавать историю изменений.")
        if command == "context":
            continue
        p.add_argument("--model", default=llm.MODEL)
        p.add_argument("--style", choices=["quest", "example", "clue"], default="quest",
                       help="quest — новый квест, example — квест с образцом. Старое имя clue означает quest.")
        p.add_argument("--backend", choices=["auto", "llama", "ollama"], default="auto")
        p.add_argument("--seed", type=int, default=2026)
        p.add_argument("--attempts", type=int, default=3, choices=range(1, 6))
        if command == "compare":
            p.add_argument("--runs", type=int, default=3, help="Количество пар генераций.")
    return top


def main():
    args = parser().parse_args()
    cmd = args.command
    if cmd == "score":
        print(evaluation.summarize(args.directory))
        return
    if cmd == "demo":
        require(args.out.suffix.lower() == ".html", "Укажи .html для --out.")
        with closing(connect(":memory:")) as db:
            play_opening(db)
            print("Авторский пример. Модель не запускалась.")
            export(db, args.out)
        return
    path = args.db
    require(path.suffix.lower() in (".sqlite", ".sqlite3", ".db"), "Расширение базы .sqlite3, .sqlite или .db.")
    if cmd == "init":
        source = path.with_name("world.json")
        if path.resolve().is_relative_to(EXAMPLES):
            require(source.is_file(), f"Нет исходного мира {source}.")
        data = read_json(args.story or (source if source.is_file() else STORY))
        path.parent.mkdir(parents=True, exist_ok=True)
        require(not path.exists(), "База уже существует. Открой её через view или укажи новый --db.")
        with closing(connect(":memory:")) as temp:
            initialize(temp, data, played=args.played)
            path.touch(exist_ok=False)
            with closing(connect(path)) as db:
                temp.backup(db)
                export(db, path)
        return
    require(path.is_file(), f"База {path} не найдена. Начни с python -m chronicle init или python run_qwen.py.")
    with closing(connect(path)) as db:
        if cmd == "finish":
            finish(db, *args.ids)
        elif cmd == "add":
            item = read_json(args.file)
            state = snapshot(db)
            require(isinstance(item, dict), "Нужен JSON-объект квеста.")
            if "revision" in item:
                require(item["revision"] == revision(state), "Мир изменился после генерации.")
                require(item.get("quest"), "Нет проверенного квеста в этом файле.")
                add_plan(db, state, item["quest"], item.get("backend", "ollama"))
            else:
                add_plan(db, state, item)
        elif cmd == "context":
            state = snapshot(db)
            parents = llm.select_parents(state, args.parents)
            print(json.dumps(llm.context(state, parents, not args.no_history), ensure_ascii=False, indent=2))
            return
        elif cmd in ("generate", "compare"):
            with backend(args.backend, args.model) as (call, engine):
                run_model(db, args, call, engine)
            if cmd == "compare":
                return
        export(db, path)


if __name__ == "__main__":
    try:
        main()
    except (Invalid, OSError, sqlite3.Error, json.JSONDecodeError) as error:
        sys.exit(f"Ошибка. {error}")
