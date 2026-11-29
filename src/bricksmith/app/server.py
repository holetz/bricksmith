"""The monitoring workspace app: FastAPI routes over the monitoring operations, behind the request guards.

The app owns no query. ``ops_for(token)`` returns the monitors of the scope, keyed by kind (``stability``, ``model``),
each implementing :class:`bricksmith.monitor.operations.Operations`; every route calls one of their functions, the
same layer as the CLI verbs, so a write appends exactly the row the matching verb appends. Errors of the operations
are ``400`` with their message, an unknown route or monitor ``404``, anything else ``500`` with no detail.

FastAPI and starlette (the ``app`` extra) are imported inside the functions that build and answer requests, so the
module imports without the extra, as every module of the package must. The module defers no annotation: a route
defined inside :func:`create_app` is annotated with the ``Request`` class itself, which FastAPI reads to inject it.
"""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Guards, Refused
from bricksmith.errors import BricksmithError
from bricksmith.monitor.errors import MonitorError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fastapi import FastAPI, Request
    from fastapi.responses import Response

    from bricksmith.monitor.operations import Operations

TOKEN_HEADER = "x-forwarded-access-token"  # noqa: S105 - the header's name, not a secret
EMAIL_HEADER = "x-forwarded-email"
STATIC = Path(__file__).parent / "static"
MONITORS = ("stability", "model")
_READS = ("status", "series", "alerts", "actions", "runs", "marks")
_SERIES_FILTERS = ("column", "metric", "segment")
#: The optional fields of a decision each monitor's operations accept.
_DECISION_EXTRAS = {"stability": ("resolution", "valid_until"), "model": ("valid_until",)}
_MARK_FIELDS = ("segment", "column", "metric")

type OpsFor = Callable[[str | None], Mapping[str, Operations]]


def _json(payload: object, status: int = 200) -> "Response":
    from fastapi.responses import Response  # noqa: PLC0415 - the app extra, loaded where used

    return Response(json.dumps(payload, default=str), status_code=status, media_type="application/json")


def _answer(work: "Callable[[], object]") -> "Response":
    """Run ``work`` and turn its result or its failure into the JSON reply."""
    try:
        return _json(work())
    except Refused as refused:
        return _json({"error": refused.message}, refused.status)
    except (MonitorError, BricksmithError) as error:
        return _json({"error": error.message}, 400)
    except Exception:  # noqa: BLE001 - nothing of an unexpected failure is shown to the browser
        return _json({"error": "internal error"}, 500)


def _fields(body: bytes) -> dict[str, str]:
    try:
        data: Any = json.loads(body or b"{}")
    except ValueError:
        raise Refused(400, "the body must be a JSON object") from None
    if not isinstance(data, dict):
        raise Refused(400, "the body must be a JSON object")
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _require(data: "Mapping[str, str]", *names: str) -> None:
    missing = [k for k in names if not data.get(k)]
    if missing:
        raise Refused(400, f"missing: {', '.join(missing)}")


