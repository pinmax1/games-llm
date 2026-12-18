"""One local site with independently saved stories from examples/*/world.json."""
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import webbrowser
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from . import generation, local, proposals, store
from .store import Invalid, require


class Library:
    def __init__(self, root=store.EXAMPLES, engine="auto", style="quest", model=None):
        self.root = Path(root).resolve()
        # Distinguish copies of the project without sending local paths to the browser.
        self.library_id = store.revision(os.path.normcase(self.root))
        self.engine, self.style = engine, style
        self.model = model
        self.desks = {}
        self.lock = threading.Lock()
        self.generating = threading.Lock()

    def folders(self):
        if not self.root.is_dir():
            return {}
        found = {}
        for folder in sorted(self.root.iterdir(), key=lambda p: p.name.casefold()):
            try:
                if folder.is_dir() and folder.resolve() == folder and (folder / "world.json").is_file():
                    found[folder.name] = folder
            except (OSError, RuntimeError):
                continue
        return found

    @staticmethod
    def check_paths(folder):
        for filename in ("world.json", "world.sqlite3", "state.json", "results"):
            path = folder / filename
            require(not path.is_symlink() and path.resolve() == path,
                    f"В папке истории есть ссылка на другой путь ({filename}).")

    def stories(self):
        """Read metadata without creating saves or model output for unopened stories."""
        cards = []
        for name, folder in self.folders().items():
            card = dict(id=name, title=name)
            try:
                self.check_paths(folder)
                path = folder / "world.sqlite3"
                if path.is_file():
                    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                        card["title"] = db.execute("SELECT title FROM world").fetchone()[0]
                        card["description"] = db.execute("SELECT description FROM events ORDER BY seq LIMIT 1").fetchone()[0]
                        card["completed"] = db.execute("SELECT count(*) FROM quest_status WHERE status='completed'").fetchone()[0]
                else:
                    story = store.read_json(folder / "world.json")
                    store.text(story["title"], "название мира", 150)
                    store.text(story["initial"]["description"], "описание мира")
                    card.update(title=story["title"], description=story["initial"]["description"])
            except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
                card["error"] = f"Ошибка чтения истории. {exc}"
            cards.append(card)
        return cards

    def open(self, name):
        # Match only an exact directory name. A browser value is never used as a path.
        folder = self.folders().get(name)
        require(folder, "История не найдена. Проверь папку и файл world.json.")
        self.check_paths(folder)
        with self.lock:
            if name not in self.desks or not self.desks[name].path.is_file():
                desk = Desk(folder, self.engine, self.style, self.generating, self.model)
                desk.prepare()
                self.desks[name] = desk
            return self.desks[name]


