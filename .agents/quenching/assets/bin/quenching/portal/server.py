"""`cq portal serve` — the project portal: the shell of panels over the store of the current project.

The request logic is `Portal.handle`, a pure function of (method, target, headers, body) that the
tests call without a socket; `make_server` only wraps it in a `ThreadingHTTPServer`. The store is
read in-process through the module `cq` lends as `portal.store` (`quenching.specs.store_loan`), so
this pillar never imports `specs`.

A panel write is followed by a push of the store's pending writes, in the background (`send_soon` of
the loan); `/api/shell` says `unsent` while the remote lacks any, `GET /api/send` answers it alone,
and `POST /api/send` tries again.

Nothing renews itself: a page reads the store as this clone holds it, and `POST /api/refresh`, which
the person clicks, fetches it (`refresh` of the loan). It is no write, so a read-only portal takes it,
and it holds no lock, so the pages go on answering meanwhile.

Routes: `GET /` (the shell page), `GET /static/<file>` (the shell's assets), `GET /screens/<id>.js`
(a panel's screen), `GET /brand/logo` and `GET /brand/brand.css` (what `shared.portal.brand` declares,
`quenching/common/brand.py`), `GET /api/frame` (the project, the sections and the panels, read without the
store), `GET /api/shell` (the same, every panel with its summary, and the inbox),
`GET /api/panels/<id>/<read>` and `POST /api/panels/<id>/<write>`.

The frame, the shell and every panel read carry `denied` while the role policy refuses this person a write:
`{"<panel>/<write>": "<who may>"}`, asked of the same guard the write asks, so a screen offers no button the server
would answer 403 to. The refusal stays the server's.

SECURITY (`docs/standards/architecture/specs-portal.md` §Security guarantees, the same codes as
`cq specs serve`)
* Loopback only: a non-loopback `--host` is refused before a socket opens.
* A random per-run token is required on every `/api/` call and for the page, carried by the
  `qtoken` cookie (`HttpOnly; SameSite=Strict; Path=/`) or the `X-Quenching-Token` header; never
  in a URL. The printed URL holds a one-use nonce that `GET /?nonce=` trades for the cookie.
  Static assets and screens carry no project data and need nothing; the brand routes need the token.
* The logo route serves the one declared file, never a path of the request.
* `Host` must name the bound loopback address; `Origin`, when sent, must be this server, and every
  POST must send it.
* Writes need `application/json`, at most `MAX_BODY` bytes, and are refused server-side under
  `--read-only` or a read-only store; each write passes the role policy of its action.
* Every page and asset carries a CSP with no inline script or style and no other origin.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from quenching.common.git import unattended
from quenching.common import brand
from quenching.common.lent import borrow
from quenching.common.loopback import bind_refusal, is_loopback
from quenching.common.output import OK, emit, refuse
from quenching.portal.panel import SECTIONS, Panel, PortalContext, Refused, check, weight
from quenching.portal.panels import all_panels

STORE = "portal.store"  # the capability name `cq` lends under
TOKEN_HEADER = "X-Quenching-Token"
COOKIE_NAME = "qtoken"
MAX_BODY = 1_000_000
#: The creation forms whose answer the server remembers.
MAX_KEYS = 256
MAX_DEPTH = 32                  # no write sends a body nested deeper
MAX_DRAIN = 4_000_000           # read off a refused body before the connection closes
MAX_TODAY = 7  # the newest events of the day the home screen lists
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_NAME = re.compile(r"^[a-z0-9-]+$")
# Browsers ask for `/favicon.ico` on their own; a 404 there is the one error in every screen's console.
FAVICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
           b'<rect width="16" height="16" rx="3" fill="#4b5563"/>'
           b'<path d="M4 5h8M4 8h8M4 11h5" stroke="#fff" stroke-width="1.5"/></svg>')
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer"}


def assets_dir() -> Path | None:
    """The shell's assets: `QUENCHING_PORTAL_DIR/shell`, else `portal/shell/` beside `bin/` (the
    plugin and the reader) or beside `scripts/` (the Codex translation)."""
    env = os.environ.get("QUENCHING_PORTAL_DIR")
    here = Path(__file__).resolve()
    for candidate in ([Path(env)] if env else []) + [here.parents[3] / "portal",
                                                    here.parents[4] / "portal"]:
        if (candidate / "shell" / "index.html").is_file():
            return candidate / "shell"
    return None


def _encoded(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8", "backslashreplace")


def _json(status: int, obj) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json; charset=utf-8", **_HEADERS}, _encoded(obj)


def _error(status: int, code: str, message: str, extra: dict | None = None) -> tuple[int, dict, bytes]:
    return _json(status, {**(extra or {}), "ok": False, "code": code, "error": message, "message": message})


def _validated(headers: dict, obj) -> tuple[int, dict, bytes]:
    """A read with a change token: the ETag hashes the content, and a matching `If-None-Match`
    is a bodyless 304, so reading a screen again costs no transfer when nothing moved."""
    status, head, body = _json(200, obj)
    tag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    head = {**head, "ETag": tag}
    if headers.get("if-none-match") == tag:
        return 304, head, b""
    return status, head, body


def _unusable(data: object) -> str:
    """Why a parsed body cannot be taken: nested too deep for the code that reads it, or holding text no file
    can store. "" when it can."""
    pending = [(data, 1)]
    while pending:
        value, depth = pending.pop()
        if isinstance(value, (dict, list)):
            if depth > MAX_DEPTH:
                return "the body is nested too deeply"
            inner = [*value, *value.values()] if isinstance(value, dict) else value
            pending.extend((v, depth + 1) for v in inner)
        elif isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                return "the body holds text that is not valid UTF-8 (a lone surrogate)"
    return ""


class Portal:
    """One portal over one project root. Every panel call happens under `self.lock`."""

    def __init__(self, root: str, token: str, *, store=None, lender=None, read_only: bool = False,
                 host: str = "127.0.0.1", port: int = 0, nonce: str | None = None,
                 panels: list[Panel] | None = None, assets: Path | None = None) -> None:
        self.root, self.token, self.read_only = root, token, read_only
        self.store, self.lender = store, lender
        self.host, self.port = host, port
        self.nonce: str | None = nonce if nonce is not None else secrets.token_urlsafe(18)
        self.panels = list(all_panels() if panels is None else panels)
        for panel in self.panels:
            broken = check(panel)
            if broken:
                raise ValueError(broken)
        self.assets = assets if assets is not None else assets_dir()
        self.lock = threading.RLock()
        self._answered: dict = {}       # (route, key) -> (body sent, answer)

    # ── gates ────────────────────────────────────────────────────────────────────────────
    def allowed_hosts(self) -> set[str]:
        names = {self.host, "localhost", "127.0.0.1", "[::1]"} if self.host in (
            "127.0.0.1", "localhost", "::1") else {self.host}
        return {f"{n}:{self.port}".lower() for n in names}

    def check_host(self, headers: dict) -> bool:
        return headers.get("host", "").lower() in self.allowed_hosts()

    def check_origin(self, headers: dict, required: bool = False) -> bool:
        origin = headers.get("origin")
        if origin is None:
            return not required
        return origin.lower() in {f"http://{h}" for h in self.allowed_hosts()}

    def check_token(self, headers: dict) -> bool:
        given = headers.get(TOKEN_HEADER.lower())
        if given is None:
            jar = SimpleCookie()
            try:
                jar.load(headers.get("cookie", ""))
            except CookieError:
                return False
            morsel = jar.get(COOKIE_NAME)
            given = morsel.value if morsel else None
        return bool(given) and hmac.compare_digest(str(given), self.token)

    def redeem_nonce(self, given: str | None) -> bool:
        """The one-use nonce of the printed URL: true once, then never again."""
        with self.lock:
            if not given or self.nonce is None or not hmac.compare_digest(given, self.nonce):
                return False
            self.nonce = None
            return True

    def writes_blocked(self) -> str:
        if self.read_only:
            return "the portal was started with --read-only"
        return self.lender.writes_blocked() if self.lender is not None else ""

    def cookie(self) -> str:
        return f"{COOKIE_NAME}={self.token}; HttpOnly; SameSite=Strict; Path=/"

    def context(self) -> PortalContext:
        return PortalContext(self.root, os.path.basename(os.path.normpath(self.root)) or self.root,
                             store=self.store, read_only=bool(self.writes_blocked()))

    def panel(self, panel_id: str) -> Panel | None:
        return next((p for p in self.panels if p.id == panel_id), None)

    # ── request entry ────────────────────────────────────────────────────────────────────
    def handle(self, method: str, target: str, headers: dict[str, str],
               body: bytes = b"") -> tuple[int, dict, bytes]:
        # Every request, so no route can forget it: a push or fetch made while answering asks nobody.
        with unattended():
            return self._handle(method, target, headers, body)

    def _handle(self, method: str, target: str, headers: dict[str, str],
                body: bytes) -> tuple[int, dict, bytes]:
        headers = {k.lower(): v for k, v in headers.items()}
        if not self.check_host(headers):
            return _error(403, "sp-portal-bad-host", "Host header is not this server")
        if not self.check_origin(headers, required=method == "POST"):
            return _error(403, "sp-portal-bad-origin", "Origin is not this server")
        parts = urlsplit(target)
        path, query = parts.path, parse_qs(parts.query)
        if path.startswith("/api/"):
            return self._api(method, path, query, headers, body)
        if method not in ("GET", "HEAD"):
            return _error(405, "sp-portal-method", "static files are read-only")
        if path in ("/", "/index.html"):
            if self.check_token(headers):
                return self._file("index.html")
            if method == "GET" and self.redeem_nonce((query.get("nonce") or [None])[0]):
                # 200 + meta refresh, not a 303: WebKitGTK drops the Strict cookie on the request
                # that follows a redirect of a script-started navigation.
                page = ('<!doctype html><meta charset="utf-8">'
                        f'<meta http-equiv="refresh" content="0; url={html.escape("/")}">')
                return 200, {"Content-Type": "text/html; charset=utf-8", "Set-Cookie": self.cookie(),
                             "Content-Security-Policy": "default-src 'none'", **_HEADERS}, \
                    page.encode("utf-8")
            return _error(401, "sp-portal-token", "open the URL `cq portal serve` printed")
        if path == "/favicon.ico":
            return 200, {"Content-Type": "image/svg+xml", "Content-Security-Policy": CSP, **_HEADERS}, FAVICON
        if path.startswith("/static/"):
            return self._file(unquote(path[len("/static/"):]))
        if path in ("/brand/logo", "/brand/brand.css"):
            return self._brand(path, headers)
        match = re.fullmatch(r"/screens/([a-z0-9-]+)\.js", path)
        if match:
            found = self.panel(match.group(1))
            if found is not None and found.screen:
                return self._file(f"screens/{found.id}.js")
        return _error(404, "sp-portal-not-found", f"no such asset: {path}")

    def _brand(self, path: str, headers: dict) -> tuple[int, dict, bytes]:
        if not self.check_token(headers):
            return _error(401, "sp-portal-token", "a valid token is required for the brand")
        found = brand.read(self.root)
        if path == "/brand/brand.css":
            return 200, {"Content-Type": "text/css; charset=utf-8", "Content-Security-Policy": CSP,
                         **_HEADERS}, brand.css(found.accent).encode("utf-8")
        if not found.logo:
            return _error(404, "sp-portal-no-logo", "this project declares no logo the portal can show")
        return 200, {"Content-Type": found.logo_type, "Content-Security-Policy": f"{CSP}; sandbox",
                     **_HEADERS}, found.logo

    def _file(self, name: str) -> tuple[int, dict, bytes]:
        if self.assets is None:
            return _error(500, "sp-portal-assets", "the portal assets are not installed")
        root = self.assets.resolve()
        file = (root / name).resolve()
        if root not in file.parents or not file.is_file():
            return _error(404, "sp-portal-not-found", f"no such asset: /{name}")
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if file.suffix == ".js":
            ctype = "text/javascript"
        return 200, {"Content-Type": f"{ctype}; charset=utf-8", "Content-Security-Policy": CSP,
                     **_HEADERS}, file.read_bytes()

    def _api(self, method, path, query, headers, body):
        if method not in ("GET", "POST"):
            return _error(405, "sp-portal-method", "GET or POST only")
        if not self.check_token(headers):
            return _error(401, "sp-portal-token", "a valid token is required on every API call")
        if not os.path.isdir(self.root):
            return _error(410, "sp-portal-root-missing",
                          f"the project at {self.root} is gone: put it back, or stop this server")
        route = path[len("/api/"):].strip("/").split("/")
        if method == "GET" and route == ["frame"]:
            return _json(200, self.frame())
        if method == "GET" and route == ["shell"]:
            return _validated(headers, self.shell())
        if method == "GET" and route == ["send"]:
            return _json(200, {"unsent": self._unsent(self.context()).get("unsent")})
        if method == "POST" and route == ["refresh"]:
            if "application/json" not in headers.get("content-type", ""):
                return _error(415, "sp-portal-content-type", "send application/json")
            return _json(200, self.refresh())
        resend = method == "POST" and route == ["send"]
        if not resend and (len(route) != 3 or route[0] != "panels" or not all(_NAME.match(r) for r in route[1:])):
            return _error(404, "sp-portal-not-found", f"no such route: {path}")
        panel_id, name = ("", "") if resend else (route[1], route[2])
        if method == "GET":
            return self._read(panel_id, name, {k: v[-1] for k, v in query.items()}, headers)
        why = self.writes_blocked()
        if why:
            return _error(403, "sp-read-only", f"writes are disabled: {why}")
        if "application/json" not in headers.get("content-type", ""):
            return _error(415, "sp-portal-content-type", "send application/json")
        if len(body) > MAX_BODY:
            return _error(413, "sp-portal-too-large", "request body too large")
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return _error(400, "sp-portal-bad-json", "the body is not valid JSON")
        except RecursionError:
            return _error(400, "sp-portal-bad-json", "the body is nested too deeply")
        if not isinstance(data, dict):
            return _error(400, "sp-portal-bad-json", "the body must be a JSON object")
        if why := _unusable(data):
            return _error(400, "sp-portal-bad-json", why)
        if route == ["send"]:       # try again: pushes what was written, adds no permission
            self._send(0)
            return _json(200, {"ok": True})
        return self._write(panel_id, name, data)

    def _send(self, delay: float | None = None) -> None:
        send = getattr(self.lender, "send_soon", None)
        if send is not None:
            send(self.root, delay)

    def refresh(self) -> dict:
        """Bring the store up to date, waiting for the network; `storeRead` when it did not answer."""
        renew = getattr(self.lender, "refresh", None)
        if renew is not None:
            renew(self.root)
        return {"ok": True, **self._store_read()}

    # ── the shell and the panels ─────────────────────────────────────────────────────────
    def _summary(self, panel: Panel, ctx: PortalContext) -> dict:
        try:
            why = panel.available(ctx)
            if why:
                return {"state": "unknown", "waiting": 0, "text": "", "source": panel.source,
                        "reason": why}
            return panel.summary(ctx).payload()
        except Exception as exc:  # noqa: BLE001 — one panel's failure is its own state
            return {"state": "unknown", "waiting": 0, "text": "", "source": panel.source,
                    "reason": f"o resumo falhou: {type(exc).__name__}"}

    def _one_read(self):
        """The lender's one state of the store for the page being read, where it offers one."""
        hold = getattr(self.lender, "one_read", None)
        return hold(self.root) if hold is not None else contextlib.nullcontext()

    def _store_read(self) -> dict:
        """`{"storeRead": …}` while the store's last fetch stands refused, else {}."""
        notice = getattr(self.store, "read_notice", lambda: None)()
        return {"storeRead": notice} if notice else {}

    def frame(self) -> dict:
        """The shell with nothing counted yet: no verb and no lock, so the page draws its navigation at
        once while `shell` reads the store."""
        ctx = self.context()
        rows = [{**panel.describe(), "summary": {"state": "unknown", "waiting": 0, "text": "",
                                                 "source": panel.source, "reason": ""}}
                for panel in self.panels]
        return {**self._frame(ctx, rows), "inbox": [], "today": [], **self._denied(ctx)}

    def _frame(self, ctx: PortalContext, rows: list[dict]) -> dict:
        found = brand.read(self.root)
        rows.sort(key=lambda p: (SECTIONS.index(p["section"]), p["order"], p["id"]))
        return {"project": ctx.project, "root": self.root, "sections": list(SECTIONS),
                "read_only": ctx.read_only, **self._refresh_state(),
                "brand": {"name": found.name, "logo": "/brand/logo" if found.logo else ""},
                "store": getattr(self.store, "name", "") or "", "panels": rows}

    def shell(self) -> dict:
        ctx = self.context()
        rows, inbox, today = [], [], []
        with self.lock, self._one_read():
            for panel in self.panels:
                summary = self._summary(panel, ctx)
                rows.append({**panel.describe(), "summary": summary})
                if summary["state"] != "unknown":
                    for kept, answer in ((inbox, panel.inbox), (today, panel.today)):
                        try:
                            kept.extend(item.payload() for item in answer(ctx))
                        except Exception:  # noqa: BLE001 — a failing list drops that panel's items only
                            pass
        # the single queue: heaviest state first, then oldest
        inbox.sort(key=lambda i: (-weight(i["state"]), i.get("since") or "", i["panel"], i["id"]))
        today.sort(key=lambda e: e["at"], reverse=True)
        denied = self._denied(ctx)
        for item in inbox:
            if f"{item['panel']}/{item['action'].get('write')}" in denied.get("denied", {}):
                item["action"] = {}
        return {**self._frame(ctx, rows), "inbox": inbox, "today": today[:MAX_TODAY], **self._store_read(),
                **self._unsent(ctx), **denied}

    def _denied(self, ctx: PortalContext) -> dict:
        """`{"denied": …}` while the role policy refuses the person one of the panels' writes, else {}. The answer is
        the write's own `guard`, asked once per action; a read-only portal offers no write, so it asks nothing."""
        guard = getattr(self.lender, "guard", None)
        if guard is None or ctx.read_only:
            return {}
        asked: dict[str, str] = {}

        def who(action: str) -> str:
            """Who may take `action`, "" when the person may."""
            if action not in asked:
                _warning, refusal = guard(action, self.root)
                asked[action] = "" if not refusal else " ou ".join(refusal.get("allowed") or ()) or (
                    "nenhum papel" if "allowed" in refusal else "ninguém enquanto a configuração não é lida")
            return asked[action]

        denied = {}
        for panel in self.panels:
            for name, write in panel.writes().items():
                missing = [who(a) for a in (write.action, *write.also) if a and who(a)]
                if missing:
                    denied[f"{panel.id}/{name}"] = " e ".join(dict.fromkeys(missing))
        return {"denied": denied} if denied else {}

    def _refresh_state(self) -> dict:
        read = getattr(self.lender, "refresh_state", None)
        return read(self.root) if read else {"refreshing": False, "refreshedAt": None}

    def _unsent(self, ctx: PortalContext) -> dict:
        """`{"unsent": …}` while writes of this clone are not on the remote and this portal may send them."""
        read = getattr(self.lender, "send_state", None)
        state = read(self.root) if read and not ctx.read_only else None
        return {"unsent": state} if state else {}

    def _read(self, panel_id: str, name: str, query: dict, headers: dict):
        panel = self.panel(panel_id)
        read = None if panel is None else panel.reads().get(name)
        if read is None:
            return _error(404, "sp-portal-not-found", f"no read {name} on panel {panel_id}")
        try:
            with self.lock, self._one_read():
                answer = read(self.context(), query)
                if isinstance(answer, dict):
                    answer = {**answer, **self._store_read(), **self._denied(self.context())}
                return _validated(headers, answer)
        except Refused as refused:
            return _error(refused.status, refused.code, refused.message, refused.extra)

    def _once(self, route: tuple[str, str], action, data: dict):
        """`action` run once per `form_key`, the one a creation form carries: the same key with the same body answers
        what the first write answered, so sending again after a lost response creates nothing. Kept in memory and
        called under the lock. A refusal that wrote nothing is not kept."""
        key = data.get("form_key")
        if not isinstance(key, str) or not 0 < len(key) <= 100:
            return action.run(self.context(), data)
        if (held := self._answered.get((route, key))) is not None:
            sent, answer = held
            if sent != data:
                made = answer.extra["created"] if isinstance(answer, Refused) else [answer.get("spec")]
                raise Refused(409, "sp-portal-key-reused",
                              f"este formulário já criou a #{', #'.join(map(str, made))} com outro texto, e nada "
                              "mais foi gravado: abra-a para editar, ou feche o formulário e abra de novo para "
                              "criar outra", {"created": made})
            if isinstance(answer, Refused):
                raise answer
            return answer
        try:
            answer = action.run(self.context(), data)
        except Refused as refused:
            if refused.extra.get("created"):
                self._answered[(route, key)] = (data, refused)
            raise
        self._answered[(route, key)] = (data, answer)
        if len(self._answered) > MAX_KEYS:
            del self._answered[next(iter(self._answered))]
        return answer

    def _write(self, panel_id: str, name: str, data: dict):
        panel = self.panel(panel_id)
        action = None if panel is None else panel.writes().get(name)
        if action is None:
            return _error(404, "sp-portal-not-found", f"no write {name} on panel {panel_id}")
        warning = None
        if self.lender is not None and action.action:
            warning, refusal = self.lender.guard(action.action, self.root)
            if refusal:
                return _json(403, {"ok": False, **{k: v for k, v in refusal.items() if k != "exit"}})
        try:
            with self.lock:
                result = self._once((panel_id, name), action, data)
        except Refused as refused:
            return _error(refused.status, refused.code, refused.message, refused.extra)
        finally:
            self._send()            # a refused write may have written part of it
        payload = result if isinstance(result, dict) else {"result": result}
        return _json(200, {"ok": True, **payload, **({"roles": warning} if warning else {})})


