"""Read local Qwen runs. Decision state belongs to the game, never to the experiment."""
import json
import re
from pathlib import Path

from . import store
from .generation import context, proposal

RUN = re.compile(r"(compare|generate|choice|check)_(\d{8})_(\d{6})_(\d+)$")
PILOTS = {"01_example": "Пилот · с примером", "02_clue": "Пилот · без примера", "check": "Пилот · проверка"}
KINDS = {"compare": "Сравнение", "choice": "Новый вариант", "generate": "Генерация", "check": "Проверка"}
TEMPLATE = Path(__file__).with_name("index.html")
DEFAULT_PORT = 8765


def label(directory, style=None):
    match = RUN.fullmatch(directory.name)
    if not match:
        return PILOTS.get(directory.name, directory.name)
    kind, day, time, _ = match.groups()
    name = KINDS[kind]
    if kind == "compare" and isinstance(style, str):
        name = {"quest": "Квест", "clue": "Квест · прежний промпт", "example": "С примером"}.get(style, name)
    return f"{name} · {day[6:]}.{day[4:6]}.{day[:4]} в {time[:2]}:{time[2:4]}:{time[4:]}"


def directories(root):
    def order(p):
        match = RUN.fullmatch(p.name)
        return match.groups()[1:] if match else ("", "", p.name)

    if not root.is_dir():
        return []
    return sorted((p for p in root.iterdir() if (RUN.fullmatch(p.name) or p.name in PILOTS)
                   and p.is_dir() and not p.is_symlink()), key=order, reverse=True)


def _records(directory):
    if (directory / "generation.json").is_file():
        return [directory / "generation.json"]
    folder = directory / "raw" if (directory / "raw").is_dir() else directory
    return sorted(f for f in folder.glob("R*.json") if re.fullmatch(r"R\d+\.json", f.name))


def _plan(q):
    return {k: q[k] for k in ("id", "title", "description", "parents", "events")}


def _recheck(record, directory):
    """Revalidate old failed replies against their own inputs without rewriting experiment files."""
    attempts = record["attempts"]
    if record["quest"] is not None or not attempts:
        return
    last = attempts[-1]
    if last.get("stop") == "length" or not str(last.get("error")).endswith("осталась без изменений."):
        return
    try:
        original = store.read_json(directory / "input.json")
        if store.revision(original) != record["revision"]:
            return
        record["quest"] = proposal(original, record["context"], json.loads(last["answer"]))
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return
    last["error"] = None
    last["rechecked"] = True


def _item(record, number, current, rejected, completed, pending_key):
    quest = record["quest"]
    source = record["revision"]
    ctx = record["context"]
    # Display the recorded messages. Current instructions and world state can both differ.
    attempts = []
    for i, a in enumerate(record["attempts"]):
        attempt = {k: a.get(k) for k in ("answer", "seconds", "error", "rechecked", "correction")}
        attempt["format"] = a.get("format") or (record.get("schema") if i == 0 else None)
        attempts.append(attempt)
    if quest is None:
        key, status = None, "invalid"
    else:
        key = store.decision_key(source, quest)
        if key == pending_key:
            status = "planned"
        elif completed.get(quest["id"]) == quest:
            status = "completed"
        elif source != current:
            status = "stale"
        elif key in rejected:
            status = "rejected"
        else:
            status = "ready"
    return dict(id=number, key=key, status=status, quest=quest, source=source,
                origin=record.get("backend", "llama"), model=record.get("model"),
                system=record.get("system"), request=record.get("request"),
                seed=record.get("seed"), history=record.get("history"), attempts=attempts,
                names={n["id"]: n["name"] for n in ctx["сущности"]},
                before=ctx["связи"], parents=ctx["продолжить"])


def catalog(state, folders, rejected=()):
    base, pending = store.review_base(state)
    current = store.revision(base)
    pending_key = store.decision_key(current, pending) if pending else None
    completed = {q["id"]: _plan(q) for q in state["quests"] if q["status"] == "completed"}
    runs, warnings = [], []
    selected = None
    for directory in folders:
        items = []
        for f in _records(directory):
            try:
                record = store.read_json(f)
                _recheck(record, directory)
                item = _item(record, f.stem if f.stem != "generation" else "R001",
                             current, rejected, completed, pending_key)
            except (OSError, KeyError, TypeError, ValueError, AttributeError):
                warnings.append(f"Не удалось прочитать {directory.name}/{f.name}")
                continue
            if not items:
                run_label = label(directory, record.get("style"))
            if item["status"] == "planned" and selected is None:
                selected = item
            items.append(item)
        if items:
            runs.append(dict(id=directory.name, label=run_label, items=items))
    # The current plan remains accessible if its original results were moved.
    if pending and not selected:
        record = dict(quest=_plan(pending), revision=current, backend=pending["origin"],
                      context=context(base, pending["parents"]), attempts=[])
        selected = _item(record, pending["id"], current, rejected, completed, pending_key)
        selected["fallback"] = True
    return dict(title=state["title"], revision=store.revision(state), pending=selected,
                version=store.revision([state, sorted(rejected)]), runs=runs, warnings=warnings)


def render(**boot):
    """The picker, graphs and quest review share one HTML document."""
    page = TEMPLATE.read_text(encoding="utf-8")
    assets = ["review.css", "review.js"]
    if "snapshot" in boot:
        assets.extend(["viewer.css", "viewer.js"])
    for filename in assets:
        page = page.replace(f"/*{filename}*/", TEMPLATE.with_name(filename).read_text(encoding="utf-8"))
    payload = json.dumps(boot, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return page.replace("__BOOT__", payload.replace("<", r"\u003c"))
