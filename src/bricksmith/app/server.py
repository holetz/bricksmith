"""The monitoring workspace app: FastAPI routes over the monitoring operations, behind the request guards.

The app owns no query. ``ops_for(token)`` returns the monitors of the scope, keyed by kind (``stability``, ``model``),
each implementing :class:`bricksmith.monitor.operations.Operations`; every route calls one of their functions, the
same layer as the CLI verbs, so a write appends exactly the row the matching verb appends. Errors of the operations
are ``400`` with their message, an unknown route or monitor ``404``, anything else ``500`` with no detail.

Decisions follow :mod:`bricksmith.app.writeback`: ``ignore`` and ``snooze`` are bounded acceptances, a repeated write
is not appended again, a write over a decision the user did not see is ``409`` with the newer row, a bulk decision
checks every target before the first write, and the alerts read overlays the decisions no run has folded yet.

FastAPI and starlette (the ``app`` extra) are imported inside the functions that build and answer requests, so the
module imports without the extra, as every module of the package must. The module defers no annotation: a route
defined inside :func:`create_app` is annotated with the ``Request`` class itself, which FastAPI reads to inject it.
"""

import json
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.access import Access, Identity, audit, permission_denied, require
from bricksmith.app.guards import Guards, Refused
from bricksmith.app.settings import SettingsDesk, register
from bricksmith.app.writeback import MARK_CONTENT, Conflict, Policy, check, overlay, translate
from bricksmith.errors import BricksmithError
from bricksmith.monitor.actions import RESOLUTIONS, action_row, latest_actions
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.stability.marks import selector_of

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fastapi import FastAPI, Request
    from fastapi.responses import Response

    from bricksmith.app.settings import SettingsFor
    from bricksmith.monitor.operations import Operations

TOKEN_HEADER = "x-forwarded-access-token"  # noqa: S105 - the header's name, not a secret
EMAIL_HEADER = "x-forwarded-email"
STATIC = Path(__file__).parent / "static"
MONITORS = ("stability", "model")
_READS = ("status", "series", "alerts", "actions", "runs", "marks", "replay")
_SERIES_FILTERS = ("column", "metric", "segment")
#: The optional fields of a decision each monitor's operations accept.
_DECISION_EXTRAS = {"stability": ("resolution", "valid_until"), "model": ("valid_until",)}
_MARK_FIELDS = ("segment", "column", "metric")
#: The column naming the monitored entity, and the typed resolutions of a closure, per monitor.
_ENTITY = {"stability": "dataset", "model": "model"}
_RESOLUTIONS = {"stability": RESOLUTIONS, "model": ()}
#: How many targets one bulk decision may carry, and how many runs the overlay reads to find the latest finished one.
MAX_BULK = 200
_RUNS_SCANNED = 1000

type OpsFor = Callable[[str | None], Mapping[str, Operations]]


def _json(payload: object, status: int = 200) -> "Response":
    from fastapi.responses import Response  # noqa: PLC0415 - the app extra, loaded where used

    return Response(json.dumps(payload, default=str), status_code=status, media_type="application/json")


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _answer(request: "Request", work: "Callable[[], object]") -> "Response":
    """Run ``work`` and turn its result or its failure into the JSON reply; audit writes and every refusal."""
    try:
        reply = _json(work())
    except Conflict as conflict:
        reply = _json({"error": conflict.message, "newer": conflict.newer}, conflict.status)
    except Refused as refused:
        reply = _json({"error": refused.message}, refused.status)
    except (MonitorError, BricksmithError) as error:
        if permission_denied(error.message):
            reply = _json({"error": f"access denied by the workspace grants: {error.message}"}, 403)
        else:
            reply = _json({"error": error.message}, 400)
    except Exception:  # noqa: BLE001 - nothing of an unexpected failure is shown to the browser
        traceback.print_exc()  # the operator's log (stderr) carries the cause the browser never sees
        reply = _json({"error": "internal error"}, 500)
    if request.method == "POST" or reply.status_code >= 400:  # noqa: PLR2004 - the first error status
        audit(getattr(request.state, "identity", None), f"{request.method} {request.url.path}", str(reply.status_code))
    return reply