def respond(request, method: str, handle) -> None:
    """Answer one HTTP request with `handle`'s tuple; an exception is a JSON 500, never a dropped
    connection."""
    try:
        length = int(request.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    unread = max(0, length - MAX_BODY - 1)
    # what stays unread would be parsed as the next request of a kept connection
    closing = unread > 0 or length > MAX_BODY or bool(request.headers.get("Transfer-Encoding"))
    if length < 0:
        request.close_connection = True
        status, headers, payload = _error(400, "sp-portal-bad-length", "Content-Length is not a size")
    else:
        body = request.rfile.read(min(length, MAX_BODY + 1)) if length else b""
        try:
            status, headers, payload = handle(method, request.path, dict(request.headers), body)
        except Exception as exc:  # noqa: BLE001 — named in the answer and on stderr
            print(f"cq portal serve: {type(exc).__name__}: {exc}", file=sys.stderr)
            status, headers, payload = _error(500, "sp-portal-failure", f"{type(exc).__name__}: {exc}")
    try:
        request.send_response(status)
        for key, value in headers.items():
            request.send_header(key, value)
        request.send_header("Content-Length", str(len(payload)))
        if closing:
            request.send_header("Connection", "close")
            request.close_connection = True
        request.end_headers()
        if method != "HEAD":
            request.wfile.write(payload)
        if unread:
            _drain(request, unread)
    except ConnectionError:
        request.close_connection = True


def _drain(request, unread: int) -> None:
    """Read off what is left of a refused body: closing over unread bytes resets the connection, and the client
    loses the answer."""
    connection = getattr(request, "connection", None)
    if connection is not None:
        connection.settimeout(1)
    try:
        left = min(unread, MAX_DRAIN)
        while left > 0 and (got := request.rfile.read(min(left, 65536))):
            left -= len(got)
    except OSError:
        pass


def make_server(root: str, host: str = "127.0.0.1", port: int = 0, read_only: bool = False, *,
                store=None, lender=None, token: str | None = None):
    """A bound, not yet serving `ThreadingHTTPServer` carrying its `Portal` as `.portal`."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    portal = Portal(root, token or secrets.token_urlsafe(24), store=store, lender=lender,
                    read_only=read_only, host=host)

    class Handler(BaseHTTPRequestHandler):
        server_version = "quenching-portal"
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True      # headers and body leave in two writes

        def _run(self, method: str) -> None:
            respond(self, method, portal.handle)

        def do_GET(self): self._run("GET")
        def do_HEAD(self): self._run("HEAD")
        def do_POST(self): self._run("POST")
        def do_PUT(self): self._run("PUT")
        def do_DELETE(self): self._run("DELETE")

        def log_message(self, *args):  # quiet: the URL is the only thing worth printing
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    portal.port = server.server_address[1]
    server.portal = portal
    return server


def url_of(portal: Portal) -> str:
    shown = portal.host if ":" not in portal.host else f"[{portal.host}]"
    return f"http://{shown}:{portal.port}/?nonce={portal.nonce}"


def cmd_serve(args) -> int:
    as_json = bool(args.json)
    host = args.host
    if not is_loopback(host):
        return refuse({"code": "sp-serve-host", "exit": 2,
                       "message": f"the portal binds loopback only; '{host}' is refused"}, as_json)
    if assets_dir() is None:
        return refuse({"code": "sp-portal-assets", "exit": 2,
                       "message": "the portal assets (assets/portal/shell) are not installed"}, as_json)
    lender = borrow(STORE)
    if lender is None:
        return refuse({"code": "portal-no-store", "exit": 2,
                       "message": "the portal reads the specs store, and the quenching-specs "
                                  "module is not enabled here"}, as_json)
    from quenching.common.config import find_repo_root
    root = find_repo_root(os.getcwd())
    with unattended():
        store, err = lender.open_store(root)
    if err:
        return refuse({"exit": 2, **err}, as_json)
    try:
        server = make_server(root, host, args.port, bool(args.read_only), store=store, lender=lender)
    except (OSError, OverflowError) as exc:
        return refuse(bind_refusal(host, args.port, exc), as_json)
    lender.serve_in_background(root, store)
    portal = server.portal
    url = url_of(portal)
    why = portal.writes_blocked()
    emit(as_json, {"ok": True, "url": url, "host": host, "port": portal.port, "root": root,
                   "backend": getattr(store, "name", ""), "writable": not why,
                   "readOnlyReason": why},
         f"quenching portal — {root} ({getattr(store, 'name', '')}) — "
         f"{'read-write' if not why else 'read-only: ' + why}\n{url}\nCtrl-C to stop")
    sys.stdout.flush()
    lender.warm(root, store)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return OK
