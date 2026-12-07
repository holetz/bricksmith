"""Run results: states per task and a serializable report."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

REPORT_VERSION = 1
SUCCEEDED = "succeeded"
FAILED = "failed"
BLOCKED = "blocked"
SKIPPED = "skipped"
NOT_RUN = "not-run"
STATES = (SUCCEEDED, FAILED, BLOCKED, SKIPPED, NOT_RUN)


@dataclass(frozen=True)
class TaskResult:
    """The outcome of one plan entry."""

    task_id: str
    state: str
    reason: str = ""
    attempts: int = 0
    error: Mapping[str, str] | None = None
    blocked_by: tuple[str, ...] = ()
    writes: tuple[tuple[str, str], ...] = ()
    seconds: float = 0.0
    stability: tuple[Mapping[str, Any], ...] = ()
    model_monitoring: tuple[Mapping[str, Any], ...] = ()
    feature_engines: tuple[Mapping[str, Any], ...] = ()
    period: str = ""
    spark: Mapping[str, Any] | None = None
    representative: bool = True
    origin: str = ""

    def __post_init__(self) -> None:
        """Round the duration so reports compare equal after a JSON round trip."""
        object.__setattr__(self, "seconds", round(self.seconds, 3))

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; the optional fields (monitoring, ``period``, ``origin``...) only when set."""
        data: dict[str, object] = {
            "attempts": self.attempts,
            "blocked_by": list(self.blocked_by),
            "error": dict(self.error) if self.error else None,
            "reason": self.reason,
            "seconds": self.seconds,
            "state": self.state,
            "task_id": self.task_id,
            "writes": [{"object": o, "operation": p} for o, p in self.writes],
        }
        if self.stability:
            data["stability"] = [dict(s) for s in self.stability]
        if self.model_monitoring:
            data["model_monitoring"] = [dict(m) for m in self.model_monitoring]
        if self.feature_engines:
            data["feature_engines"] = [dict(e) for e in self.feature_engines]
        if self.period:
            data["period"] = self.period
        if self.spark:
            data["spark"] = dict(self.spark)
        if not self.representative:
            data["representative"] = False
        if self.origin:
            data["origin"] = self.origin
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TaskResult:
        """Rebuild a result from :meth:`to_dict` output."""
        return cls(
            task_id=data["task_id"],
            state=data["state"],
            reason=data["reason"],
            attempts=int(data["attempts"]),
            error=dict(data["error"]) if data["error"] else None,
            blocked_by=tuple(data["blocked_by"]),
            writes=tuple((w["object"], w["operation"]) for w in data["writes"]),
            seconds=float(data["seconds"]),
            stability=tuple(dict(s) for s in data.get("stability", ())),
            model_monitoring=tuple(dict(m) for m in data.get("model_monitoring", ())),
            feature_engines=tuple(dict(e) for e in data.get("feature_engines", ())),
            period=str(data.get("period", "")),
            spark=dict(data["spark"]) if data.get("spark") else None,
            representative=bool(data.get("representative", True)),
            origin=str(data.get("origin", "")),
        )


@dataclass(frozen=True)
class RunReport:
    """What a run did, in plan order, tied to the plan fingerprint it executed."""

    plan_fingerprint: str
    dry_run: bool
    concurrency: int
    results: tuple[TaskResult, ...]
    proof: Mapping[str, Any] | None = None

    @property
    def ok(self) -> bool:
        """Tell whether no task failed or was blocked."""
        return not any(r.state in (FAILED, BLOCKED) for r in self.results)

    def ids(self, *states: str) -> tuple[str, ...]:
        """Return the task ids whose state is one of ``states``, in plan order."""
        return tuple(r.task_id for r in self.results if r.state in states)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form, with state counts."""
        data: dict[str, object] = {
            "concurrency": self.concurrency,
            "counts": {s: sum(1 for r in self.results if r.state == s) for s in STATES},
            "dry_run": self.dry_run,
            "ok": self.ok,
            "plan_fingerprint": self.plan_fingerprint,
            "results": [r.to_dict() for r in self.results],
            "version": REPORT_VERSION,
        }
        if self.proof is not None:
            data["proof"] = dict(self.proof)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunReport:
        """Rebuild a report from :meth:`to_dict` output."""
        if data.get("version") != REPORT_VERSION:
            msg = f"unsupported report version {data.get('version')!r}; expected {REPORT_VERSION}"
            raise ValueError(msg)
        return cls(
            plan_fingerprint=data["plan_fingerprint"],
            dry_run=bool(data["dry_run"]),
            concurrency=int(data["concurrency"]),
            results=tuple(TaskResult.from_dict(r) for r in data["results"]),
            proof=data.get("proof"),
        )

    def to_json(self) -> str:
        """Return sorted, indented JSON."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> RunReport:
        """Rebuild a report from :meth:`to_json` output."""
        return cls.from_dict(json.loads(text))