def _fields(body: bytes) -> dict[str, str]:
    try:
        data: Any = json.loads(body or b"{}")
    except ValueError:
        raise Refused(400, "the body must be a JSON object") from None
    if not isinstance(data, dict):
        raise Refused(400, "the body must be a JSON object")
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _targets(body: bytes) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Parse a bulk body: ``{"decision": {...}, "targets": [{"name", "alert_id", "seen"?}, ...]}``."""
    try:
        data: Any = json.loads(body or b"{}")
    except ValueError:
        raise Refused(400, "the body must be a JSON object") from None
    decision, targets = (data.get("decision"), data.get("targets")) if isinstance(data, dict) else (None, None)
    if not isinstance(decision, dict) or not isinstance(targets, list) or not targets:
        raise Refused(400, "a bulk decision needs a decision object and a non-empty targets list")
    if len(targets) > MAX_BULK:
        raise Refused(400, f"a bulk decision takes at most {MAX_BULK} targets, got {len(targets)}")
    if not all(isinstance(t, dict) for t in targets):
        raise Refused(400, "every target must be an object with name and alert_id")
    fields = {k: v for k, v in decision.items() if isinstance(v, str)}
    return fields, [{k: v for k, v in t.items() if isinstance(v, str)} for t in targets]


def _require(data: "Mapping[str, str]", *names: str) -> None:
    missing = [k for k in names if not data.get(k)]
    if missing:
        raise Refused(400, f"missing: {', '.join(missing)}")


class Workspace:
    """Resolve the monitors of a request and run the reads and writes of the routes."""

    def __init__(  # noqa: PLR0913 - one keyword per setting of the app
        self,
        ops_for: "OpsFor",
        *,
        job_id: str | None = None,
        on_behalf_of: bool = False,
        access: Access | None = None,
        policy: Policy | None = None,
        clock: "Callable[[], str]" = _utc_now,
    ) -> None:
        """Bind the operations factory, the job, the on-behalf-of mode, the access rules, the window and a clock."""
        self.ops_for, self.job_id, self.on_behalf_of = ops_for, job_id, on_behalf_of
        self.access = access or Access()
        self.policy, self.clock = policy or Policy(), clock

    def caller(self, request: "Request", role: str) -> tuple[Identity, str | None]:
        """Authorize the request for ``role``; return the identity (the forwarded email only) and the caller's token.

        Reads need no identity while roles are off (the grants decide); a write names its author, and on behalf of the
        user a write without the forwarded identity is refused ``401``.
        """
        token = request.headers.get(TOKEN_HEADER) if self.on_behalf_of else None
        if self.on_behalf_of and not token:
            raise Refused(401, f"missing {TOKEN_HEADER}: open the app through the workspace")
        email = request.headers.get(EMAIL_HEADER)
        if not email and not self.access.roles_on and (role == "viewer" or not self.on_behalf_of):
            who = Identity(self.access.local_author or "")  # a local write with no author is refused by its own fields
        else:
            who = self.access.identity(email, token, on_behalf_of=self.on_behalf_of)
        request.state.identity = who
        require(who, role)
        return who, token

    def monitors(self, request: "Request", role: str = "viewer") -> "tuple[Mapping[str, Operations], Identity]":
        """Return the monitors for the caller (built from their token under on-behalf-of) and the caller."""
        who, token = self.caller(request, role)
        return self.ops_for(token), who

    def monitor(self, request: "Request", kind: str, role: str = "viewer") -> "tuple[Any, Identity]":
        """Return the operations of one monitor and the caller, or refuse an unknown monitor with ``404``."""
        monitors, who = self.monitors(request, role)
        found = monitors.get(kind) if kind in MONITORS else None
        if found is None:
            raise Refused(404, f"monitor not configured: {kind}")
        return found, who

    def policy_payload(self, request: "Request") -> dict[str, Any]:
        """Return the acceptance window of the project and the resolutions of each monitor's closure."""
        self.caller(request, "viewer")
        resolutions = {kind: list(found) for kind, found in _RESOLUTIONS.items()}
        return {"policy": {**self.policy.payload(self.clock()), "resolutions": resolutions}}

    def overview(self, request: "Request") -> dict[str, Any]:
        """Return the status rows of every configured monitor."""
        monitors, _who = self.monitors(request)
        return {"monitors": {kind: ops.status() for kind, ops in monitors.items()}}

    def read(self, request: "Request", kind: str, name: str) -> dict[str, Any]:
        """Serve one read of one monitor, filtered by the query string."""
        if name not in _READS:
            raise Refused(404, "not found")
        (ops, _who), query = self.monitor(request, kind), request.query_params
        entity = query.get("name") or None
        if name == "status":
            return {name: ops.status()}
        if name == "series":
            filters = {k: query[k] for k in _SERIES_FILTERS if query.get(k)}
            return {name: ops.series(entity or "", **filters)}
        if name == "runs":
            limit = query.get("limit", "20")
            if not limit.isdigit():
                raise Refused(400, "limit must be a number")
            return {name: ops.runs(entity, limit=int(limit))}
        if name == "alerts":
            runs = ops.runs(entity, limit=_RUNS_SCANNED)
            alerts = overlay(ops.alerts(entity), ops.actions(entity), runs, _ENTITY[kind], self.clock())
            return {name: alerts}
        if name == "replay":
            if not hasattr(ops, "replay"):
                raise Refused(404, f"{kind} has no replay")
            return {name: ops.replay(entity or "", as_of=query.get("as_of") or "")}
        if name == "marks" and not hasattr(ops, "marks"):
            raise Refused(404, f"{kind} has no marks")
        fn = getattr(ops, name)
        return {name: fn(entity) if entity else fn()}

    def _decision(self, kind: str, data: dict[str, str]) -> dict[str, str]:
        """Return the decision's stored fields: translated, complete and with only the monitor's extras."""
        data = translate(data, self.policy, self.clock())
        _require(data, "action", "reason", "author")
        accepted = _DECISION_EXTRAS[kind]
        refused = [k for k in ("resolution", "valid_until") if data.get(k) and k not in accepted]
        if refused:
            raise Refused(400, f"{kind}: {', '.join(refused)} not accepted")
        return data

    def _latest(self, ops: Any, kind: str, name: str, cache: dict[str, dict]) -> dict:  # noqa: ANN401 - operations
        """Return the latest decision per alert of the entity ``name`` (read once per entity and request)."""
        if name not in cache:
            cache[name] = latest_actions(ops.actions(name), name, _ENTITY[kind])
        return cache[name]

    def _prepare(self, ops: Any, kind: str, target: dict[str, str], decision: dict[str, str], cache: dict) -> bool:  # noqa: ANN401
        """Validate one decision on one alert as its row would be built; return whether it repeats the latest one."""
        _require(target, "name", "alert_id")
        extra = {k: decision[k] for k in _DECISION_EXTRAS[kind] if decision.get(k)}
        row = action_row(
            entity=_ENTITY[kind], name=target["name"], alert_id=target["alert_id"], action=decision["action"],
            reason=decision["reason"], author=decision["author"], created_at=self.clock(),
            resolutions=_RESOLUTIONS[kind], **extra,
        )  # fmt: skip
        latest = self._latest(ops, kind, target["name"], cache).get(target["alert_id"])
        return check(latest, row, target.get("seen"))

    def _write(self, ops: Any, target: dict[str, str], decision: dict[str, str], kind: str) -> dict[str, Any]:  # noqa: ANN401
        extra = {k: decision[k] for k in _DECISION_EXTRAS[kind] if decision.get(k)}
        return ops.decide(
            target["name"], alert_id=target["alert_id"], action=decision["action"], reason=decision["reason"],
            author=decision["author"], **extra,
        )  # fmt: skip

    def decide(self, request: "Request", kind: str, data: dict[str, str]) -> dict[str, Any]:
        """Append a decision on an alert through the monitor's ``decide``, unless it repeats the latest one."""
        ops, who = self.monitor(request, kind, "operator")
        data["author"] = who.email  # never the form's: the forwarded identity signs every row
        _require(data, "name", "alert_id", "action", "reason", "author")
        decision = self._decision(kind, data)
        target = {k: data[k] for k in ("name", "alert_id", "seen") if k in data}
        cache: dict[str, dict] = {}
        if self._prepare(ops, kind, target, decision, cache):
            return {"action": cache[target["name"]][target["alert_id"]], "duplicate": True}
        return {"action": self._write(ops, target, decision, kind)}

    def decide_many(self, request: "Request", kind: str, body: bytes) -> dict[str, Any]:
        """Apply one decision to many alerts: every target is checked before the first row is appended."""
        ops, who = self.monitor(request, kind, "operator")
        fields, targets = _targets(body)
        fields["author"] = who.email  # never the form's: the forwarded identity signs every row
        decision = self._decision(kind, fields)
        cache: dict[str, dict] = {}
        repeats: list[bool] = []
        for number, target in enumerate(targets, start=1):
            try:
                repeats.append(self._prepare(ops, kind, target, decision, cache))
            except Conflict as conflict:
                conflict.message = f"target {number} ({target.get('alert_id')}): {conflict.message}"
                raise
            except (Refused, MonitorError) as error:
                raise Refused(400, f"target {number} ({target.get('alert_id', '?')}): {error}") from None
        rows = [self._write(ops, t, decision, kind) for t, again in zip(targets, repeats, strict=True) if not again]
        return {"actions": rows, "duplicates": sum(repeats)}

    def mark(self, request: "Request", data: dict[str, str], *, unmark: bool) -> dict[str, Any]:
        """Append a stability mark, or the row that cancels it."""
        ops, who = self.monitor(request, "stability", "operator")
        data["author"] = who.email  # never the form's: the forwarded identity signs every row
        _require(data, "name", "period", "reason", "author", *(() if unmark else ("mark",)))
        keys = (*_MARK_FIELDS, *(() if unmark else ("mark", "valid_until")))
        fields = {k: data[k] for k in keys if data.get(k)}
        selector = selector_of({"period": data["period"].strip(), **fields})
        held = next((m for m in ops.marks(data["name"]) if selector_of(m) == selector), None)
        wanted = {"mark": "unmarked" if unmark else data["mark"], "reason": data["reason"].strip(),
                  "author": data["author"].strip(), "valid_until": fields.get("valid_until")}  # fmt: skip
        if check(held, wanted, data.get("seen"), id_column="mark_id", content=MARK_CONTENT):
            return {"mark": held, "duplicate": True}
        row = ops.mark(
            unmark=unmark, dataset=data["name"], period=data["period"], reason=data["reason"], author=data["author"],
            **fields,
        )  # fmt: skip
        return {"mark": row}

    def reprocess(self, request: "Request", data: dict[str, str]) -> dict[str, Any]:
        """Start the reprocess job with the periods to profile again."""
        ops, _who = self.monitor(request, "stability", "operator")
        _require(data, "periods")
        job = data.get("job_id") or self.job_id
        if not job:
            raise Refused(400, "no reprocess job is configured (start the app with --job)")
        return {"reprocess": ops.reprocess(job, data["periods"])}

    def rerun(self, request: "Request", data: dict[str, str]) -> dict[str, Any]:
        """Start the project's job so the next run re-judges the models and folds the decisions."""
        ops, _who = self.monitor(request, "model", "operator")
        job = data.get("job_id") or self.job_id
        if not job:
            raise Refused(400, "no job is configured (start the app with --job)")
        return {"rerun": ops.rerun(job)}


