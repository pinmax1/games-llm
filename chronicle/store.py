"""A quest is a plan. Only completing it appends events and changes the world."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager, nullcontext
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
STORY = EXAMPLES / "beacon" / "world.json"
ID = re.compile("[a-z][a-z0-9_]{0,47}")
SCHEMA = """
CREATE TABLE world(title TEXT NOT NULL);
CREATE TABLE quests(
  id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
  plan TEXT NOT NULL, origin TEXT NOT NULL
);
CREATE TABLE quest_links(
  parent TEXT REFERENCES quests, child TEXT REFERENCES quests,
  PRIMARY KEY(parent,child), CHECK(parent != child)
);
CREATE TABLE events(
  seq INTEGER PRIMARY KEY, quest_id TEXT REFERENCES quests, description TEXT NOT NULL
);
CREATE INDEX events_by_quest ON events(quest_id);
CREATE TABLE entities(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
  introduced_at INTEGER NOT NULL REFERENCES events
);
CREATE TABLE relation_log(
  seq INTEGER NOT NULL REFERENCES events, source TEXT NOT NULL REFERENCES entities,
  target TEXT NOT NULL REFERENCES entities, kind TEXT NOT NULL, description TEXT NOT NULL,
  score INTEGER CHECK(score BETWEEN -100 AND 100),
  PRIMARY KEY(source,target,kind,seq), CHECK(source != target)
);
CREATE INDEX changes_by_event ON relation_log(seq);
CREATE VIEW relations AS
  SELECT source,target,kind,description,score,seq AS updated_at FROM relation_log a
  WHERE NOT EXISTS (SELECT 1 FROM relation_log b
    WHERE b.source=a.source AND b.target=a.target AND b.kind=a.kind AND b.seq>a.seq);
CREATE VIEW relation_history AS
  SELECT e.quest_id, e.description AS reason, r.*,
         lag(r.description) OVER w AS old_description,
         lag(r.score) OVER w AS old_score, r.score-lag(r.score) OVER w AS delta
  FROM relation_log r JOIN events e ON r.seq=e.seq
  WINDOW w AS (PARTITION BY source,target,kind ORDER BY r.seq);
CREATE VIEW quest_status AS
  SELECT q.*,
    CASE WHEN EXISTS (SELECT 1 FROM events WHERE quest_id=q.id) THEN 'completed'
      WHEN EXISTS (SELECT 1 FROM quest_links l WHERE l.child=q.id
                   AND NOT EXISTS (SELECT 1 FROM events WHERE quest_id=l.parent)) THEN 'locked'
      ELSE 'available' END AS status FROM quests q;
"""


class Invalid(ValueError):
    """Invalid world transition or quest proposal."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def connect(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def transaction(db, write=True):
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def fields(obj, spec):
    require(isinstance(obj, dict) and set(obj) == set(spec.split()), f"Нужны поля {spec}.")


def text(value, label, limit=1200):
    require(isinstance(value, str) and value.strip() and len(value) <= limit,
            f"Поле {label} должно содержать от 1 до {limit} символов.")


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value), f"Недопустимый ID или тип {value!r}.")


def array(items, label, least=0):
    require(isinstance(items, list) and len(items) >= least, f"Нужен массив {label}, минимум {least}.")


def edge_key(rel):
    return rel["source"], rel["target"], rel["kind"]


def validate_events(events, entities, edges):
    """Run each step against a private copy. Edges may refer to nodes born in this step."""
    array(events, "events", 1)
    nodes, current = dict(entities), dict(edges)
    names = {node["name"].strip().casefold() for node in nodes.values()}
    for event in events:
        fields(event, "description entities relations")
        text(event["description"], "описание события")
        array(event["entities"], "entities")
        array(event["relations"], "relations")
        new_ids = set()
        for node in event["entities"]:
            fields(node, "id kind name description")
            identifier(node["id"])
            identifier(node["kind"])
            text(node["name"], "имя", 100)
            text(node["description"], "описание сущности")
            name = node["name"].strip().casefold()
            require(node["id"] not in nodes and name not in names,
                    f"Сущность {node['id']} или имя {node['name']} уже существует.")
            nodes[node["id"]] = node
            names.add(name)
            new_ids.add(node["id"])
        seen = set()
        for rel in event["relations"]:
            fields(rel, "source target kind description score")
            src, dst, kind = key = edge_key(rel)
            for part in key:
                identifier(part)
            require(src in nodes and dst in nodes, f"Неизвестная сущность в связи {key}.")
            require(src != dst and key not in seen, f"Петля или повтор связи {key} в одном событии.")
            text(rel["description"], "новое полное описание связи")
            score = rel["score"]
            if score is not None:
                require(type(score) is int and -100 <= score <= 100,
                        "Оценка связи должна быть целым числом от −100 до 100 либо null.")
                require(nodes[src]["kind"] == nodes[dst]["kind"] == "character",
                        "Численная оценка допустима только между персонажами.")
            if key in current:
                # Repeating the current state attaches the event to this relation's history.
                require(current[key]["score"] is None or score is not None,
                        f"У связи {key} уже есть численная оценка, укажи её новое значение.")
            current[key] = rel
            seen.add(key)
            new_ids.difference_update((src, dst))
        if entities:
            require(not new_ids, f"Новые сущности должны получить связь в своём событии: {sorted(new_ids)}.")
    return nodes, current