class Desk:
    def __init__(self, folder, engine, style, generating, model=None):
        self.path, self.root = folder / "world.sqlite3", folder / "results"
        self.engine, self.style = engine, style
        self.preferred_model = model
        self.lock = threading.Lock()
        self.generating = generating
        self.token = secrets.token_hex(24)

    def prepare(self):
        if not self.path.exists():
            # Publish only a fully initialized database. Concurrent launches cannot replace a save.
            with tempfile.TemporaryDirectory(dir=self.path.parent) as tmp:
                staged = Path(tmp) / self.path.name
                with closing(store.connect(staged)) as db:
                    store.play_opening(db, self.path.with_name("world.json"))
                try:
                    if os.name == "nt":
                        staged.rename(self.path)  # Windows refuses to overwrite an existing target.
                    else:
                        os.link(staged, self.path)
                except FileExistsError:
                    pass
        self.root.mkdir(exist_ok=True)
        with closing(store.connect(self.path)) as db:
            store.save_state(db, self.path)

    def state(self):
        with closing(store.connect(self.path)) as db:
            return proposals.catalog(store.snapshot(db), proposals.directories(self.root),
                                     store.review_rejected(db))

    def save_choice(self, base, record):
        directory = self.root / datetime.now().strftime("choice_%Y%m%d_%H%M%S_%f")
        directory.mkdir(parents=True)
        (directory / "input.json").write_text(store.pack(base), encoding="utf-8")
        (directory / "R001.json").write_text(store.pack(record), encoding="utf-8")
        return directory.name

    def model_choices(self):
        ids = local.available_models(self.engine)
        default = self.preferred_model if self.preferred_model in ids else (ids[-1] if ids else None)
        return ids, default

    def _generate(self, base, model):
        require(self.generating.acquire(blocking=False), "Qwen уже готовит другой вариант.")
        try:
            choices, default = self.model_choices()
            if model is None:
                model = default
            require(model in choices, "Модель недоступна. Обнови страницу и выбери установленную Qwen.")
            with local.backend(self.engine, model) as (call, name):
                record = generation.generate(base, model=model, call=call, seed=secrets.randbelow(2**30),
                                             attempts=3, style=self.style)
                record["backend"] = name
            with self.lock:
                run = self.save_choice(base, record)
                return dict(data=self.state(), run=run)
        finally:
            self.generating.release()

    def action(self, payload):
        require(isinstance(payload, dict), "Ожидается объект с действием.")
        action = payload.get("action")
        require(action in ("accept", "reject", "restore", "finish", "replace", "generate"),
                "Неизвестное действие.")
        with self.lock, closing(store.connect(self.path)) as db:
            state = store.snapshot(db)
            data = proposals.catalog(state, proposals.directories(self.root), store.review_rejected(db))
            require(data["version"] == payload.get("version"),
                    "Мир или выбор изменился. Обнови список предложений.")
            if action != "generate":
                # Never use a quest, a filename or an SQL fragment supplied by the browser.
                items = [i for run in data["runs"] for i in run["items"]]
                if data["pending"]:
                    items.append(data["pending"])
                item = next((i for i in items if i["key"] and i["key"] == payload.get("key")), None)
                require(item, "Этот вариант больше не найден. Обнови список.")
                allowed = {"planned": {"finish", "reject"}, "rejected": {"restore"},
                           "ready": {"replace" if data["pending"] else "accept", "reject"}}
                require(action in allowed.get(item["status"], ()), "Этот вариант уже нельзя выбрать.")
                # A plan imported via CLI can lack an original run. Preserve it for undo.
                pending = data["pending"]
                if (pending and pending.get("fallback") and
                        (action == "replace" or (action == "reject" and item["status"] == "planned"))):
                    base, _ = store.review_base(state)
                    self.save_choice(base, dict(quest=pending["quest"], revision=pending["source"],
                        context=generation.context(base, pending["quest"]["parents"]),
                        attempts=[], backend=pending["origin"]))
                store.decide(db, action, data["revision"], item["source"], item["quest"], item["origin"])
                store.save_state(db, self.path)
                return dict(data=self.state())
            base, _ = store.review_base(state)
        return self._generate(base, payload.get("model"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, code, body, mime="application/json"):
        if mime == "application/json":
            body = store.pack(body)
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; img-src data:; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def _allowed(self, desk=None):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            return False
        return desk is None or (
            self.headers.get("Origin") == "http://" + host and
            self.headers.get_content_type() == "application/json" and
            self.headers.get("X-Quest-Token") == desk.token)

    def do_GET(self):
        if not self._allowed():
            return self.send(403, {"error": "Открой локальную страницу."})
        app = self.server.library
        url = urlsplit(self.path)
        if url.path == "/api/stories":
            return self.send(200, {"library_id": app.library_id, "stories": app.stories()})
        if url.path not in ("/", "/index.html", "/api/state"):
            return self.send(404, {"error": "Страница не найдена."})
        query = parse_qs(url.query)
        name = query.get("story", [None])[0]
        if not name and url.path != "/api/state":
            return self.send(200, proposals.render(stories=app.stories()), "text/html")
        try:
            desk = app.open(name)
            if url.path == "/api/state":
                return self.send(200, desk.state())
            if query.get("view") == ["world"]:
                with closing(store.connect(desk.path)) as db:
                    page = proposals.render(story=name, snapshot=store.snapshot(db))
            else:
                choices, default = desk.model_choices()
                page = proposals.render(story=name, data=desk.state(), token=desk.token,
                                        models=[dict(id=k, label=local.MODELS[k].label) for k in choices],
                                        defaultModel=default)
        except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, RuntimeError) as exc:
            message = f"Не удалось открыть историю «{name}». {exc}"
            if url.path == "/api/state":
                return self.send(400, {"error": message})
            page = proposals.render(stories=app.stories(), error=message)
        self.send(200, page, "text/html")

    def do_POST(self):
        # On Windows, closing with an unread body can reset the connection
        # before the client receives a 403. Only parse JSON after authorization.
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        body = self.rfile.read(size) if 0 < size < 4096 else None
        url = urlsplit(self.path)
        if url.path != "/api/action":
            return self.send(404, {"error": "Страница не найдена."})
        name = parse_qs(url.query).get("story", [None])[0]
        desk = self.server.library.desks.get(name)
        if not desk or not self._allowed(desk):
            return self.send(403, {"error": "Обнови страницу локального приложения."})
        try:
            require(body is not None and len(body) == size, "Неверная длина запроса.")
            require(self.server.library.open(name) is desk, "История изменилась. Обнови страницу.")
            payload = json.loads(body)
            result = desk.action(payload)
        except Invalid as exc:
            return self.send(409, {"error": str(exc)})
        except (ValueError, KeyError, TypeError):
            return self.send(400, {"error": "Неверный формат данных."})
        except (OSError, sqlite3.Error) as exc:
            return self.send(500, {"error": f"Обнови страницу и проверь состояние мира. {exc}"})
        self.send(200, result)


class LibraryServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets two instances serve the same address.
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False


def server(library, port):
    httpd = LibraryServer(("127.0.0.1", port), Handler)
    httpd.library = library
    return httpd


def serve(engine="auto", style="quest", port=proposals.DEFAULT_PORT, browser=True, story=None, model=None):
    require(1 <= port <= 65535, "Порт должен быть от 1 до 65535.")
    url = f"http://127.0.0.1:{port}/"
    if story:
        url += "?" + urlencode({"story": story})
    library = Library(store.EXAMPLES, engine, style, model)
    try:
        httpd = server(library, port)
    except OSError as exc:
        # A second double-click should reopen the running library.
        try:
            with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as http:
                http.request("GET", "/api/stories")
                response = http.getresponse()
                info = json.load(response) if response.status == 200 else None
        except (OSError, HTTPException, ValueError):
            info = None
        if isinstance(info, dict) and isinstance(info.get("stories"), list):
            require(info.get("library_id") == library.library_id,
                    f"Порт {port} занят другой копией Летописи. Укажи другой порт через --port.")
            print(f"Летопись уже запущена  {url}")
            if browser:
                webbrowser.open(url)
            return
        raise Invalid(f"Не удалось открыть порт {port}. Укажи другой через --port. {exc}") from exc
    with httpd:
        print(f"\nЛетопись  {url}\nОставь окно открытым. Для остановки нажми Ctrl+C.", flush=True)
        if browser:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
