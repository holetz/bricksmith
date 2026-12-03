"""`cq portal serve` — one loopback server over every registered project.

The registry is read once, at start. Each project gets its own `Portal` from the specs pillar,
all sharing one token, one host and one port; `Central.handle` routes `/p/<name>/api/...` to the
project's portal with the prefix stripped, so every gate, CAS and refusal is that portal's own.
The page, its assets and the one-use nonce go through a door `Portal` over no root that never
reaches a backend, because every `/api/` path is answered here before it could.

The specs portal and the worktree reader are borrowed (`quenching.common.lent`), never imported:
`cq` lends them under `LOANS["portal"]`.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sys
import threading
import time
from urllib.parse import quote, unquote, urlsplit

from quenching.common.lent import borrow
from quenching.common.output import OK, emit, refuse
from quenching.common.version import VERSION
from quenching.portal import compat, registry
from quenching.portal.registry import PortalRefusal

SPECS = "portal.specs"
WORKTREES = "portal.worktrees"
PREFIX = "/p/"
EVENTS = "/api/events"
# The `POST` routes a project of another major still accepts: the confirmed deploy is what
# updates its version, and the chat runs a read-only `claude -p` that writes nothing.
OPEN_ROUTES = ("deploy", "chat")
EVENT_TICK_S = 2.0
KEEPALIVE_S = 15.0
SLOT = re.compile(r"-slot-\d+$")
DEFAULT_WARM = 2
WARM_REFRESH_S = 30.0


def _locked(worktree: str) -> bool:
    """Whether git holds a `locked` file for this linked worktree: its `.git` file points at the
    gitdir, read as a file, no process. The main checkout's `.git` is a directory: never locked."""
    try:
        with open(os.path.join(worktree, ".git"), encoding="utf-8") as stream:
            first = stream.readline().strip()
    except OSError:
        return False
    if not first.startswith("gitdir:"):
        return False
    return os.path.isfile(os.path.join(first[len("gitdir:"):].strip(), "locked"))