def _check_quest(q):
    fields(q, "id title description parents events")
    identifier(q["id"])
    text(q["title"], "название квеста", 150)
    text(q["description"], "задача квеста")
    array(q["parents"], "parents")
    for parent in q["parents"]:
        identifier(parent)
    require(q["id"] not in q["parents"] and len(set(q["parents"])) == len(q["parents"]),
            "Повтор родителя или ссылка на себя.")
    array(q["events"], "events", 1)


def _insert_plan(db, q, origin):
    db.execute("INSERT INTO quests VALUES (?,?,?,?,?)",
               (q["id"], q["title"], q["description"], pack(q["events"]), origin))
    db.executemany("INSERT INTO quest_links VALUES (?,?)", [(p, q["id"]) for p in q["parents"]])


def _commit_events(db, qid, events):
    for event in events:
        seq = db.execute("INSERT INTO events(quest_id,description) VALUES (?,?)",
                         (qid, event["description"])).lastrowid
        for n in event["entities"]:
            db.execute("INSERT INTO entities VALUES (?,?,?,?,?)",
                       (n["id"], n["kind"], n["name"], n["description"], seq))
        for r in event["relations"]:
            db.execute("INSERT INTO relation_log VALUES (?,?,?,?,?,?)",
                       (seq, *edge_key(r), r["description"], r["score"]))


def _world(db):
    nodes = {r["id"]: dict(r) for r in db.execute("SELECT id,kind,name,description FROM entities")}
    edges = {edge_key(r): dict(r) for r in db.execute(
        "SELECT source,target,kind,description,score FROM relations")}
    return nodes, edges


def _apply(db, qid):
    q = db.execute("SELECT * FROM quest_status WHERE id=?", (qid,)).fetchone()
    require(q, f"Нет квеста {qid}.")
    require(q["status"] != "completed", f"Квест {qid} уже пройден.")
    require(q["status"] == "available", f"Квест {qid} закрыт. Сначала пройди всех родителей.")
    events = json.loads(q["plan"])
    validate_events(events, *_world(db))
    _commit_events(db, qid, events)


def finish(db, *ids):
    with transaction(db):
        for qid in ids:
            _apply(db, qid)


def play_opening(db, story_path=None):
    """Create the starting world and apply its authored quests in one transaction."""
    initialize(db, read_json(story_path or STORY), played=True)


def save_state(db, path):
    """Keep the original world.json separate from the replaceable snapshot."""
    state = snapshot(db)
    target = path.with_name("state.json") if path.stem.casefold() == "world" else path.with_suffix(".json")
    data = json.dumps(state, indent=2, ensure_ascii=False)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        staged.write_text(data, encoding="utf-8")
        os.replace(staged, target)
    return state


