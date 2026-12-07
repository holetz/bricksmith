"""The proof ladder: a paid load needs a plan proof and a small-slice proof for the same code revision, or a waiver.

The rungs are *plan* (a ``run apply --dry-run`` that validated the selection), *slice* (a real ``run apply --slice``
narrower than everything that succeeded) and the load itself, which is never recorded. A proof is the pair of a rung
and the project's code revision (:func:`bricksmith.storage.provenance.code_revision`); an unknown or ``+dirty``
revision records nothing and satisfies nothing, so a proof always names a commit and a new commit starts again.

A run is *paid* when its environment is not ``free``. :func:`check_ladder` refuses a paid load whose ladder is
incomplete and names the command that records each missing rung; ``waive`` (a reason) lets it proceed and is written
to the ledger, ``<project>/.bricksmith/proofs/ledger.json``, so the waiver is never silent.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from bricksmith.context import DEFAULT_ENVIRONMENT
from bricksmith.errors import UsageError, ValidationError
from bricksmith.storage.provenance import UNKNOWN, code_revision

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.context import ExecutionContext

PLAN: Final = "plan"
SLICE: Final = "slice"
RUNGS: Final = (PLAN, SLICE)
LEDGER_VERSION: Final = 1
#: Where a project's proof ledger lives, relative to the project directory.
DEFAULT_PATH: Final = Path(".bricksmith") / "proofs" / "ledger.json"
_HOW: Final = {
    PLAN: "run apply --dry-run (with the same selection)",
    SLICE: "run apply --slice VALUES (a slice narrower than all)",
}


class ProofLadderError(ValidationError):
    """A paid load was asked for without the proofs of its ladder or a waiver."""

    code = "proof_ladder_incomplete"


@dataclass(frozen=True)
class LadderResult:
    """What the check found: the revision, the rungs proved, the rungs missing and the waiver used, if any."""

    revision: str
    proved: tuple[str, ...]
    missing: tuple[str, ...]
    waiver: str = ""

    @property
    def ok(self) -> bool:
        """Tell whether the load may start: every rung proved or a waiver given."""
        return not self.missing or bool(self.waiver)

    def line(self) -> str:
        """Return the ``proof`` line of a run summary."""
        if self.waiver and self.missing:
            return f"proof      waived ({', '.join(self.missing)} missing at {_short(self.revision)}): {self.waiver}"
        return f"proof      {' + '.join(self.proved)} proved at {_short(self.revision)}"

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form (the run report's ``proof``)."""
        return {
            "missing": list(self.missing),
            "proved": list(self.proved),
            "revision": self.revision,
            "waiver": self.waiver,
        }


def _short(revision: str) -> str:
    return revision[:12] or UNKNOWN


def is_paid(context: ExecutionContext) -> bool:
    """Tell whether a run on ``context`` is paid compute: anything but the free environment."""
    return context.environment != DEFAULT_ENVIRONMENT


def provable(revision: str) -> bool:
    """Tell whether ``revision`` is a clean commit a proof may name."""
    return bool(revision) and revision != UNKNOWN and not revision.endswith("+dirty")


def _read(path: Path) -> list[dict[str, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("entries") if isinstance(data, dict) else None  # pyright: ignore[reportUnknownVariableType]
    if not isinstance(entries, list):
        return []
    return [
        {str(k): str(v) for k, v in e.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        for e in entries  # pyright: ignore[reportUnknownVariableType]
        if isinstance(e, dict)
    ]


def _append(path: Path, entry: Mapping[str, str]) -> None:
    entries = [*_read(path), dict(entry)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"entries": entries, "version": LEDGER_VERSION}, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_proof(project: Path | str, rung: str, *, target: str | None, revision: str | None = None) -> bool:
    """Record ``rung`` for the project's code revision and ``target``; return whether it was recorded.

    Nothing is recorded (``False``) when the revision is unknown or dirty.
    """
    if rung not in RUNGS:
        msg = f"unknown proof rung {rung!r}; expected one of {', '.join(RUNGS)}"
        raise UsageError(msg)
    found = revision if revision is not None else code_revision(str(project))
    if not provable(found):
        return False
    _append(
        Path(project) / DEFAULT_PATH,
        {"at": _now(), "kind": "proof", "revision": found, "rung": rung, "target": target or ""},
    )
    return True


def proved_rungs(project: Path | str, revision: str, target: str | None) -> tuple[str, ...]:
    """Return the rungs recorded for ``revision`` and ``target``, in ladder order."""
    if not provable(revision):
        return ()
    entries = _read(Path(project) / DEFAULT_PATH)
    return tuple(
        rung
        for rung in RUNGS
        if any(
            e.get("kind") == "proof"
            and e.get("rung") == rung
            and e.get("revision") == revision
            and e.get("target", "") == (target or "")
            for e in entries
        )
    )


def check_ladder(
    project: Path | str,
    context: ExecutionContext,
    *,
    sliced: bool = False,
    waive: str | None = None,
    revision: str | None = None,
) -> LadderResult | None:
    """Check the ladder of a paid load; return ``None`` for a free run.

    A real run that carries a slice is itself the slice rung, so it needs only the plan proof. Missing rungs raise
    :class:`ProofLadderError` unless ``waive`` gives a reason, which is then recorded in the ledger.
    """
    if not is_paid(context):
        return None
    if waive is not None and not waive.strip():
        msg = "--waive-proof needs a reason"
        raise UsageError(msg)
    found = revision if revision is not None else code_revision(str(project))
    proved = proved_rungs(project, found, context.bundle_target)
    missing = tuple(r for r in RUNGS if r not in proved and not (r == SLICE and sliced))
    reason = (waive or "").strip()
    result = LadderResult(found, proved, missing, reason if missing else "")
    if missing and not reason:
        steps = "; ".join(f"{r}: {_HOW[r]}" for r in missing)
        msg = (
            f"a paid load needs the proof ladder for this code revision ({_short(found)}); missing {', '.join(missing)}"
            f" -- record it with {steps}, or give --waive-proof REASON"
        )
        if not provable(found):
            msg += " (the working tree is dirty or not a Git commit, so no proof can name it: commit first)"
        raise ProofLadderError(msg)
    if result.waiver:
        _append(
            Path(project) / DEFAULT_PATH,
            {
                "at": _now(),
                "kind": "waiver",
                "missing": ",".join(missing),
                "reason": result.waiver,
                "revision": found,
                "target": context.bundle_target or "",
            },
        )
    return result
