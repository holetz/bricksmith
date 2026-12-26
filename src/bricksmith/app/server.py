"""The monitoring workspace app: FastAPI routes over the monitoring operations, behind the request guards.

The app owns no query. ``ops_for(token)`` returns the monitors of the scope, keyed by kind (``stability``, ``model``),
each implementing :class:`bricksmith.monitor.operations.Operations`; every route calls one of their functions, the
same layer as the CLI verbs, so a write appends exactly the row the matching verb appends. Errors of the operations
are ``400`` with their message, an unknown route or monitor ``404``, anything else ``500`` with no detail.

Decisions follow :mod:`bricksmith.app.writeback`: ``ignore`` and ``snooze`` are bounded acceptances, a repeated write
is not appended again, a write over a decision the user did not see is ``409`` with the newer row, a bulk decision
checks every target before the first write, and the alerts read overlays the decisions no run has folded yet.

With a :class:`bricksmith.app.lakebase.Accelerator` (built into ``ops_for`` by the CLI) the serving reads come from
Lakebase; every write of a decision or a mark starts its snapshot sync, and ``/api/lakebase`` reports its counters.

With a :class:`bricksmith.app.cache.ReadCache` the reads of every monitor are served from memory per identity and data
version, after the request's authorization; a write drops exactly the keys it can change. The cached answers carry an
``ETag`` (``304`` on a match) and ``x-cache`` (``hit``, ``stale`` or ``miss``), and ``/api/cache`` reports the counters.
The figures of the overview (``response``, ``behind``) and the queue of every entity (``alerts`` with no name) are read
once per refresh for the whole monitor. When one fails, its answer says why in fixed words, never in the text of the
error. A decision is checked and written while no other decision of this process is on the same entity, so of two people
who decide on one alert the second one gets the ``409``. Two processes can both pass the check, so a write reads the
decisions again after its rows: its answer carries ``others``, the decisions the check could not see and the one that
counts, or ``others_unread`` when that read, or the one of the history before a write over an earlier decision, failed.
No row is taken back, and neither read refuses a write.

A read with a new id in the header :data:`bricksmith.app.cache.READ_AGAIN` drops the caller's cached reads first, once
per id: the portal's screens send it when a person asks to read again.

FastAPI and starlette (the ``app`` extra) are imported inside the functions that build and answer requests, so the
module imports without the extra, as every module of the package must. The module defers no annotation: a route
defined inside :func:`create_app` is annotated with the ``Request`` class itself, which FastAPI reads to inject it.
"""

import hashlib
import json
import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.access import Access, Identity, audit, permission_denied, require
from bricksmith.app.cache import READ_AGAIN, Key, Presses, ReadCache
from bricksmith.app.guards import Guards, Refused
from bricksmith.app.settings import SettingsDesk, register
from bricksmith.app.writeback import MARK_CONTENT, Conflict, Policy, Stopped, check, others, overlay, translate
from bricksmith.errors import BricksmithError, PlatformAuthError, PlatformError
from bricksmith.failures import trail
from bricksmith.monitor.actions import RESOLUTIONS, action_row, latest_actions
from bricksmith.monitor.errors import MonitorError, StatementError
from bricksmith.monitor.operations import read_failure
from bricksmith.monitor.stability.marks import selector_of
from bricksmith.sdk_log import mask_sdk_log

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from fastapi import FastAPI, Request
    from fastapi.responses import Response

    from bricksmith.app.lakebase import Accelerator
    from bricksmith.app.settings import SettingsFor
    from bricksmith.monitor.operations import Operations

