"""The portal server: the shell, the panels' declarations, summaries, inbox and reads, behind the app's guards.

Two modes share every route. **Local** (a :class:`bricksmith.portal.session.Session` given): loopback hosts only, the
session middleware admits the cookie or the bearer token, and the caller is the local user. **Databricks App**
(``on_behalf_of``): the platform forwards the caller's token and email, and :mod:`bricksmith.app.access` resolves the
identity and the role. Both run under :class:`bricksmith.app.guards.Guards` and log refusals and writes through the
app's audit logger; panel reads go through a :class:`bricksmith.app.cache.ReadCache` per identity when one is given.

Routes: ``/`` (the shell), ``/api/health`` (no project data), ``/api/panels``, ``/api/summary`` (the tray's aggregate),
``/api/inbox``,
``/api/find`` and ``/api/account`` (the palette's names and who is signed in, :mod:`bricksmith.portal.find`),
``/brand.css`` (the accent of ``[portal.brand]``), ``/brand/logo`` (its declared logo),
``GET /api/panels/<id>/<read>``, ``POST /api/panels/<id>/<write>`` (a panel's
:class:`bricksmith.portal.panel.Action` on a JSON object body, at the role it declares; every write is refused under
``read_only``, and a write that succeeds drops that panel's cached reads) and ``/screens/<id>.js`` (each panel's
screen module). The vendored libraries are the
monitoring app's own files (decision 0028), served under ``/static/vendor``.

A person's "Read again" sends one id in the header :data:`READ_AGAIN`: the first request that carries an id a panel has
not seen from this caller drops the caller's cached reads of that panel and what the panel itself keeps
(:meth:`bricksmith.portal.panel.Panel.renew`). On ``/api/panels`` and ``/api/inbox`` it does so for every panel and
computes the caller's summaries again; a panel drops what it keeps once per id, on whichever route comes first. Costs
keeps its billing figures: a press renews them only on its own screen. The parallel reads of one screen share the
id and so one bypass; the periodic refresh sends none. A mounted application reads the same header for the cache of its
own.

FastAPI is imported inside :func:`create_portal`, so the module imports without the ``portal`` extra.
"""

import getpass
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.access import Access, Identity, audit, require, shown_name
from bricksmith.app.cache import READ_AGAIN, Key, Presses, ReadCache
from bricksmith.app.guards import Guards, Refused, reply
from bricksmith.failures import trail
from bricksmith.portal import brand, find
from bricksmith.portal.answers import Answers
from bricksmith.portal.config import profile_state, shown_profile
from bricksmith.portal.panel import SECTIONS, Partial, PortalContext
from bricksmith.portal.registry import Registry, Unavailable
from bricksmith.portal.session import LocalSession, Session
from bricksmith.portal.shown import clean
from bricksmith.portal.summaries import Summaries
from bricksmith.sdk_log import mask_sdk_log

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI, Request
    from fastapi.responses import Response

    from bricksmith.app.guards import ASGIApp, Receive, Scope, Send
    from bricksmith.portal.assistant import Assistant
    from bricksmith.portal.config import PortalConfig

TOKEN_HEADER = "x-forwarded-access-token"  # noqa: S105 - the header's name, not a secret
EMAIL_HEADER = "x-forwarded-email"
STATIC = Path(__file__).parent / "static"
VENDOR = Path(__file__).parent.parent / "app" / "static" / "vendor"
#: The monitoring app's page modules, which the monitoring screens import as they are.
APP_STATIC = Path(__file__).parent.parent / "app" / "static"
LOG = logging.getLogger("bricksmith.portal")
#: The logo is a picture and nothing else: opened on its own, a script inside an SVG still does not run.
LOGO_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


def _json(payload: object, status: int = 200) -> "Response":
    from fastapi.responses import Response  # noqa: PLC0415 - the portal extra, loaded where used

    return Response(json.dumps(payload, default=str), status_code=status, media_type="application/json")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _local_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - no login name (a container): the session still holds the token
        return "local"