def create_app(  # noqa: PLR0913 - one keyword per setting of the app
    ops_for: "OpsFor",
    *,
    allowed_hosts: tuple[str, ...],
    job_id: str | None = None,
    on_behalf_of: bool = False,
    access: Access | None = None,
    policy: Policy | None = None,
    clock: "Callable[[], str]" = _utc_now,
    settings_for: "SettingsFor | None" = None,
) -> "FastAPI":
    """Return the app: the page, the JSON API over ``ops_for(token)`` and the guards around both.

    ``settings_for(token)`` returns the settings table the parameters routes read and append to (none: ``404``).
    """
    from fastapi import FastAPI, Request  # noqa: PLC0415 - the app extra, loaded where used
    from fastapi.responses import FileResponse, Response  # noqa: PLC0415
    from fastapi.staticfiles import StaticFiles  # noqa: PLC0415
    from starlette.exceptions import HTTPException  # noqa: PLC0415

    work = Workspace(ops_for, job_id=job_id, on_behalf_of=on_behalf_of, access=access, policy=policy, clock=clock)
    app = FastAPI(title="Monitoring workspace", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.workspace = work
    app.add_middleware(Guards, allowed_hosts=allowed_hosts)

    @app.exception_handler(HTTPException)
    async def not_found(_request: Request, error: HTTPException) -> Response:
        return _json({"error": str(error.detail).lower()}, error.status_code)

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/api/overview")
    def overview(request: Request) -> Response:
        return _answer(request, lambda: work.overview(request))

    @app.get("/api/policy")
    def policy_read(request: Request) -> Response:
        return _answer(request, lambda: work.policy_payload(request))

    @app.get("/api/{kind}/{name}")
    def read(request: Request, kind: str, name: str) -> Response:
        return _answer(request, lambda: work.read(request, kind, name))

    _writes(app, work)
    register(app, SettingsDesk(work, settings_for), _answer, _change)
    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")
    return app


async def _change(request: "Request", act: "Callable[[dict[str, str]], object]") -> "Response":
    """Parse the JSON body, then run the write in the thread pool (the operations block on the warehouse)."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415 - the app extra, loaded where used

    try:
        data = _fields(await request.body())
    except Refused as refused:
        return _json({"error": refused.message}, refused.status)
    return await run_in_threadpool(_answer, request, lambda: act(data))


async def _change_raw(request: "Request", act: "Callable[[bytes], object]") -> "Response":
    """Run a write that parses its own body (a bulk decision) in the thread pool."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415 - the app extra, loaded where used

    body = await request.body()
    return await run_in_threadpool(_answer, request, lambda: act(body))


def _writes(app: "FastAPI", work: Workspace) -> None:
    """Register the write routes."""
    from fastapi import Request  # noqa: PLC0415 - the app extra; the routes' annotation, read by FastAPI
    from fastapi.responses import Response  # noqa: PLC0415

    @app.post("/api/stability/mark")
    async def mark(request: Request) -> Response:
        return await _change(request, lambda d: work.mark(request, d, unmark=False))

    @app.post("/api/stability/unmark")
    async def unmark(request: Request) -> Response:
        return await _change(request, lambda d: work.mark(request, d, unmark=True))

    @app.post("/api/stability/reprocess")
    async def reprocess(request: Request) -> Response:
        return await _change(request, lambda d: work.reprocess(request, d))

    @app.post("/api/model/rerun")
    async def rerun(request: Request) -> Response:
        return await _change(request, lambda d: work.rerun(request, d))

    @app.post("/api/{kind}/action")
    async def action(request: Request, kind: str) -> Response:
        return await _change(request, lambda d: work.decide(request, kind, d))

    @app.post("/api/{kind}/actions")
    async def actions(request: Request, kind: str) -> Response:
        return await _change_raw(request, lambda body: work.decide_many(request, kind, body))


__all__ = ["EMAIL_HEADER", "MONITORS", "TOKEN_HEADER", "Workspace", "create_app"]
