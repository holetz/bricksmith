"""Genie quality gate: ask a declared space's sample questions, check who ran the SQL, and track benchmark runs.

:func:`check_samples` asks every sample question of a :class:`~bricksmith.dab.genie.GenieSpaceSpec` through the Genie
Conversation API and fails each answer that never reaches a successfully executed SQL statement, or whose statement
query history reports as run by someone other than the asking identity. :func:`run_benchmark` starts a benchmark
evaluation of the deployed space, waits for it, stores its per-question assessments as JSON and compares them with the
previous stored run: a question that went from pass to fail is a regression.

Every remote call goes through :class:`GenieQualityPort`; :class:`SdkGenieQuality` adapts a Databricks
``WorkspaceClient`` and is built only by :func:`connect`, so tests use a fake port and nothing here imports the SDK at
module load.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.errors import ConfigError, UsageError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.genie import GenieSpaceSpec

PASS: Final = "pass"  # noqa: S105 - a verdict, not a secret
FAIL: Final = "fail"
REVIEW: Final = "review"
#: Benchmark assessments as the platform reports them, mapped to the gate's verdicts.
VERDICTS: Final = {"GOOD": PASS, "BAD": FAIL, "NEEDS_REVIEW": REVIEW}
DONE: Final = "DONE"
_RUNNING: Final = frozenset({"NOT_STARTED", "RUNNING"})
#: How many times a statement is looked up in query history (which can lag) before it counts as unverified.
IDENTITY_ATTEMPTS: Final = 5
IDENTITY_PAUSE: Final = 3.0
EVAL_PAUSE: Final = 10.0
DEFAULT_TIMEOUT: Final = 1200.0
#: The only mode the public benchmark eval-run API grades; agent mode has no public grading API yet.
CHAT_MODE: Final = "chat"


@dataclass(frozen=True)
class Answer:
    """What one asked question produced: the message status and the SQL statement it executed, if any."""

    status: str
    statement_id: str = ""
    statement_state: str = ""
    error: str = ""


@dataclass(frozen=True)
class RemoteSpace:
    """A deployed space: its id and title."""

    id: str
    title: str


@dataclass(frozen=True)
class EvalRun:
    """The state of one benchmark evaluation run."""

    id: str
    status: str


@dataclass(frozen=True)
class EvalResult:
    """One evaluated benchmark question: the platform's assessment, its reasons and the SQL Genie generated.

    ``status`` is the result's own status: anything but ``DONE`` (``EVALUATION_FAILED`` when Genie could not answer or
    the benchmark SQL could not run) means the question was never assessed. ``manual`` is set when a person replaced the
    automatic assessment.
    """

    question: str
    assessment: str
    status: str = DONE
    reasons: tuple[str, ...] = ()
    sql: str = ""
    manual: bool = False

    @property
    def verdict(self) -> str:
        """``pass``, ``fail`` or ``review``; a question whose result did not finish ``DONE`` fails."""
        if self.status and self.status != DONE:
            return FAIL
        return VERDICTS.get(self.assessment.upper(), REVIEW)

    def to_dict(self) -> dict[str, Any]:
        """Return the stored JSON shape."""
        return {
            "assessment": self.assessment,
            "manual": self.manual,
            "question": self.question,
            "reasons": list(self.reasons),
            "sql": self.sql,
            "status": self.status,
            "verdict": self.verdict,
        }


class GenieQualityPort(Protocol):
    """The remote calls the gate makes."""

    def current_user(self) -> str:
        """Return the user name of the identity the client acts as."""
        ...

    def spaces(self) -> list[RemoteSpace]:
        """List the workspace's spaces."""
        ...

    def ask(self, space_id: str, question: str) -> Answer:
        """Ask ``question`` in a new conversation and wait for the answer."""
        ...

    def executed_as(self, statement_id: str) -> str | None:
        """Return who query history says ran the statement, or ``None`` when it is not there yet."""
        ...

    def start_eval(self, space_id: str) -> str:
        """Start a benchmark evaluation of every benchmark question and return its run id."""
        ...

    def eval_run(self, space_id: str, run_id: str) -> EvalRun:
        """Return the state of a benchmark evaluation run."""
        ...

    def eval_results(self, space_id: str, run_id: str) -> list[EvalResult]:
        """Return the result of every evaluated benchmark question."""
        ...