class Central:
    """The router over one `Portal` per project; `handle` has `Portal.handle`'s signature."""

    def __init__(self, specs, list_worktrees, projects: list[dict], token: str,
                 read_only: bool = False, host: str = "127.0.0.1", port: int = 0,
                 sessions: dict | None = None, nonce: str | None = None,
                 chat: dict | None = None, warm: int = 0, spawn=None) -> None:
        self.specs, self.list_worktrees = specs, list_worktrees
        self.projects = self._grouped(projects)
        self.token, self.read_only, self.host, self.port = token, read_only, host, port
        self.sessions, self.chat = sessions, chat
        self.warm_n = max(0, warm)
        self._spawn = spawn or self._thread
        self._attach_lock = threading.Lock()
        self.door = specs.Portal("", token, read_only, host, port, nonce=nonce)
        self.door.serve_cmd = "cq portal serve"
        self.portals = {}
        for project in self.projects:
            self.portals[project["name"]] = self._portal(project)

    def _portal(self, project: dict):
        portal = self.specs.Portal(
            project["path"], self.token, self.read_only, self.host, self.port,
            sessions=self.sessions,
            chat={**self.chat, "worktrees": self.list_worktrees} if self.chat else None)
        portal.nonce = None  # only the door trades a nonce for the cookie
        return portal

    @staticmethod
    def _thread(fn) -> None:
        threading.Thread(target=fn, name="portal-warm", daemon=True).start()

    @staticmethod
    def _grouped(projects: list[dict]) -> list[dict]:
        """One entry per repository: entries that resolve to the same git common dir collapse to
        the first, so a registered worktree is the worktree of its main project, never a second
        project. A path git cannot resolve stays as registered."""
        seen, kept = set(), []
        for project in projects:
            try:
                key = registry.repo_root(project["path"])
            except PortalRefusal:
                key = project["path"]
            if key in seen:
                continue
            seen.add(key)
            kept.append(project)
        return kept

    @property
    def nonce(self) -> str | None:
        return self.door.nonce

    def bind(self, port: int) -> None:
        for portal in (self.door, *self.portals.values()):
            portal.port = port

    def handle(self, method: str, target: str, headers: dict[str, str],
               body: bytes = b"") -> tuple[int, dict, bytes]:
        low = {k.lower(): v for k, v in headers.items()}
        error = self.specs._error
        if not self.door.check_host(low):
            return error(403, "sp-portal-bad-host", "Host header is not this server")
        if not self.door.check_origin(low, required=method == "POST"):
            return error(403, "sp-portal-bad-origin", "Origin is not this server")
        parts = urlsplit(target)
        path = parts.path
        if not (path.startswith(PREFIX) or path.startswith("/api/")):
            return self.door.handle(method, target, headers, body)
        if not self.door.check_token(low):
            return error(401, "sp-portal-token", "a valid token is required on every API call")
        if path.startswith(PREFIX):
            name, _, rest = path[len(PREFIX):].partition("/")
            portal = self.portals.get(unquote(name))
            if portal is None:
                return error(404, "portal-unknown-project", f"no registered project {unquote(name)!r}")
            if not rest.startswith("api/"):
                return error(404, "sp-portal-not-found", f"no such route: {path}")
            if method == "POST" and rest.removeprefix("api/").strip("/") not in OPEN_ROUTES:
                state = compat.check(portal.root)
                if state["compatible"] is False:
                    return error(409, "portal-project-incompatible",
                                 f"{unquote(name)!r} carries quenching {state['installedVersion']}"
                                 f" and this app is {state['version']}: its major differs, so "
                                 f"nothing is written to it; {state['offer']}",
                                 installedVersion=state["installedVersion"],
                                 version=state["version"], offer=state["offer"])
            query = f"?{parts.query}" if parts.query else ""
            return portal.handle(method, f"/{rest}{query}", headers, body)
        route = path.rstrip("/")
        if route == "/api/projects":
            if method == "POST":
                return self._add_project(low, body)
            if method != "GET":
                return error(405, "sp-portal-method", "GET or POST only")
            return self.specs._json(200, {"ok": True, "projects": self._projects(),
                                          "recent": self.recent()})
        if route == "/api/recent":
            if method != "POST":
                return error(405, "sp-portal-method", "POST only")
            return self._touch(low, body)
        return error(404, "sp-portal-not-found", f"no such route: {path}")

    def _projects(self) -> list[dict]:
        """Each project with its prefix and its worktrees, read from git's files, no process."""
        return [self._row(project) for project in list(self.projects)]

    def _row(self, project: dict) -> dict:
        root = project["path"]
        trees = self.list_worktrees(root) or [{"path": root, "branch": None, "main": True}]
        return {"name": project["name"], "path": root,
                "prefix": f"{PREFIX}{quote(project['name'], safe='')}",
                **{k: v for k, v in compat.check(root).items() if k != "offer"},
                "worktrees": [{**{k: w.get(k) for k in ("path", "branch", "main")},
                               "slot": bool(SLOT.search(os.path.basename(w["path"]))),
                               "locked": _locked(w["path"])} for w in trees]}

    # ── recents, adding a folder, warm indexes ───────────────────────────────────────────
    def recent(self) -> list[str]:
        """The served projects by recent use, newest first; unreadable state is an empty list."""
        try:
            return [n for n in registry.recents() if n in self.portals]
        except PortalRefusal:
            return []

    def _write_body(self, low: dict, body: bytes):
        """`(data, None)` for a write the server accepts, else `(None, error tuple)`: not
        read-only, JSON object, within the size limit."""
        error = self.specs._error
        if self.read_only:
            return None, error(403, "sp-read-only",
                               "writes are disabled: the portal was started with --read-only")
        if "application/json" not in low.get("content-type", ""):
            return None, error(415, "sp-portal-content-type", "send application/json")
        if len(body) > self.specs.MAX_BODY:
            return None, error(413, "sp-portal-too-large", "request body too large")
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return None, error(400, "sp-portal-bad-json", "the body is not valid JSON")
        if not isinstance(data, dict):
            return None, error(400, "sp-portal-bad-json", "the body must be a JSON object")
        return data, None

    def _touch(self, low: dict, body: bytes):
        data, refused = self._write_body(low, body)
        if refused:
            return refused
        name = data.get("project")
        if not isinstance(name, str) or name not in self.portals:
            return self.specs._error(404, "portal-unknown-project",
                                     f"no registered project {name!r}")
        try:
            registry.touch(name)
        except PortalRefusal as exc:
            return self.specs._error(404, exc.code, exc.message)
        if self.warm_n:
            self._spawn(self.rebalance)
        return self.specs._json(200, {"ok": True, "recent": self.recent()})

    def _add_project(self, low: dict, body: bytes):
        data, refused = self._write_body(low, body)
        if refused:
            return refused
        folder = data.get("path")
        if not isinstance(folder, str) or not folder.strip():
            return self.specs._error(400, "portal-bad-path", "send {\"path\": \"<a folder>\"}")
        try:
            result = registry.add(folder.strip())
        except PortalRefusal as exc:
            return self.specs._error(409 if exc.code == "portal-name-taken" else 400,
                                     exc.code, exc.message)
        project = result["project"]
        with self._attach_lock:
            known = next((p for p in self.projects if p["path"] == project["path"]), None)
            if known is None:
                self.projects.append(project)
                self.portals[project["name"]] = self._portal(project)
                known = project
        return self.specs._json(200, {"ok": True, "added": result["added"] and known is project,
                                      "project": self._row(known)})

    def _warm_set(self) -> list[str]:
        """The N projects kept warm: the most recently used, then registry order."""
        order = self.recent() + [p["name"] for p in self.projects]
        return list(dict.fromkeys(order))[:self.warm_n]

    def rebalance(self) -> None:
        """Open the index of the warm set and release every other one, so memory holds at most N
        indexes. `warm_n == 0` keeps no policy at all: nothing is opened or released here."""
        if not self.warm_n:
            return
        keep = set(self._warm_set())
        for name, portal in list(self.portals.items()):
            if name in keep:
                portal.warm()
            else:
                portal.cool()

    def start_warming(self, stop: threading.Event | None = None,
                      refresh: float = WARM_REFRESH_S) -> threading.Event | None:
        """Keep the warm set warm on a daemon thread: rebalance now and every `refresh` seconds
        (cheap while the refs did not move). None when warming is off."""
        if not self.warm_n:
            return None
        stop = stop or threading.Event()

        def loop():
            while not stop.is_set():
                self.rebalance()
                stop.wait(refresh)
        threading.Thread(target=loop, name="portal-warm", daemon=True).start()
        return stop

    # ── change events (SSE) ──────────────────────────────────────────────────────────────
    def is_events(self, method: str, target: str) -> bool:
        return method == "GET" and urlsplit(target).path.rstrip("/") == EVENTS

    def events_gate(self, method: str, target: str, headers: dict[str, str]):
        """None when the stream may open; else the error tuple, the same gates as `handle`."""
        low = {k.lower(): v for k, v in headers.items()}
        error = self.specs._error
        if not self.door.check_host(low):
            return error(403, "sp-portal-bad-host", "Host header is not this server")
        if not self.door.check_token(low):
            return error(401, "sp-portal-token", "a valid token is required on every API call")
        return None

    def _signatures(self) -> dict:
        return {name: portal.change_token() for name, portal in self.portals.items()}

    @staticmethod
    def _frame(event: str, data: dict) -> bytes:
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()

    def events(self, wait: float = EVENT_TICK_S, keepalive: float = KEEPALIVE_S,
               limit: int | None = None, sleep=time.sleep):
        """The SSE byte stream: `hello` with every project's signature, then `change` for each
        project whose signature moved, and `: keepalive` comments. A project whose backend keeps
        no signature never emits. `limit` ticks end the stream (tests); the server ends it when
        the client closes."""
        known = self._signatures()
        yield b"retry: 3000\n\n" + self._frame("hello", {"projects": known})
        idle, ticks = 0.0, 0
        while limit is None or ticks < limit:
            sleep(wait)
            ticks += 1
            sent = False
            for name, signature in self._signatures().items():
                if signature is not None and signature != known.get(name):
                    known[name] = signature
                    sent = True
                    yield self._frame("change", {"project": name, "signature": signature})
            idle = 0.0 if sent else idle + wait
            if idle >= keepalive:
                idle = 0.0
                yield b": keepalive\n\n"