LOG = logging.getLogger("bricksmith.app")
TOKEN_HEADER = "x-forwarded-access-token"  # noqa: S105 - the header's name, not a secret
EMAIL_HEADER = "x-forwarded-email"
STATIC = Path(__file__).parent / "static"
MONITORS = ("stability", "model")
_READS = ("status", "series", "alerts", "actions", "runs", "marks", "replay", "response", "behind")
#: The reads of a whole monitor that the overview adds, each in the words of its failure.
_WHOLE = {"response": "the response time", "behind": "the periods behind schedule", "alerts": "the alerts"}
_SERIES_FILTERS = ("column", "metric", "segment")
#: The optional fields of a decision each monitor's operations accept.
_DECISION_EXTRAS = {"stability": ("resolution", "valid_until"), "model": ("valid_until",)}
_MARK_FIELDS = ("segment", "column", "metric")
#: The column naming the monitored entity, and the typed resolutions of a closure, per monitor.
_ENTITY = {"stability": "dataset", "model": "model"}
_RESOLUTIONS = {"stability": RESOLUTIONS, "model": ()}
#: The reads a decision and a mark can change, which a write drops (with the overview, which holds the status rows).
_DECISION_READS = ("alerts", "actions", "status", "response")
_MARK_READS = ("marks", "series", "status")
#: How many targets one bulk decision may carry.
MAX_BULK = 200

type OpsFor = Callable[[str | None], Mapping[str, Operations]]


def _json(payload: object, status: int = 200) -> "Response":
    from fastapi.responses import Response  # noqa: PLC0415 - the app extra, loaded where used

    return Response(json.dumps(payload, default=str), status_code=status, media_type="application/json")


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _failure(error: BricksmithError) -> tuple[int, str]:
    """Return the status and the words of a failure: the package's own text, but never the workspace's."""
    if permission_denied(error.message):
        return 403, "access denied by the workspace grants"
    if isinstance(error, (StatementError, PlatformError, PlatformAuthError)):
        return 400, read_failure(error)
    return 400, error.message


def _answer(request: "Request", work: "Callable[[], object]") -> "Response":
    """Run ``work`` and turn its result or its failure into the JSON reply; audit writes and every refusal."""
    try:
        reply = _json(work())
    except Conflict as conflict:
        reply = _json({"error": conflict.message, "newer": conflict.newer}, conflict.status)
    except Stopped as stopped:
        reply = _json({"error": stopped.message, **stopped.more}, stopped.status)
    except Refused as refused:
        reply = _json({"error": refused.message}, refused.status)
    except (MonitorError, BricksmithError) as error:
        status, said = _failure(error)
        reply = _json({"error": said}, status)
    except Exception as error:  # noqa: BLE001 - nothing of an unexpected failure is shown to the browser
        LOG.warning("%s failed: %s", request.url.path, trail(error))
        reply = _json({"error": "internal error"}, 500)
    if request.method == "POST" or reply.status_code >= 400:  # noqa: PLR2004 - the first error status
        audit(getattr(request.state, "identity", None), f"{request.method} {request.url.path}", str(reply.status_code))
    return reply


def _conditional(request: "Request", reply: "Response", work: "Workspace") -> "Response":
    """Add ``ETag`` and ``x-cache`` to a cached read and answer ``304`` when the client already holds that body.

    Only with a cache on, and only a ``200``: the tag is a hash of the body, so it says nothing the body does not. The
    guards' ``Cache-Control: no-store`` stays on every response: a browser keeps no copy, a client that does (and the
    app's own page, by conditional request) saves the transfer.
    """
    if work.cache is None or reply.status_code != 200:  # noqa: PLR2004 - HTTP OK
        return reply
    from fastapi.responses import Response  # noqa: PLC0415 - the app extra, loaded where used

    tag = f'W/"{hashlib.sha256(bytes(reply.body)).hexdigest()[:20]}"'
    headers = {"etag": tag, "x-cache": getattr(request.state, "cache", "miss")}
    wanted = [t.strip() for t in request.headers.get("if-none-match", "").split(",")]
    if tag in wanted or "*" in wanted:
        return Response(status_code=304, headers=headers)
    reply.headers.update(headers)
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


def _version(ops: object) -> str:
    """Return the data version of one monitor, or empty when its operations offer no probe (cached by age only)."""
    probe = getattr(ops, "version", None)
    return str(probe()) if callable(probe) else ""