def _local_name(login: str) -> str:
    """Return the full name the operating system holds for ``login`` (``""`` for none, as on Windows)."""
    try:
        import pwd  # noqa: PLC0415 - not on Windows

        return shown_name(pwd.getpwnam(login).pw_gecos.partition(",")[0], login)
    except (ImportError, KeyError):
        return ""


class Portal:
    """Resolve the caller of a request and answer the routes over the registry."""

    def __init__(  # noqa: PLR0913 - one keyword per setting of the portal
        self,
        registry: Registry,
        *,
        project: Path,
        config: "PortalConfig",
        on_behalf_of: bool = False,
        access: Access | None = None,
        read_only: bool = False,
        cache: ReadCache | None = None,
    ) -> None:
        """Bind the panels, the project, the settings, the mode, the access rules and the cache."""
        self.registry, self.project, self.config = registry, project, config
        self.on_behalf_of, self.access, self.read_only, self.cache = on_behalf_of, access or Access(), read_only, cache
        author, login = self.access.local_author, _local_user()
        self.local = Identity(author) if author else Identity(login, name=_local_name(login))
        #: What panels that mount an application share between them (one cache, one factory), by key.
        self.shared: dict[str, Any] = {}
        #: Every panel's summary, computed concurrently under a deadline and cached per identity.
        self.summaries = Summaries(registry)
        self._presses = Presses()
        #: The last answer of the panels that Home shows without a read of its own, per identity.
        self.answers = Answers()

    def caller(self, request: "Request", role: str = "viewer") -> PortalContext:
        """Authorize the request for ``role`` and return the panels' context for this caller."""
        if self.on_behalf_of:
            token = request.headers.get(TOKEN_HEADER)
            if not token:
                raise Refused(401, f"missing {TOKEN_HEADER}: open the portal through the workspace")
            who = self.access.identity(request.headers.get(EMAIL_HEADER), token, on_behalf_of=True)
        else:
            who = self.local
        request.state.identity = who
        require(who, role)
        return self.context(who, request.headers.get(TOKEN_HEADER) if self.on_behalf_of else None)

    def context(self, who: Identity, token: str | None = None) -> PortalContext:
        """Return the panels' context for ``who`` (and the caller's token under a Databricks App)."""
        return PortalContext(
            self.project,
            self.config,
            identity=who.email,
            role=who.role,
            token=token,
            extras={"read_only": self.read_only, "shared": self.shared},
            answers=self.answers,
        )

    def _asked_again(self, request: "Request", ctx: PortalContext, panel_id: str) -> bool:
        """Drop the caller's cache of ``panel_id`` when the request carries a "Read again" not seen there; say so.

        ``""`` stands for the summaries and for what every panel keeps. What a panel keeps is dropped once per press,
        by whichever request comes first: a second drop would throw away what the press has just read. The billing
        figures are the exception: Costs keeps them, and a press renews them only on its own screen.
        """
        mark, identity = request.headers.get(READ_AGAIN, ""), ctx.identity
        pressed = replace(ctx, extras={**ctx.extras, "press": mark[:64]})
        for panel in self.registry.panels:
            if panel_id in ("", panel.id):
                self._presses.once(
                    ("renew", identity, panel.id), mark, lambda panel=panel: self.registry.renew([panel], pressed)
                )

        def drop() -> None:
            if not panel_id:
                self.summaries.renew(identity)
            elif self.cache is not None:
                self.cache.invalidate(
                    lambda key: key.identity == identity and key.monitor == panel_id, monitors=(panel_id,)
                )

        return self._presses.once(("reads", identity, panel_id), mark, drop)

    def warm(self) -> None:
        """Start the local caller's summaries in the background; a Databricks App has no caller before a request."""
        if not self.on_behalf_of:
            self.summaries.warm(self.context(self.local))

    def panels(self, request: "Request") -> dict[str, Any]:
        """Return every panel's declaration and summary, the sections and the shell's settings.

        A summary not computed within :attr:`Summaries.panels_wait` is the one held before, or pending.
        """
        ctx = self.caller(request)
        self._asked_again(request, ctx, "")
        found = self.summaries.collect(ctx, self.summaries.panels_wait)
        return {
            "project": self.project.name,
            "person": request.state.identity.name,
            "brand": self.brand(),
            "sections": list(SECTIONS),
            "refresh_seconds": self.config.refresh_seconds,
            "read_only": self.read_only,
            "connection": {
                "profile": shown_profile(self.config),
                "profile_state": profile_state(self.config),
                "warehouse": clean(self.config.warehouse),
            },
            "panels": [{**p.describe(ctx), "summary": found[p.id]} for p in self.registry.panels],
        }

    def brand(self) -> dict[str, str | None]:
        """Return what the top bar shows: the name, the accent in effect (``None``: default) and the logo's route."""
        return {
            "name": clean(self.config.brand.name) or self.project.name,
            "accent": self.config.brand.accent,
            "logo": "/brand/logo" if self.config.logo else None,
        }

    def summary(self, request: "Request") -> dict[str, Any]:
        """Return the aggregate the tray reads, with the effective ``notifications`` setting it honors.

        Waits at most :attr:`Summaries.summary_wait` for any panel's summary.
        """
        return {
            **self.summaries.aggregate(self.caller(request), self.summaries.summary_wait),
            "project": self.project.name,
            "at": _now(),
            "notifications": self.config.notifications,
        }

    def inbox(self, request: "Request") -> dict[str, Any]:
        """Return every item waiting for a person, and the panels whose items could not be read."""
        ctx = self.caller(request)
        self._asked_again(request, ctx, "")
        return self.registry.inbox(ctx)

    def find(self, request: "Request") -> dict[str, Any]:
        """Return what the palette searches, from what is kept for the caller: no source is read."""
        return find.search(self.registry, self.caller(request))

    def account(self, request: "Request") -> dict[str, Any]:
        """Return who the caller is and how the portal reads, to the caller."""
        self.caller(request)
        return find.account(request.state.identity, self.config, on_behalf_of=self.on_behalf_of)

    def read(self, request: "Request", panel_id: str, name: str) -> Any:  # noqa: ANN401 - the panel's JSON
        """Run one panel read (through the cache when one is on, past it once when a person asks to read again)."""
        ctx = self.caller(request)
        panel = self.registry.get(panel_id)
        if panel is None or name not in panel.reads():
            raise Refused(404, "not found")
        query = dict(request.query_params)
        fresh, press = self._asked_again(request, ctx, panel_id), request.headers.get(READ_AGAIN, "")[:64]
        if press:
            ctx = replace(ctx, extras={**ctx.extras, "press": press, **({"fresh": True} if fresh else {})})

        def compute() -> Any:  # noqa: ANN401 - the panel's JSON
            try:
                return self.registry.read(panel, name, ctx, query)
            except Unavailable as error:
                raise Refused(503, str(error)) from None

        if self.cache is None:
            return compute()
        # the role is part of the key: an answer made for an approver never reaches the same person with a lower role
        version = getattr(panel, "version", None)
        probe = (lambda: version(ctx)) if callable(version) else (lambda: "")
        key = Key(ctx.identity, panel_id, name, ctx.role or "", tuple(sorted(query.items())))
        value, how = self.cache.get(key, probe, compute, keep=lambda value: not isinstance(value, Partial))
        request.state.cache = how
        return value

    def screen(self, panel_id: str) -> Path | None:
        """Return the screen module of ``panel_id`` when the panel declares one that exists."""
        panel = self.registry.get(panel_id)
        if panel is None or panel.screen is None or not panel.screen.is_file():
            return None
        return panel.screen

    def write(self, request: "Request", panel_id: str, name: str, body: bytes) -> Any:  # noqa: ANN401 - the panel's JSON
        """Run one panel write: read-only refuses first, then the action's own role, then the JSON object body."""
        ctx = self.caller(request, "operator")
        if self.read_only:
            raise Refused(403, "the portal is read-only")
        panel = self.registry.get(panel_id)
        action = None if panel is None else panel.writes().get(name)
        if panel is None or action is None:
            raise Refused(404, "not found")
        require(request.state.identity, action.role)
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise Refused(400, "a write takes a JSON object")
        try:
            done = self.registry.write(panel, name, ctx, payload)
        except Unavailable as error:
            raise Refused(503, str(error)) from None
        if self.cache is not None:
            self.cache.invalidate(lambda key: key.monitor == panel_id, monitors=(panel_id,))
        self.summaries.forget(panel_id)
        return done