def make_central_server(central: Central, host: str = "127.0.0.1", port: int = 0):
    """A bound, not yet serving `ThreadingHTTPServer` carrying `central` as `.central`."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    max_body = central.specs.MAX_BODY

    class Handler(BaseHTTPRequestHandler):
        server_version = "quenching-portal"
        protocol_version = "HTTP/1.1"

        def _stream(self, method: str) -> bool:
            if not central.is_events(method, self.path):
                return False
            refused = central.events_gate(method, self.path, dict(self.headers))
            if refused is not None:
                status, headers, payload = refused
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                for chunk in central.events():
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                pass  # the client closed the stream
            return True

        def _run(self, method: str) -> None:
            if self._stream(method):
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(length, max_body + 1)) if length else b""
            status, headers, payload = central.handle(method, self.path, dict(self.headers), body)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(payload)

        def do_GET(self): self._run("GET")
        def do_HEAD(self): self._run("HEAD")
        def do_POST(self): self._run("POST")
        def do_PUT(self): self._run("PUT")
        def do_DELETE(self): self._run("DELETE")

        def log_message(self, *args):  # quiet: the URL is the only thing worth printing
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    central.bind(server.server_address[1])
    server.central = central
    return server


def _unavailable(as_json: bool) -> int:
    return refuse({"code": "portal-serve-unavailable",
                   "message": "this copy carries no specs portal; `cq portal serve` needs the "
                              "quenching-specs module"}, as_json)


def cmd_serve(args) -> int:
    as_json = bool(args.json)
    specs, worktrees = borrow(SPECS), borrow(WORKTREES)
    if specs is None or worktrees is None:
        return _unavailable(as_json)
    if not specs.is_loopback(args.host):
        return refuse({"code": "sp-serve-host",
                       "message": f"the portal binds loopback only; '{args.host}' is refused"},
                      as_json)
    if specs.static_dir() is None:
        return refuse({"code": "sp-portal-assets",
                       "message": "the portal assets (assets/portal) are not installed"}, as_json)
    try:
        projects = registry.list_projects()
    except PortalRefusal as exc:
        return refuse({"code": exc.code, "message": exc.message}, as_json)
    if not projects:
        return refuse({"code": "portal-no-projects",
                       "message": "no project is registered; run `cq portal add <folder>`"},
                      as_json)
    sessions = None
    if args.sessions:
        sessions, refusal = specs.sessions_source()
        if refusal:
            return refuse({k: v for k, v in refusal.items() if k != "exit"}, as_json)
    warm = DEFAULT_WARM if args.warm is None else max(0, args.warm)
    chat, refusal = specs.chat_source(bool(args.chat), args.chat_budget_usd)
    if refusal:
        return refuse({k: v for k, v in refusal.items() if k != "exit"}, as_json)
    central = Central(specs, worktrees.list_worktrees, projects, secrets.token_urlsafe(24),
                      bool(args.read_only), args.host, sessions=sessions, chat=chat, warm=warm)
    server = make_central_server(central, args.host, args.port)
    port = server.server_address[1]
    shown = args.host if ":" not in args.host else f"[{args.host}]"
    url = f"http://{shown}:{port}/?nonce={central.nonce}"
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    registry.write_discovery({"pid": os.getpid(), "host": args.host, "port": port,
                              "token": central.door.token, "url": f"http://{shown}:{port}/",
                              "startedAt": started, "version": VERSION})
    writable, why = central.door.writes_enabled()
    emit(as_json, {"ok": True, "url": url, "host": args.host, "port": port,
                   "projects": [p["name"] for p in projects], "writable": writable,
                   "readOnlyReason": why, "warm": warm, "sessions": sessions is not None,
                   "chat": chat is not None},
         f"quenching portal — {len(projects)} project(s), "
         f"{'read-write' if writable else 'read-only: ' + why}\n{url}\nCtrl-C to stop")
    sys.stdout.flush()
    if args.open:
        import webbrowser
        webbrowser.open(url)
    stop_warming = central.start_warming()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if stop_warming:
            stop_warming.set()
        server.server_close()
        registry.remove_discovery(os.getpid())
    return OK