def initialize(db, story, *, played=False):
    require(isinstance(story, dict), "В world.json нужен объект с полями title и initial.")
    story = {"quests": [], **story}
    play_order = story.pop("play_order", None)
    fields(story, "title initial quests")
    text(story["title"], "название мира", 150)
    array(story["quests"], "quests")
    validate_events([story["initial"]], {}, {})
    qs = {}
    for q in story["quests"]:
        _check_quest(q)
        require(q["id"] not in qs, f"Повтор ID квеста {q['id']}.")
        qs[q["id"]] = q
    for q in qs.values():
        require(set(q["parents"]) <= qs.keys(), f"У {q['id']} неизвестный родитель.")
    if play_order is not None:
        array(play_order, "play_order")
        for key in play_order:
            identifier(key)
        require(len(play_order) == len(qs) and set(play_order) == qs.keys(),
                "В play_order укажи каждый стартовый квест ровно один раз.")
    with transaction(db):
        for statement in SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        db.execute("INSERT INTO world VALUES (?)", (story["title"],))
        _commit_events(db, None, [story["initial"]])
        # Each step must work for any ordering of parallel branches. A quest may
        # only depend on objects introduced by its own ancestors.
        ancestors, writers, introduced = {}, {}, {}
        while len(ancestors) < len(qs):
            q = next((q for k, q in qs.items()
                      if k not in ancestors and set(q["parents"]) <= ancestors.keys()), None)
            require(q, "Граф квестов содержит цикл.")
            parents = set(q["parents"])
            ancestors[q["id"]] = parents.union(*(ancestors[p] for p in parents))
            _insert_plan(db, q, "story")
        # A custom play order changes the timeline, never the order of graph nodes.
        db.execute("SAVEPOINT rehearsal")
        for key in play_order or ancestors:
            prev = ancestors[key]
            _apply(db, key)
            for event in qs[key]["events"]:
                for node in event["entities"]:
                    introduced[node["id"]] = key
                for rel in event["relations"]:
                    edge = edge_key(rel)
                    for node in edge[:2]:
                        require(node not in introduced or introduced[node] in prev | {key},
                                f"{key} использует {node} без нужного родителя.")
                    require(edge not in writers or writers[edge] in prev | {key},
                            f"Независимые ветки меняют одну связь {edge}. Укажи порядок через parents.")
                    writers[edge] = key
        if not played:
            db.execute("ROLLBACK TO rehearsal")
        db.execute("RELEASE rehearsal")


def snapshot(db):
    # A decision must read and compare the current snapshot inside its write lock.
    with (nullcontext() if db.in_transaction else transaction(db, write=False)):
        title = db.execute("SELECT title FROM world").fetchone()[0]
        quests = {}
        for r in db.execute("SELECT s.* FROM quest_status s JOIN quests q ON s.id=q.id ORDER BY q.rowid"):
            q = dict(r)
            q.update(parents=[], children=[], events=json.loads(q.pop("plan")))
            quests[q["id"]] = q
        for parent, child in db.execute("SELECT parent,child FROM quest_links ORDER BY rowid"):
            quests[parent]["children"].append(child)
            quests[child]["parents"].append(parent)
        timeline = {r["seq"]: dict(r, entities=[], changes=[]) for r in db.execute(
            "SELECT * FROM events ORDER BY seq")}
        entities, relations = _world(db)
        for node, seq in db.execute("SELECT id,introduced_at FROM entities ORDER BY rowid"):
            timeline[seq]["entities"].append(entities[node])
        for r in db.execute("SELECT * FROM relation_history ORDER BY seq,source,target,kind"):
            after = {k: r[k] for k in ("source", "target", "kind", "description", "score")}
            before = (dict(after, description=r["old_description"], score=r["old_score"])
                      if r["old_description"] is not None else None)
            timeline[r["seq"]]["changes"].append(dict(before=before, after=after, delta=r["delta"]))
        return dict(title=title, entities=list(entities.values()), relations=list(relations.values()),
                    quests=list(quests.values()), timeline=list(timeline.values()))


def revision(state):
    return hashlib.sha256(pack(state).encode()).hexdigest()


def validate_next(state, quest):
    _check_quest(quest)
    known = {q["id"]: q for q in state["quests"]}
    require(quest["id"] not in known, "Такой квест уже есть.")
    require(not known or quest["parents"], "Нужно указать квест, который привёл к продолжению.")
    for p in quest["parents"]:
        require(p in known and known[p]["status"] == "completed", f"Родитель {p} ещё не пройден.")
    require(all(q["title"].strip().casefold() != quest["title"].strip().casefold()
                for q in known.values()), "Название квеста уже использовано.")
    nodes = {e["id"]: e for e in state["entities"]}
    edges = {edge_key(r): r for r in state["relations"]}
    validate_events(quest["events"], nodes, edges)
    ancestors, todo = set(), list(quest["parents"])
    while todo:
        parent = todo.pop()
        if parent not in ancestors:
            ancestors.add(parent)
            todo.extend(known[parent]["parents"])
    introduced = {n["id"]: e["quest_id"] for e in state["timeline"] for n in e["entities"]}
    written = {edge_key(c["after"]): e["quest_id"] for e in state["timeline"] for c in e["changes"]}
    # Do not let an independent pending plan reserve the same ID or overwrite
    # a new value when the two branches are finished in the reverse order.
    pending = [e for q in known.values() if q["status"] != "completed" for e in q["events"]]
    pending_ids = {n["id"] for e in pending for n in e["entities"]}
    pending_names = {n["name"].casefold().strip() for e in pending for n in e["entities"]}
    pending_edges = {edge_key(r) for e in pending for r in e["relations"]}
    for e in quest["events"]:
        for node in e["entities"]:
            require(node["id"] not in pending_ids and node["name"].casefold().strip() not in pending_names,
                    "Сущность уже запланирована в другом квесте.")
        for r in e["relations"]:
            require(edge_key(r) not in pending_edges, "У связи уже есть запланированное изменение.")
            sources = [introduced.get(r["source"]), introduced.get(r["target"]), written.get(edge_key(r))]
            for source in sources:
                require(source is None or source in ancestors,
                        f"Связь зависит от {source}. Добавь этот квест к родителям.")