def _latest_decisions(ops: Any, name: str | None) -> list[dict[str, Any]]:  # noqa: ANN401 - operations
    """Return the latest decision per alert, read as such when the operations can: a cut history could miss one."""
    read = getattr(ops, "latest_decisions", None)
    return ops.actions(name) if read is None else read(name)


@dataclass
class _Checked:
    """What the checks of one request read, per dataset or model."""

    #: The latest decision of each alert.
    latest: dict[str, dict] = field(default_factory=dict)
    #: The history, read when a write is over an earlier decision: what was already stored then.
    there: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: Why that history could not be read, in fixed words.
    unread: dict[str, str] = field(default_factory=dict)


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
        cache: ReadCache | None = None,
        lakebase: "Accelerator | None" = None,
    ) -> None:
        """Bind the operations factory, job, on-behalf-of mode, access rules, window, clock, cache and Lakebase."""
        self.ops_for, self.job_id, self.on_behalf_of = ops_for, job_id, on_behalf_of
        self.access = access or Access()
        self.policy, self.clock, self.cache, self.lakebase = policy or Policy(), clock, cache, lakebase
        self._presses = Presses()
        self._turns: dict[tuple[str, str], threading.Lock] = {}
        self._guard = threading.Lock()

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
        if not hasattr(request.state, "monitors"):  # one build per request: the probe and the read share it
            request.state.monitors = self.ops_for(token)
        return request.state.monitors, who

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
        if self.cache is None:
            return self._overview(self.monitors(request)[0])
        who = self._reader(request)
        key = Key(who.email, "*", "overview")

        def probe() -> tuple[str, ...]:
            return tuple(_version(ops) for ops in self.monitors(request)[0].values())

        return self._cached(request, key, probe, lambda: self._overview(self.monitors(request)[0]))

    @staticmethod
    def _overview(monitors: "Mapping[str, Operations]") -> dict[str, Any]:
        return {"monitors": {kind: ops.status() for kind, ops in monitors.items()}}

    def _reader(self, request: "Request") -> Identity:
        """Authorize a cached read and return its caller, whose cached reads a new "Read again" drops first."""
        who, _token = self.caller(request, "viewer")
        self.read_again(who.email, request.headers.get(READ_AGAIN, ""))
        return who

    def read_again(self, identity: str, mark: str) -> None:
        """Drop the cached reads of ``identity``, once per press ``mark``; other callers keep theirs.

        The portal calls it too, when the press arrives on a read of its own: whichever arrives first drops, so what
        the press has just read is not thrown away.
        """
        cache = self.cache
        if cache is None:
            return
        self._presses.once(
            identity, mark, lambda: cache.invalidate(lambda key: key.identity == identity, monitors=("*", *MONITORS))
        )

    def _cached(self, request: "Request", key: Key, probe: "Callable[[], Any]", compute: "Callable[[], Any]") -> Any:  # noqa: ANN401
        """Answer through the cache and note on the request how it was served."""
        assert self.cache is not None  # noqa: S101 - callers check; narrows the type for the checker
        value, how = self.cache.get(key, probe, compute)
        request.state.cache = how
        return value

    def read(self, request: "Request", kind: str, name: str) -> dict[str, Any]:
        """Serve one read of one monitor, filtered by the query string (from the cache when one is on)."""
        if name not in _READS:
            raise Refused(404, "not found")
        query = dict(request.query_params)
        if name not in _WHOLE or query.get("name"):
            return self._served(request, kind, name, query)
        try:
            return self._served(request, kind, name, query)
        except Refused:
            raise
        except Exception as error:  # noqa: BLE001 - whatever failed, its text stays out of the answer
            status = 403 if permission_denied(str(error)) else 502
            raise Refused(status, f"{_WHOLE[name]} could not be read: {read_failure(error)}") from None

    def _served(self, request: "Request", kind: str, name: str, query: dict[str, str]) -> dict[str, Any]:
        """Answer one read from the cache when one is on, else from the operations."""
        if self.cache is None:
            return self._read(self.monitor(request, kind)[0], kind, name, query)
        who = self._reader(request)
        key = Key(who.email, kind, name, query.get("name") or "", tuple(sorted(query.items())))

        def probe() -> str:
            return _version(self.monitor(request, kind)[0])

        return self._cached(request, key, probe, lambda: self._read(self.monitor(request, kind)[0], kind, name, query))

    def _read(self, ops: Any, kind: str, name: str, query: "Mapping[str, str]") -> dict[str, Any]:  # noqa: ANN401 - operations
        entity = query.get("name") or None
        if name == "status":
            return {name: ops.status()}
        if name == "series":
            filters = {k: query[k] for k in _SERIES_FILTERS if query.get(k)}
            if getattr(ops, "read_series", None) is None:
                raise Refused(501, f"the {kind} operations of this app have no read_series, so the series is not read")
            found = ops.read_series(entity or "", **filters)
            return {name: found.points, "cut": found.cut}
        if name == "runs":
            limit = query.get("limit", "20")
            if not limit.isdigit():
                raise Refused(400, "limit must be a number")
            return {name: ops.runs(entity, limit=int(limit))}
        if name == "alerts":
            runs = ops.latest_finished(entity)
            alerts = overlay(ops.alerts(entity), _latest_decisions(ops, entity), runs, _ENTITY[kind], self.clock())
            return {name: alerts}
        return self._optional(ops, kind, name, query)

    def _optional(self, ops: Any, kind: str, name: str, query: "Mapping[str, str]") -> dict[str, Any]:  # noqa: ANN401 - operations
        """Serve a read that not every monitor has, or that says what a limit left out when the operations can tell."""
        entity = query.get("name") or None
        named = (entity,) if entity else ()
        if name == "marks":
            return self._marks(ops, kind, named)
        if name == "actions":
            if not hasattr(ops, "read_actions"):
                return {name: ops.actions(*named)}
            read = ops.read_actions(*named)
            return {name: read.points, "cut": read.cut}
        if not hasattr(ops, name):
            raise Refused(404, f"{kind} has no {name}")
        if name == "replay":
            as_of = query.get("as_of") or ""
            if not hasattr(ops, "read_replay"):
                return {name: ops.replay(entity or "", as_of=as_of)}
            replayed = ops.read_replay(entity or "", as_of=as_of)
            return {name: replayed.alerts, "cut": replayed.cut}
        return {name: getattr(ops, name)().payload()}

    @staticmethod
    def _marks(ops: Any, kind: str, named: tuple[str, ...]) -> dict[str, Any]:  # noqa: ANN401 - operations
        """Serve the marks in force; ``cut`` is there only when the operations can tell what a limit left out."""
        if not hasattr(ops, "marks"):
            raise Refused(404, f"{kind} has no marks")
        if getattr(ops, "read_marks", None) is None:
            return {"marks": ops.marks(*named)}
        found = ops.read_marks(*named)
        return {"marks": found.points, "cut": found.cut}

    def touched(self, kind: str, names: "Iterable[str]", reads: tuple[str, ...]) -> None:
        """Start the Lakebase sync; drop the cached reads a write of ``kind`` on ``names`` can change (any identity)."""
        if self.lakebase is not None:
            self.lakebase.after_write()
        if self.cache is None:
            return
        entities = set(names)

        def match(key: Key) -> bool:
            if key.read == "overview":
                return True
            same = key.monitor == kind and key.read in reads
            return same and (key.read == "status" or not key.entity or key.entity in entities)

        self.cache.invalidate(match, monitors=(kind, "*"))

    def cache_payload(self, request: "Request") -> dict[str, Any]:
        """Return the cache counters (``enabled: false`` when no cache is on)."""
        self.caller(request, "viewer")
        return {"cache": {"enabled": False} if self.cache is None else {"enabled": True, **self.cache.snapshot()}}

    def lakebase_payload(self, request: "Request") -> dict[str, Any]:
        """Return the Lakebase accelerator's store and counters (``enabled: false`` when it is off)."""
        self.caller(request, "viewer")
        return {"lakebase": {"enabled": False} if self.lakebase is None else self.lakebase.snapshot()}

    def _decision(self, kind: str, data: dict[str, str]) -> dict[str, str]:
        """Return the decision's stored fields: translated, complete and with only the monitor's extras."""
        data = translate(data, self.policy, self.clock())
        _require(data, "action", "reason", "author")
        accepted = _DECISION_EXTRAS[kind]
        refused = [k for k in ("resolution", "valid_until") if data.get(k) and k not in accepted]
        if refused:
            raise Refused(400, f"{kind}: {', '.join(refused)} not accepted")
        return data

    def _latest(self, ops: Any, kind: str, name: str, checked: _Checked) -> dict:  # noqa: ANN401 - operations
        """Return the latest decision per alert of the entity ``name`` (read once per entity and request)."""
        if name not in checked.latest:
            checked.latest[name] = latest_actions(_latest_decisions(ops, name), name, _ENTITY[kind])
        return checked.latest[name]

    def _prepare(
        self,
        ops: Any,  # noqa: ANN401 - operations
        kind: str,
        target: dict[str, str],
        decision: dict[str, str],
        checked: _Checked,
    ) -> bool:
        """Validate one decision on one alert as its row would be built; return whether it repeats the latest one.

        A write over an earlier decision also keeps in ``checked`` the history of its entity (read once per entity and
        request), so :meth:`_others` does not tell a decision that was already stored as one made at the same time.
        That read never refuses the write: when it fails, ``checked`` keeps why.
        """
        _require(target, "name", "alert_id")
        extra = {k: decision[k] for k in _DECISION_EXTRAS[kind] if decision.get(k)}
        row = action_row(
            entity=_ENTITY[kind], name=target["name"], alert_id=target["alert_id"], action=decision["action"],
            reason=decision["reason"], author=decision["author"], created_at=self.clock(),
            resolutions=_RESOLUTIONS[kind], **extra,
        )  # fmt: skip
        latest = self._latest(ops, kind, target["name"], checked).get(target["alert_id"])
        repeat = check(latest, row, target.get("seen"))
        name = target["name"]
        if latest is not None and not repeat and name not in checked.there and name not in checked.unread:
            try:
                checked.there[name] = ops.actions(name)
            except Exception as error:  # noqa: BLE001 - whatever failed may quote a setting: its class is said
                checked.unread[name] = read_failure(error)
        return repeat

    def _write(self, ops: Any, target: dict[str, str], decision: dict[str, str], kind: str) -> dict[str, Any]:  # noqa: ANN401
        extra = {k: decision[k] for k in _DECISION_EXTRAS[kind] if decision.get(k)}
        return ops.decide(
            target["name"], alert_id=target["alert_id"], action=decision["action"], reason=decision["reason"],
            author=decision["author"], **extra,
        )  # fmt: skip

    @contextmanager
    def _turn(self, kind: str, names: "Iterable[str]") -> "Iterator[None]":
        """Hold the decisions of the named entities, one at a time in this process, in one order for every caller.

        Checking what the person saw and appending the row are two statements: without the turn, two people who decide
        at once both pass the check.
        """
        with self._guard:
            turns = [self._turns.setdefault((kind, name), threading.Lock()) for name in sorted(set(names))]
        held: list[threading.Lock] = []
        try:
            for turn in turns:
                turn.acquire()
                held.append(turn)
            yield
        finally:
            for turn in reversed(held):
                turn.release()

    def decide(self, request: "Request", kind: str, data: dict[str, str]) -> dict[str, Any]:
        """Append a decision on an alert through the monitor's ``decide``, unless it repeats the latest one."""
        ops, who = self.monitor(request, kind, "operator")
        data["author"] = who.email  # never the form's: the forwarded identity signs every row
        _require(data, "name", "alert_id", "action", "reason", "author")
        decision = self._decision(kind, data)
        target = {k: data[k] for k in ("name", "alert_id", "seen") if k in data}
        checked = _Checked()
        with self._turn(kind, [target["name"]]):
            if self._prepare(ops, kind, target, decision, checked):
                return {"action": checked.latest[target["name"]][target["alert_id"]], "duplicate": True}
            row = self._write(ops, target, decision, kind)
            told = self._others(ops, kind, [row], checked)
        self.touched(kind, [target["name"]], _DECISION_READS)
        return {"action": row, **told}

    @staticmethod
    def _others(ops: Any, kind: str, written: list[dict[str, Any]], checked: _Checked) -> dict[str, Any]:  # noqa: ANN401
        """Return what the answer of a write adds: the decisions on its alerts that its check did not see.

        One statement per dataset or model. The rows are already written, so a failed read is said in the answer and
        never turns it into a refusal. Where the history could not be read before the write, the answer says so too, and
        no stored row the fold ranks before the seen decision is told: it may have been there already.
        """
        entity = _ENTITY[kind]
        found: list[dict[str, Any]] = []
        unread = ""
        for name in dict.fromkeys(str(row[entity]) for row in written):
            try:
                stored = ops.actions(name)
            except Exception as error:  # noqa: BLE001 - whatever failed, the rows of the person are in the table
                unread = read_failure(error)
                continue
            mine = [row for row in written if row[entity] == name]
            there = checked.there.get(name, ())
            if name in checked.unread:
                unread, there = checked.unread[name], stored
            found += [
                o
                for row in mine
                if (o := others(stored, row, checked.latest[name].get(row["alert_id"]), entity, there))
            ]
        return ({"others": found} if found else {}) | ({"others_unread": unread} if unread else {})

    def decide_many(self, request: "Request", kind: str, body: bytes) -> dict[str, Any]:
        """Apply one decision to many alerts: every target is checked before the first row is appended."""
        ops, who = self.monitor(request, kind, "operator")
        fields, targets = _targets(body)
        fields["author"] = who.email  # never the form's: the forwarded identity signs every row
        decision = self._decision(kind, fields)
        with self._turn(kind, [t.get("name", "") for t in targets]):
            rows, repeats, told = self._write_all(ops, kind, targets, decision)
        self.touched(kind, [t["name"] for t in targets], _DECISION_READS)
        return {"actions": rows, "duplicates": repeats, **told}

    def _write_all(
        self,
        ops: Any,  # noqa: ANN401 - operations
        kind: str,
        targets: list[dict[str, str]],
        decision: dict[str, str],
    ) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
        """Check every target, then append one row for each.

        Return the rows, how many targets repeated theirs, and what :meth:`_others` adds to the answer.
        """
        checked = _Checked()
        repeats: list[bool] = []
        for number, target in enumerate(targets, start=1):
            try:
                repeats.append(self._prepare(ops, kind, target, decision, checked))
            except Conflict as conflict:
                conflict.message = f"target {number} ({target.get('alert_id')}): {conflict.message}"
                raise
            except (Refused, MonitorError) as error:
                said = _failure(error)[1] if isinstance(error, MonitorError) else error.message
                raise Refused(400, f"target {number} ({target.get('alert_id', '?')}): {said}") from None
        rows: list[dict[str, Any]] = []
        fresh = [t for t, again in zip(targets, repeats, strict=True) if not again]
        for target in fresh:
            try:
                rows.append(self._write(ops, target, decision, kind))
            except Exception as error:
                if not rows:
                    raise
                self.touched(kind, [t["name"] for t in targets], _DECISION_READS)  # what was written shows at once
                msg = f"{len(rows)} of {len(fresh)} decisions were written, then one failed: {read_failure(error)}"
                raise Stopped(msg, self._others(ops, kind, rows, checked)) from None
        return rows, sum(repeats), self._others(ops, kind, rows, checked)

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
        self.touched("stability", [data["name"]], _MARK_READS)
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
    cache: ReadCache | None = None,
    settings_for: "SettingsFor | None" = None,
    lakebase: "Accelerator | None" = None,
) -> "FastAPI":
    """Return the app: the page, the JSON API over ``ops_for(token)`` and the guards around both.

    ``settings_for(token)`` returns the settings table the parameters routes read and append to (none: ``404``);
    ``lakebase`` is the accelerator ``ops_for`` reads through, whose sync the writes start.
    """
    from fastapi import FastAPI, Request  # noqa: PLC0415 - the app extra, loaded where used
    from fastapi.responses import FileResponse, Response  # noqa: PLC0415
    from fastapi.staticfiles import StaticFiles  # noqa: PLC0415
    from starlette.exceptions import HTTPException  # noqa: PLC0415

    mask_sdk_log()
    work = Workspace(
        ops_for, job_id=job_id, on_behalf_of=on_behalf_of, access=access, policy=policy, clock=clock, cache=cache,
        lakebase=lakebase,
    )  # fmt: skip
    app = FastAPI(title="Monitoring workspace", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.workspace = work
    app.add_middleware(Guards, allowed_hosts=allowed_hosts)

    @app.exception_handler(HTTPException)
    async def not_found(_request: Request, error: HTTPException) -> Response:
        return _json({"error": str(error.detail).lower()}, error.status_code)

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")

    register_routes(app, work, settings_for)
    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")
    return app


def register_routes(
    app: "FastAPI", work: Workspace, settings_for: "SettingsFor | None" = None, prefix: str = "/api"
) -> None:
    """Add the monitoring API (reads, writes and the settings routes) to ``app`` under ``prefix``.

    The standalone app serves it at ``/api``; the portal mounts a sub-application carrying it at an empty prefix under
    ``/api/monitoring``. Authorization, audit and the guards belong to the app that serves the routes.
    """
    from fastapi import Request  # noqa: PLC0415 - the app extra, loaded where used
    from fastapi.responses import Response  # noqa: PLC0415

    @app.get(f"{prefix}/overview")
    def overview(request: Request) -> Response:
        return _conditional(request, _answer(request, lambda: work.overview(request)), work)

    @app.get(f"{prefix}/cache")
    def cache_read(request: Request) -> Response:
        return _answer(request, lambda: work.cache_payload(request))

    @app.get(f"{prefix}/lakebase")
    def lakebase_read(request: Request) -> Response:
        return _answer(request, lambda: work.lakebase_payload(request))

    @app.get(f"{prefix}/policy")
    def policy_read(request: Request) -> Response:
        return _answer(request, lambda: work.policy_payload(request))

    @app.get(f"{prefix}/{{kind}}/{{name}}")
    def read(request: Request, kind: str, name: str) -> Response:
        return _conditional(request, _answer(request, lambda: work.read(request, kind, name)), work)

    _writes(app, work, prefix)
    register(app, SettingsDesk(work, settings_for), _answer, _change, prefix)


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


def _writes(app: "FastAPI", work: Workspace, prefix: str = "/api") -> None:
    """Register the write routes."""
    from fastapi import Request  # noqa: PLC0415 - the app extra; the routes' annotation, read by FastAPI
    from fastapi.responses import Response  # noqa: PLC0415

    @app.post(f"{prefix}/stability/mark")
    async def mark(request: Request) -> Response:
        return await _change(request, lambda d: work.mark(request, d, unmark=False))

    @app.post(f"{prefix}/stability/unmark")
    async def unmark(request: Request) -> Response:
        return await _change(request, lambda d: work.mark(request, d, unmark=True))

    @app.post(f"{prefix}/stability/reprocess")
    async def reprocess(request: Request) -> Response:
        return await _change(request, lambda d: work.reprocess(request, d))

    @app.post(f"{prefix}/model/rerun")
    async def rerun(request: Request) -> Response:
        return await _change(request, lambda d: work.rerun(request, d))

    @app.post(f"{prefix}/{{kind}}/action")
    async def action(request: Request, kind: str) -> Response:
        return await _change(request, lambda d: work.decide(request, kind, d))

    @app.post(f"{prefix}/{{kind}}/actions")
    async def actions(request: Request, kind: str) -> Response:
        return await _change_raw(request, lambda body: work.decide_many(request, kind, body))


__all__ = ["EMAIL_HEADER", "MONITORS", "TOKEN_HEADER", "Workspace", "create_app", "register_routes"]