def _answer(request: "Request", work: "Callable[[], object]") -> "Response":
    """Run ``work`` and turn its result or failure into the JSON reply; audit writes and every refusal."""
    try:
        reply = _json(work())
    except Refused as refused:
        reply = _json({"error": refused.message, **({"state": "unknown"} if refused.status == 503 else {})},  # noqa: PLR2004
                      refused.status)  # fmt: skip
    except Exception as error:  # noqa: BLE001 - one panel's failure is its own state, never the portal's
        LOG.warning("%s failed: %s", request.url.path, trail(error))
        reply = _json({"error": f"the read failed: {type(error).__name__}", "state": "unknown"}, 503)
    if request.method == "POST" or reply.status_code >= 400:  # noqa: PLR2004 - the first error status
        audit(getattr(request.state, "identity", None), f"{request.method} {request.url.path}", str(reply.status_code))
    if getattr(request.state, "cache", None):
        reply.headers["x-cache"] = request.state.cache
    return reply


def create_portal(  # noqa: PLR0913 - one keyword per setting of the portal
    registry: Registry,
    *,
    project: Path,
    config: "PortalConfig",
    allowed_hosts: tuple[str, ...],
    session: Session | None = None,
    on_behalf_of: bool = False,
    access: Access | None = None,
    read_only: bool = False,
    cache: ReadCache | None = None,
    assistant: "Callable[[Portal], Assistant] | None" = None,
) -> "FastAPI":
    """Return the portal app; ``session`` is the local mode's, and ``on_behalf_of`` the Databricks App mode.

    ``assistant`` builds the assistant from the portal instead of the default (providers from ``[ai]``); for tests.
    """
    from fastapi import FastAPI  # noqa: PLC0415 - the portal extra, loaded where used
    from fastapi.staticfiles import StaticFiles  # noqa: PLC0415

    if session is None and not on_behalf_of:
        msg = "a local portal needs a session; a Databricks App portal sets on_behalf_of"
        raise ValueError(msg)
    mask_sdk_log()
    portal = Portal(
        registry, project=project, config=config, on_behalf_of=on_behalf_of, access=access, read_only=read_only,
        cache=cache,
    )  # fmt: skip
    app = FastAPI(title="Project portal", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.portal = portal
    if session is not None:
        app.add_middleware(LocalSession, session=session)
    app.add_middleware(Guards, allowed_hosts=allowed_hosts)

    _pages(app, portal)
    _api(app, portal)
    _mounts(app, portal)
    from bricksmith.portal.assistant_routes import mount  # noqa: PLC0415 - the assistant's routes, over the same guards

    mount(app, portal, assistant)
    app.mount("/static/vendor", StaticFiles(directory=VENDOR, check_dir=False), name="vendor")
    app.mount("/static/app", StaticFiles(directory=APP_STATIC, check_dir=False), name="app")
    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")
    return app


class _ReadOnly:
    """Refuse every change a mounted application would receive while the portal is read-only."""

    def __init__(self, app: "ASGIApp", portal: Portal) -> None:
        self.app, self.portal = app, portal

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        if scope["type"] == "http" and self.portal.read_only and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            audit(None, f"{scope['method']} {scope['path']}", "403")
            await reply(send, 403, {"error": "the portal is read-only"})
            return
        await self.app(scope, receive, send)


def _mounts(app: "FastAPI", portal: Portal) -> None:
    """Mount the application each panel asks for (once per path); a panel that fails to mount is skipped."""
    taken: set[str] = set()
    for panel in portal.registry.panels:
        try:
            found = panel.mount(portal)
        except Exception as error:  # noqa: BLE001 - one panel's failure never breaks the portal
            LOG.warning("panel %s failed to mount: %s", panel.id, trail(error))
            continue
        if found is None or found[0] in taken:
            continue
        taken.add(found[0])
        app.mount(found[0], _ReadOnly(found[1], portal))


def _pages(app: "FastAPI", portal: Portal) -> None:
    """Register the shell's page, the health probe, the screens and the not-found answer."""
    from fastapi import Request  # noqa: PLC0415 - the portal extra; the routes' annotation, read by FastAPI
    from fastapi.responses import FileResponse, Response  # noqa: PLC0415
    from starlette.exceptions import HTTPException  # noqa: PLC0415

    @app.exception_handler(HTTPException)
    async def not_found(_request: Request, error: HTTPException) -> Response:
        return _json({"error": str(error.detail).lower()}, error.status_code)

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/api/health")
    def health() -> Response:
        return _json({"ok": True, "mode": "app" if portal.on_behalf_of else "local"})

    @app.get("/brand.css")
    def brand_sheet() -> Response:
        return Response(brand.css(portal.config.brand.accent), media_type="text/css; charset=utf-8")

    @app.get("/brand/logo")
    def brand_logo() -> Response:
        logo = portal.config.logo
        if logo is None:
            return _json({"error": "not found"}, 404)
        return Response(logo.data, media_type=logo.media_type, headers={"content-security-policy": LOGO_POLICY})

    @app.get("/screens/{panel_id}.js")
    def screen(panel_id: str) -> Response:
        found = portal.screen(panel_id)
        if found is None:
            return _json({"error": "not found"}, 404)
        return FileResponse(found, media_type="text/javascript; charset=utf-8")


def _api(app: "FastAPI", portal: Portal) -> None:
    """Register the JSON API over the panels."""
    from fastapi import Request  # noqa: PLC0415 - the portal extra; the routes' annotation, read by FastAPI
    from fastapi.responses import Response  # noqa: PLC0415
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415

    @app.get("/api/panels")
    def panels(request: Request) -> Response:
        return _answer(request, lambda: portal.panels(request))

    @app.get("/api/summary")
    def summary(request: Request) -> Response:
        return _answer(request, lambda: portal.summary(request))

    @app.get("/api/inbox")
    def inbox(request: Request) -> Response:
        return _answer(request, lambda: portal.inbox(request))

    @app.get("/api/find")
    def names(request: Request) -> Response:
        return _answer(request, lambda: portal.find(request))

    @app.get("/api/account")
    def account(request: Request) -> Response:
        return _answer(request, lambda: portal.account(request))

    @app.get("/api/panels/{panel_id}/{name}")
    def read(request: Request, panel_id: str, name: str) -> Response:
        return _answer(request, lambda: portal.read(request, panel_id, name))

    @app.post("/api/panels/{panel_id}/{name}")
    async def write(request: Request, panel_id: str, name: str) -> Response:
        body = await request.body()
        return await run_in_threadpool(_answer, request, lambda: portal.write(request, panel_id, name, body))


__all__ = ["EMAIL_HEADER", "READ_AGAIN", "TOKEN_HEADER", "Portal", "create_portal"]