def add_plan(db, state, quest, origin="manual"):
    validate_next(state, quest)
    with transaction(db):
        # A replacement can change a plan without changing either row count.
        require(snapshot(db) == state, "Мир изменился во время генерации. Повтори запрос.")
        _insert_plan(db, quest, origin)


MODEL_ORIGINS = {"llama", "llama.cpp", "ollama"}


def review_base(state):
    """Reconstruct the generation input before the last unplayed model plan."""
    quests = state["quests"]
    if not quests:
        return state, None
    last = quests[-1]
    if (last["origin"] not in MODEL_ORIGINS or last["status"] != "available"
            or last["children"]):
        return state, None
    previous = [dict(q, children=[c for c in q["children"] if c != last["id"]])
                for q in quests[:-1]]
    return dict(state, quests=previous), last


def _plan(quest):
    # Snapshot quests also carry computed status, children and origin.
    return {k: v for k, v in quest.items() if k not in ("status", "children", "origin")}


def decision_key(source_revision, quest):
    """The same proposal can occur in several batches or under different seeds."""
    return revision([source_revision, _plan(quest)])


def review_rejected(db):
    """Older worlds have no review metadata. Reading them must not migrate them."""
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rejected_plans'")
    if not exists.fetchone():
        return set()
    return {r[0] for r in db.execute("SELECT proposal FROM rejected_plans")}


def decide(db, action, expected_revision, source_revision, quest, origin="llama.cpp"):
    """Only 'finish' applies events. A snapshot check protects against stale tabs."""
    require(action in ("accept", "replace", "reject", "restore", "finish"), "Неизвестное действие.")
    require(isinstance(quest, dict), "Ожидается предложение квеста.")
    quest = _plan(quest)
    _check_quest(quest)
    key = decision_key(source_revision, quest)
    with transaction(db):
        state = snapshot(db)
        require(revision(state) == expected_revision, "Мир изменился. Обнови страницу.")
        base, pending = review_base(state)
        require(revision(base) == source_revision, "Этот вариант создан для другой версии мира.")
        is_current = pending is not None and decision_key(source_revision, pending) == key
        if action == "finish":
            require(is_current, "Пройти можно только выбранный квест.")
            _apply(db, pending["id"])
            return
        choosing = action in ("accept", "replace")
        removing = action == "replace" or (action == "reject" and is_current)
        if choosing:
            require(origin in MODEL_ORIGINS, "Выбери квест, предложенный моделью.")
            if action == "accept":
                require(pending is None, "В мире уже есть выбранный квест. Подтверди замену.")
            else:
                require(pending is not None and pending["id"] == quest["id"],
                        "Нет подходящего квеста для замены.")
                require(not is_current, "Этот вариант уже выбран.")
            require(key not in review_rejected(db), "Сначала верни вариант из отклонённых.")
            validate_next(base, quest)
        if removing:
            db.execute("DELETE FROM quest_links WHERE child=?", (pending["id"],))
            db.execute("DELETE FROM quests WHERE id=?", (pending["id"],))
        if choosing:
            _insert_plan(db, quest, origin)
        elif action == "reject":
            require(is_current or all(_plan(q) != quest for q in state["quests"]),
                    "Этот квест нельзя отклонить.")
            db.execute("CREATE TABLE IF NOT EXISTS rejected_plans(proposal TEXT PRIMARY KEY)")
            db.execute("INSERT OR IGNORE INTO rejected_plans VALUES (?)", (key,))
        else:
            require(key in review_rejected(db), "Вариант уже возвращён. Обнови страницу.")
            db.execute("DELETE FROM rejected_plans WHERE proposal=?", (key,))