# -- sample questions ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SampleResult:
    """The verdict on one sample question."""

    question: str
    ok: bool
    reason: str
    statement_id: str = ""
    executed_as: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {
            "executed_as": self.executed_as,
            "ok": self.ok,
            "question": self.question,
            "reason": self.reason,
            "statement_id": self.statement_id,
        }


def _identity(port: GenieQualityPort, statement_id: str, attempts: int, sleep: Callable[[float], None]) -> str | None:
    for attempt in range(attempts):
        found = port.executed_as(statement_id)
        if found:
            return found
        if attempt + 1 < attempts:
            sleep(IDENTITY_PAUSE)
    return None


def check_sample(  # noqa: PLR0911, PLR0913 - one return per verdict; sleep and attempts are injected for tests
    port: GenieQualityPort,
    space_id: str,
    question: str,
    caller: str,
    *,
    attempts: int = IDENTITY_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> SampleResult:
    """Ask one question; it passes when its SQL executed successfully as ``caller``."""
    try:
        answer = port.ask(space_id, question)
    except Exception as error:  # noqa: BLE001 - one failing question is a finding, never a crash of the gate
        return SampleResult(question, ok=False, reason=f"ask failed: {type(error).__name__}: {error}")
    if answer.status != "COMPLETED":
        detail = f": {answer.error}" if answer.error else ""
        return SampleResult(question, ok=False, reason=f"message {answer.status or 'UNKNOWN'}{detail}")
    if not answer.statement_id:
        return SampleResult(question, ok=False, reason="no SQL was executed (the answer has no query)")
    if answer.statement_state != "SUCCEEDED":
        state = answer.statement_state or "UNKNOWN"
        return SampleResult(question, ok=False, reason=f"statement {state}", statement_id=answer.statement_id)
    who = _identity(port, answer.statement_id, attempts, sleep)
    if who is None:
        reason = "identity-unverified: the statement is not in query history"
        return SampleResult(question, ok=False, reason=reason, statement_id=answer.statement_id)
    if who.casefold() != caller.casefold():
        reason = f"ran as {who}, not as the asking identity {caller}"
        return SampleResult(question, ok=False, reason=reason, statement_id=answer.statement_id, executed_as=who)
    return SampleResult(
        question, ok=True, reason="executed as caller", statement_id=answer.statement_id, executed_as=who
    )


def check_samples(
    port: GenieQualityPort,
    space_id: str,
    questions: Sequence[str],
    *,
    attempts: int = IDENTITY_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> list[SampleResult]:
    """Ask every question in order, as the port's current user."""
    caller = port.current_user()
    return [check_sample(port, space_id, q, caller, attempts=attempts, sleep=sleep) for q in questions]


# -- benchmarks ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """One question whose verdict differs from the previous run (``before`` or ``after`` empty: added or removed)."""

    question: str
    before: str
    after: str

    @property
    def regression(self) -> bool:
        """Whether the question went from pass to fail."""
        return self.before == PASS and self.after == FAIL

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {"after": self.after, "before": self.before, "question": self.question, "regression": self.regression}


@dataclass(frozen=True)
class BenchmarkResult:
    """A stored benchmark run and its comparison with the previous one."""

    run_id: str
    status: str
    verdicts: dict[str, str]
    stored: str
    previous: str = ""
    changes: tuple[Change, ...] = ()
    error: str = ""
    results: dict[str, EvalResult] = field(default_factory=dict)

    @property
    def regressions(self) -> tuple[Change, ...]:
        """The pass→fail changes."""
        return tuple(c for c in self.changes if c.regression)

    @property
    def needs_review(self) -> tuple[str, ...]:
        """The questions the platform could not grade (``NEEDS_REVIEW``): never counted as a pass."""
        return tuple(sorted(key for key, verdict in self.verdicts.items() if verdict == REVIEW))

    @property
    def ok(self) -> bool:
        """Whether the run finished and nothing regressed."""
        return self.status == DONE and not self.error and not self.regressions

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        counts = {verdict: sum(1 for v in self.verdicts.values() if v == verdict) for verdict in (PASS, FAIL, REVIEW)}
        return {
            "changes": [c.to_dict() for c in self.changes],
            "counts": counts,
            "error": self.error,
            "needs_review": list(self.needs_review),
            "ok": self.ok,
            "previous": self.previous,
            "regressions": len(self.regressions),
            "results": {key: result.to_dict() for key, result in sorted(self.results.items())},
            "run_id": self.run_id,
            "status": self.status,
            "stored": self.stored,
            "verdicts": dict(sorted(self.verdicts.items())),
        }


def compare(before: dict[str, str], after: dict[str, str]) -> tuple[Change, ...]:
    """Return every question whose verdict changed, was added or was removed, sorted by question."""
    questions = sorted(set(before) | set(after))
    return tuple(
        Change(q, before.get(q, ""), after.get(q, "")) for q in questions if before.get(q, "") != after.get(q, "")
    )


def latest_run(history: Path) -> Path | None:
    """Return the latest stored run in ``history`` that finished ``DONE`` (names sort by time), or ``None``."""
    files = sorted(history.glob("*.json")) if history.is_dir() else []
    for path in reversed(files):
        if json.loads(path.read_text(encoding="utf-8")).get("status", DONE) == DONE:
            return path
    return None


def read_verdicts(path: Path) -> dict[str, str]:
    """Return the per-question verdicts of a stored run."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in dict(data.get("verdicts", {})).items()}


def store_run(history: Path, payload: dict[str, Any], now: datetime) -> Path:
    """Write one run as ``<UTC timestamp>-<run id>.json`` with sorted keys and return its path."""
    history.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(payload["run_id"]))
    path = history / f"{now.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}-{safe}.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def wait_for_run(  # noqa: PLR0913 - the clock and sleep are injected for tests
    port: GenieQualityPort,
    space_id: str,
    run_id: str,
    *,
    timeout: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> EvalRun:
    """Poll the run until it leaves the running states; a run still running after ``timeout`` seconds is returned."""
    deadline = clock() + timeout
    while True:
        run = port.eval_run(space_id, run_id)
        if run.status not in _RUNNING or clock() >= deadline:
            return run
        sleep(min(EVAL_PAUSE, max(0.0, deadline - clock())))


def run_benchmark(  # noqa: PLR0913 - the clock, sleep and time are injected for tests
    port: GenieQualityPort,
    space: tuple[str, str],
    history: Path,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    keys: Mapping[str, str] | None = None,
    revision: str = "",
    target: str = "",
    fingerprint: str = "",
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> BenchmarkResult:
    """Evaluate ``space`` (``(key, id)``), store the run under ``history`` and compare it with the previous run.

    ``keys`` maps a question to its stable key (:func:`bricksmith.dab.genie.benchmark_keys`); verdicts are stored and
    compared by that key, and a question the map does not know keeps its text as key. The stored run also carries each
    question's assessment, reasons and generated SQL, the ``revision`` and ``target`` it was run for, and the graded
    mode (always chat). A non-empty ``fingerprint`` is stored too: the digest of the body the run evaluated.

    A run that does not finish ``DONE`` within ``timeout`` is stored with its status and fails; it is never compared.
    """
    key, space_id = space
    previous = latest_run(history)
    run_id = port.start_eval(space_id)
    run = wait_for_run(port, space_id, run_id, timeout=timeout, clock=clock, sleep=sleep)
    error = ""
    results: dict[str, EvalResult] = {}
    if run.status in _RUNNING:
        error = f"the evaluation was still {run.status} after {timeout:g} s"
    elif run.status != DONE:
        error = f"the evaluation ended {run.status}"
    else:
        names = keys or {}
        results = {
            names.get(result.question, result.question): result for result in port.eval_results(space_id, run_id)
        }
    verdicts = {name: result.verdict for name, result in results.items()}
    payload = {
        "mode": CHAT_MODE,
        "results": {name: result.to_dict() for name, result in sorted(results.items())},
        **({"fingerprint": fingerprint} if fingerprint else {}),
        "revision": revision,
        "run_id": run_id,
        "space": key,
        "space_id": space_id,
        "status": run.status,
        "target": target,
        "verdicts": verdicts,
    }
    stored = store_run(history, payload, now())
    changes = compare(read_verdicts(previous), verdicts) if previous is not None and not error else ()
    return BenchmarkResult(
        run_id=run_id,
        status=run.status,
        verdicts=verdicts,
        stored=str(stored),
        previous=str(previous) if previous is not None else "",
        changes=changes,
        error=error,
        results=results,
    )


# -- space resolution and the report ---------------------------------------------------------------------------------


def resolve_space(port: GenieQualityPort, spec: GenieSpaceSpec, space_id: str | None) -> str:
    """Return ``space_id`` when given, else the id of the one deployed space whose title is the declared title."""
    if space_id:
        return space_id
    found = [space for space in port.spaces() if space.title == spec.title]
    if len(found) == 1:
        return found[0].id
    if not found:
        msg = f"no deployed space is titled {spec.title!r}; deploy it or pass --space-id"
        raise UsageError(msg)
    ids = ", ".join(sorted(space.id for space in found))
    msg = f"{len(found)} deployed spaces are titled {spec.title!r} ({ids}); pass --space-id"
    raise UsageError(msg)


@dataclass
class Report:
    """The whole gate's outcome for one space."""

    space: str
    space_id: str
    samples: list[SampleResult] = field(default_factory=list)
    benchmark: BenchmarkResult | None = None

    @property
    def ok(self) -> bool:
        """Whether every sample passed and the benchmark, when run, finished without a regression."""
        return all(s.ok for s in self.samples) and (self.benchmark is None or self.benchmark.ok)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {
            "benchmark": self.benchmark.to_dict() if self.benchmark else None,
            "ok": self.ok,
            "samples": [s.to_dict() for s in self.samples],
            "space": self.space,
            "space_id": self.space_id,
        }

    def to_text(self) -> str:
        """Return the human-readable report."""
        lines = [f"genie space {self.space} ({self.space_id})"]
        lines += [f"  {'ok  ' if s.ok else 'FAIL'} sample {s.question!r}: {s.reason}" for s in self.samples]
        bench = self.benchmark
        if bench is not None:
            counts = bench.to_dict()["counts"]
            lines.append(
                f"  benchmark run {bench.run_id}: {bench.status}  "
                f"pass={counts[PASS]} fail={counts[FAIL]} review={counts[REVIEW]}  stored {bench.stored}"
            )
            if bench.error:
                lines.append(f"  FAIL benchmark: {bench.error}")
            if not bench.previous and not bench.error:
                lines.append("  no previous run to compare with")
            lines += [f"  review {key!r}: NEEDS_REVIEW, not counted as a pass" for key in bench.needs_review]
            for change in bench.changes:
                mark = "FAIL regression" if change.regression else "note"
                lines.append(
                    f"  {mark} {change.question!r}: {change.before or '(new)'} -> {change.after or '(removed)'}"
                )
        lines.append("ok" if self.ok else "failed")
        return "\n".join(lines)


def find_spec(specs: Sequence[GenieSpaceSpec], key: str) -> GenieSpaceSpec:
    """Return the declared space ``key``."""
    for spec in specs:
        if spec.key == key:
            return spec
    known = ", ".join(spec.key for spec in specs) or "none"
    msg = f"no declared Genie space has key {key!r} (declared: {known})"
    raise UsageError(msg)


def load_space(root: Path | str, key: str) -> GenieSpaceSpec:
    """Load the project's ``[bundle] genie_spaces`` declarations and return the space ``key``."""
    from bricksmith.dab.genie import load_specs  # noqa: PLC0415 - keeps the CLI parser light
    from bricksmith.dab.jobs import Findings  # noqa: PLC0415
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415

    findings = Findings()
    specs = load_specs(root, load_settings(root).genie_spaces, findings)
    if findings.items:
        msg = "; ".join(item.text() for item in findings.items)
        raise ValidationError(msg)
    return find_spec(specs, key)


# -- the SDK adapter -------------------------------------------------------------------------------------------------


def _get(item: Any, name: str, default: Any = None) -> Any:  # noqa: ANN401 - SDK dataclasses, dicts and fakes alike
    value = item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)
    return default if value is None else value


def _text(value: Any) -> str:  # noqa: ANN401 - SDK enums and plain strings alike
    return str(_get(value, "value", value) or "")


def _sdk_query_filter(statement_id: str) -> Any:  # noqa: ANN401 - an SDK QueryFilter
    from bricksmith.clients import import_extra  # noqa: PLC0415 - the SDK is loaded only by the adapter

    return import_extra("databricks.sdk.service.sql", "sdk").QueryFilter(statement_ids=[statement_id])


class SdkGenieQuality:
    """The Databricks SDK behind :class:`GenieQualityPort`."""

    def __init__(self, client: Any, query_filter: Callable[[str], Any] | None = None) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Keep a ``WorkspaceClient`` and the factory of the query-history filter (tests pass fakes for both)."""
        self.client = client
        self.query_filter = query_filter or _sdk_query_filter

    def current_user(self) -> str:
        """Return ``current_user.me().user_name``."""
        return str(_get(self.client.current_user.me(), "user_name", ""))

    def spaces(self) -> list[RemoteSpace]:
        """List every space, following the listing's pages."""
        found: list[RemoteSpace] = []
        token: str | None = None
        while True:
            page = self.client.genie.list_spaces(page_token=token) if token else self.client.genie.list_spaces()
            found += [
                RemoteSpace(str(_get(s, "space_id", "")), str(_get(s, "title", ""))) for s in _get(page, "spaces", [])
            ]
            token = _get(page, "next_page_token")
            if not token:
                return found

    def ask(self, space_id: str, question: str) -> Answer:
        """Start a conversation with ``question``, wait for it and read the state of the statement it executed."""
        message = self.client.genie.start_conversation_and_wait(space_id, question)
        status = _text(_get(message, "status", ""))
        error = _get(message, "error")
        error_text = str(_get(error, "error", "")) if error is not None else ""
        for attachment in _get(message, "attachments", []):
            query = _get(attachment, "query")
            statement_id = str(_get(query, "statement_id", "")) if query is not None else ""
            if not statement_id:
                continue
            result = self.client.genie.get_message_attachment_query_result(
                space_id, _get(message, "conversation_id"), _get(message, "message_id") or _get(message, "id"),
                _get(attachment, "attachment_id"),
            )  # fmt: skip
            response = _get(result, "statement_response")
            state = _text(_get(_get(response, "status", {}), "state", ""))
            return Answer(status, statement_id, state, error_text)
        return Answer(status, error=error_text)

    def executed_as(self, statement_id: str) -> str | None:
        """Look the statement up in query history; ``executed_as_user_name`` wins over ``user_name``."""
        listing = self.client.query_history.list(filter_by=self.query_filter(statement_id))
        for query in _get(listing, "res", []):
            if str(_get(query, "query_id", "")) == statement_id:
                return str(_get(query, "executed_as_user_name", "") or _get(query, "user_name", "")) or None
        return None

    def start_eval(self, space_id: str) -> str:
        """Start an evaluation of every benchmark question."""
        return str(_get(self.client.genie.genie_create_eval_run(space_id), "eval_run_id", ""))

    def eval_run(self, space_id: str, run_id: str) -> EvalRun:
        """Return the run's status."""
        run = self.client.genie.genie_get_eval_run(space_id, run_id)
        return EvalRun(run_id, _text(_get(run, "eval_run_status", "")))

    def eval_results(self, space_id: str, run_id: str) -> list[EvalResult]:
        """Return each result's question, status, assessment, reasons, generated SQL and manual flag."""
        found: list[EvalResult] = []
        token: str | None = None
        while True:
            page = self.client.genie.genie_list_eval_results(space_id, run_id, page_token=token)
            for result in _get(page, "eval_results", []):
                details = self.client.genie.genie_get_eval_result_details(space_id, run_id, _get(result, "result_id"))
                status = _text(_get(result, "status", "")) or _text(_get(details, "eval_run_status", "")) or DONE
                sql = next(
                    (
                        str(_get(entry, "response", ""))
                        for entry in _get(details, "actual_response", [])
                        if _text(_get(entry, "response_type", "")) == "SQL"
                    ),
                    "",
                )
                found.append(
                    EvalResult(
                        question=str(_get(result, "question", "")),
                        assessment=_text(_get(details, "assessment", "")),
                        status=status,
                        reasons=tuple(_text(reason) for reason in _get(details, "assessment_reasons", [])),
                        sql=sql,
                        manual=bool(_get(details, "manual_assessment")),
                    )
                )
            token = _get(page, "next_page_token")
            if not token:
                return found


def connect(context: ExecutionContext) -> GenieQualityPort:
    """Build the SDK adapter for the context's explicit profile or workspace host (never a fallback profile)."""
    if context.profile is None and context.host is None:
        msg = (
            "genie-test needs an explicit Databricks profile or workspace host: pass --profile or select an "
            "environment that sets one"
        )
        raise ConfigError(msg)
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return SdkGenieQuality(Clients(context).workspace())