class Workspace:
    """Resolve the monitors of a request and run the reads and writes of the routes."""

    def __init__(self, ops_for: "OpsFor", *, job_id: str | None = None, on_behalf_of: bool = False) -> None:
        """Bind the operations factory, the reprocess job and whether the caller's token is required."""
        self.ops_for, self.job_id, self.on_behalf_of = ops_for, job_id, on_behalf_of

    def monitors(self, request: "Request") -> "Mapping[str, Operations]":
        """Return the monitors for the caller (built from their token under on-behalf-of)."""
        token = request.headers.get(TOKEN_HEADER) if self.on_behalf_of else None
        if self.on_behalf_of and not token:
            raise Refused(401, f"missing {TOKEN_HEADER}: open the app through the workspace")
        return self.ops_for(token)

    def monitor(self, request: "Request", kind: str) -> Any:  # noqa: ANN401 - the concrete operations of ``kind``
        """Return the operations of one monitor, or refuse an unknown or unconfigured one with ``404``."""
        found = self.monitors(request).get(kind) if kind in MONITORS else None
        if found is None:
            raise Refused(404, f"monitor not configured: {kind}")
        return found

    def overview(self, request: "Request") -> dict[str, Any]:
        """Return the status rows of every configured monitor."""
        return {"monitors": {kind: ops.status() for kind, ops in self.monitors(request).items()}}

    def read(self, request: "Request", kind: str, name: str) -> dict[str, Any]:
        """Serve one read of one monitor, filtered by the query string."""
        if name not in _READS:
            raise Refused(404, "not found")
        ops, query = self.monitor(request, kind), request.query_params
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
        if name == "marks" and not hasattr(ops, "marks"):
            raise Refused(404, f"{kind} has no marks")
        fn = getattr(ops, name)
        return {name: fn(entity) if entity else fn()}

    def decide(self, request: "Request", kind: str, data: dict[str, str]) -> dict[str, Any]:
        """Append a decision on an alert through the monitor's ``decide``."""
        ops = self.monitor(request, kind)
        data.setdefault("author", request.headers.get(EMAIL_HEADER, ""))
        _require(data, "name", "alert_id", "action", "reason", "author")
        accepted = _DECISION_EXTRAS[kind]
        refused = [k for k in ("resolution", "valid_until") if data.get(k) and k not in accepted]
        if refused:
            raise Refused(400, f"{kind}: {', '.join(refused)} not accepted")
        extra = {k: data[k] for k in accepted if data.get(k)}
        row = ops.decide(
            data["name"], alert_id=data["alert_id"], action=data["action"], reason=data["reason"],
            author=data["author"], **extra,
        )  # fmt: skip
        return {"action": row}

    def mark(self, request: "Request", data: dict[str, str], *, unmark: bool) -> dict[str, Any]:
        """Append a stability mark, or the row that cancels it."""
        ops = self.monitor(request, "stability")
        data.setdefault("author", request.headers.get(EMAIL_HEADER, ""))
        _require(data, "name", "period", "reason", "author", *(() if unmark else ("mark",)))
        keys = (*_MARK_FIELDS, *(() if unmark else ("mark", "valid_until")))
        fields = {k: data[k] for k in keys if data.get(k)}
        row = ops.mark(
            unmark=unmark, dataset=data["name"], period=data["period"], reason=data["reason"], author=data["author"],
            **fields,
        )  # fmt: skip
        return {"mark": row}

    def reprocess(self, request: "Request", data: dict[str, str]) -> dict[str, Any]:
        """Start the reprocess job with the periods to profile again."""
        ops = self.monitor(request, "stability")
        _require(data, "periods")
        job = data.get("job_id") or self.job_id
        if not job:
            raise Refused(400, "no reprocess job is configured (start the app with --job)")
        return {"reprocess": ops.reprocess(job, data["periods"])}


def create_app(
    ops_for: "OpsFor",
    *,
    allowed_hosts: tuple[str, ...],
    job_id: str | None = None,
    on_behalf_of: bool = False,
) -> "FastAPI":
    """Return the app: the page, the JSON API over ``ops_for(token)`` and the guards around both."""
    from fastapi import FastAPI, Request  # noqa: PLC0415 - the app extra, loaded where used
    from fastapi.responses import FileResponse, Response  # noqa: PLC0415
    from fastapi.staticfiles import StaticFiles  # noqa: PLC0415
    from starlette.exceptions import HTTPException  # noqa: PLC0415

    work = Workspace(ops_for, job_id=job_id, on_behalf_of=on_behalf_of)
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
        return _answer(lambda: work.overview(request))

    @app.get("/api/{kind}/{name}")
    def read(request: Request, kind: str, name: str) -> Response:
        return _answer(lambda: work.read(request, kind, name))

    _writes(app, work)
    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")
    return app


async def _change(request: "Request", act: "Callable[[dict[str, str]], object]") -> "Response":
    """Parse the JSON body, then run the write in the thread pool (the operations block on the warehouse)."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415 - the app extra, loaded where used

    try:
        data = _fields(await request.body())
    except Refused as refused:
        return _json({"error": refused.message}, refused.status)
    return await run_in_threadpool(_answer, lambda: act(data))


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

    @app.post("/api/{kind}/action")
    async def action(request: Request, kind: str) -> Response:
        return await _change(request, lambda d: work.decide(request, kind, d))


__all__ = ["EMAIL_HEADER", "MONITORS", "TOKEN_HEADER", "Workspace", "create_app"]
