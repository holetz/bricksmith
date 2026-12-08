"""Rehearse a Genie space: benchmark a candidate in a throwaway space and compare it with the published one.

The published space is what users ask; changing it to find out whether the change is good is the wrong order.
:func:`plan_rehearsal` says, without any remote call, which space would be created or adopted and which published
space it is compared with. :func:`rehearse` makes the calls: it creates the rehearsal space (or adopts the one that
already carries the rehearsal title, updating it to the candidate body), benchmarks it, benchmarks the published
space, and compares verdicts by stable benchmark key. A candidate that fails where the published space passes is a
regression. The published space is never changed; the rehearsal space is trashed afterwards unless ``keep``.

Every remote call goes through :class:`RehearsalPort`, which extends the quality port, so tests use a fake.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.dab.genie_promotion import fingerprint
from bricksmith.dab.genie_quality import (
    DONE,
    FAIL,
    PASS,
    BenchmarkResult,
    Change,
    GenieQualityPort,
    SdkGenieQuality,
    compare,
    run_benchmark,
)
from bricksmith.errors import ConfigError, UsageError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.model import GenieSpaceResource

_LABEL_CHARS: Final = re.compile(r"[^A-Za-z0-9_.-]+")
MAX_LABEL: Final = 40


class RehearsalPort(GenieQualityPort, Protocol):
    """The quality port plus the writes a rehearsal space needs."""

    def create(self, space: GenieSpaceResource, title: str, warehouse_id: str) -> str:
        """Create a space with the candidate body under ``title`` and return its id."""
        ...

    def update(self, space_id: str, space: GenieSpaceResource, title: str, warehouse_id: str) -> None:
        """Replace the body of an existing space with the candidate."""
        ...

    def trash(self, space_id: str) -> None:
        """Move a space to the trash."""
        ...

    def benchmark_ids(self, space_id: str) -> dict[str, str]:
        """Return question text -> the space's own benchmark id, read from its serialized body."""
        ...


def sanitize_label(label: str) -> str:
    """Return ``label`` reduced to letters, digits and ``_.-`` (at most 40 characters)."""
    cleaned = _LABEL_CHARS.sub("-", label).strip("-")[:MAX_LABEL].strip("-")
    if not cleaned:
        msg = f"rehearsal label {label!r} has no usable characters"
        raise UsageError(msg)
    return cleaned


def rehearsal_title(title: str, label: str) -> str:
    """Return the title that identifies the rehearsal space of ``title`` for ``label``."""
    return f"{title} [rehearsal: {sanitize_label(label)}]"


@dataclass(frozen=True)
class RehearsalPlan:
    """What a rehearsal would do, decided from the remote listing alone."""

    space: str
    title: str
    published_title: str
    action: str  # "create" or "adopt"
    rehearsal_id: str = ""
    published_id: str = ""
    problems: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Whether nothing blocks running the rehearsal."""
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {
            "action": self.action,
            "problems": list(self.problems),
            "published_id": self.published_id,
            "published_title": self.published_title,
            "rehearsal_id": self.rehearsal_id,
            "space": self.space,
            "title": self.title,
        }

    def to_text(self) -> str:
        """Return the human-readable preview."""
        found = f" ({self.rehearsal_id})" if self.rehearsal_id else ""
        base = f"published {self.published_id}" if self.published_id else "no published space to compare with"
        lines = [f"rehearsal {self.space}: would {self.action} {self.title!r}{found}; {base}"]
        lines += [f"  PROBLEM {problem}" for problem in self.problems]
        return "\n".join(lines)


def _only(matches: list[str], what: str, problems: list[str]) -> str:
    if len(matches) > 1:
        problems.append(f"{len(matches)} spaces are titled {what} ({', '.join(sorted(matches))}); remove the extras")
        return ""
    return matches[0] if matches else ""


def plan_rehearsal(space: GenieSpaceResource, label: str, remote: list[tuple[str, str]]) -> RehearsalPlan:
    """Decide create or adopt for ``space``'s rehearsal from ``remote`` ``(id, title)``; no call is made.

    An existing space with the rehearsal title is adopted, never duplicated. Several of either kind is a problem.
    """
    title = rehearsal_title(space.title, label)
    problems: list[str] = []
    rehearsal = _only([sid for sid, name in remote if name == title], repr(title), problems)
    published = _only([sid for sid, name in remote if name == space.title], repr(space.title), problems)
    return RehearsalPlan(
        space=space.key,
        title=title,
        published_title=space.title,
        action="adopt" if rehearsal else "create",
        rehearsal_id=rehearsal,
        published_id=published,
        problems=tuple(problems),
    )


@dataclass(frozen=True)
class Comparison:
    """The candidate's verdicts against the published space's, by stable benchmark key."""

    changes: tuple[Change, ...]
    baseline: bool

    @property
    def regressions(self) -> tuple[Change, ...]:
        """The questions that passed in the published space and fail in the candidate."""
        return tuple(change for change in self.changes if change.regression)

    @property
    def unmatched(self) -> tuple[str, ...]:
        """The keys present in only one run: a benchmark added, removed or reworded without a stable id."""
        return tuple(change.question for change in self.changes if not change.before or not change.after)


def compare_candidate(published: Mapping[str, str] | None, candidate: Mapping[str, str]) -> Comparison:
    """Compare ``candidate`` verdicts with the ``published`` ones (``None``: there is nothing to compare with)."""
    if published is None:
        return Comparison((), baseline=False)
    return Comparison(compare(dict(published), dict(candidate)), baseline=True)


@dataclass
class RehearsalReport:
    """The outcome of one rehearsal."""

    plan: RehearsalPlan
    rehearsal_id: str = ""
    candidate: BenchmarkResult | None = None
    published: BenchmarkResult | None = None
    comparison: Comparison = field(default_factory=lambda: Comparison((), baseline=False))
    trashed: bool = False
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Whether the candidate ran to the end and regressed nothing the published space passes."""
        done = self.candidate is not None and self.candidate.status == DONE and not self.candidate.error
        published_ok = self.published is None or (self.published.status == DONE and not self.published.error)
        return done and published_ok and not self.errors and not self.comparison.regressions

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {
            "baseline": self.comparison.baseline,
            "candidate": self.candidate.to_dict() if self.candidate else None,
            "changes": [change.to_dict() for change in self.comparison.changes],
            "errors": list(self.errors),
            "notes": list(self.notes),
            "ok": self.ok,
            "plan": self.plan.to_dict(),
            "published": self.published.to_dict() if self.published else None,
            "regressions": len(self.comparison.regressions),
            "rehearsal_id": self.rehearsal_id,
            "trashed": self.trashed,
            "unmatched": list(self.comparison.unmatched),
        }

    def to_text(self) -> str:
        """Return the human-readable report."""
        lines = [self.plan.to_text()]
        if self.rehearsal_id:
            lines.append(f"  rehearsal space {self.rehearsal_id}{' (trashed)' if self.trashed else ' (kept)'}")
        lines += [f"  FAIL {error}" for error in self.errors]
        lines += [f"  note {note}" for note in self.notes]
        if self.candidate is not None and self.candidate.verdicts:
            counts = self.candidate.to_dict()["counts"]
            lines.append(f"  candidate benchmark: pass={counts[PASS]} fail={counts[FAIL]} review={counts['review']}")
        if self.published is None and self.candidate is not None:
            lines.append("  no published space: nothing to compare with")
        for change in self.comparison.changes:
            mark = "FAIL regression" if change.regression else "note"
            before, after = change.before or "(new)", change.after or "(removed)"
            lines.append(f"  {mark} {change.question!r}: published {before} -> candidate {after}")
        lines += [
            f"  finding unmatched benchmark {key!r}: present in only one run" for key in self.comparison.unmatched
        ]
        lines.append("ok" if self.ok else "failed")
        return "\n".join(lines)


def _published_keys(
    port: RehearsalPort,
    published_id: str,
    keys: Mapping[str, str] | None,
    id_keys: Mapping[str, str] | None,
    report: RehearsalReport,
) -> Mapping[str, str] | None:
    """Return the question -> key map for the published run: through its own benchmark ids, else ``keys``."""
    if id_keys is None:
        return keys
    try:
        remote = port.benchmark_ids(published_id)
    except Exception as error:  # noqa: BLE001 - e.g. the serialized read needs CAN EDIT; the run goes on by text
        report.notes.append(f"published benchmark ids could not be read ({error}); matched by question text")
        return keys
    mapped = dict(keys or {})
    mapped.update({question: id_keys[sid] for question, sid in remote.items() if sid in id_keys})
    return mapped


def rehearse(  # noqa: PLR0913 - the injected callables keep the run testable
    port: RehearsalPort,
    space: GenieSpaceResource,
    plan: RehearsalPlan,
    history: Path,
    *,
    warehouse_id: str,
    keys: Mapping[str, str] | None = None,
    id_keys: Mapping[str, str] | None = None,
    keep: bool = False,
    timeout: float = 1200.0,
    revision: str = "",
    target: str = "",
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> RehearsalReport:
    """Create or adopt the rehearsal space, benchmark it and the published space, compare, and trash the rehearsal.

    ``keys`` maps a candidate question to its stable key and ``id_keys`` maps a rendered benchmark id to it
    (:func:`bricksmith.dab.genie.benchmark_id_keys`). With ``id_keys`` the published run is keyed through the published
    space's own benchmark ids, so a benchmark reworded since the deploy still meets its candidate; a benchmark with
    no known id keeps its text as key.

    Results are stored under ``history/candidate`` and ``history/published``, stamped with ``revision`` and ``target``;
    the candidate run also carries the fingerprint of the rehearsed body, which the promotion gate checks.
    The published space is only read.
    """
    report = RehearsalReport(plan)
    if not plan.ready:
        report.errors.extend(plan.problems)
        return report
    if plan.action == "adopt":
        port.update(plan.rehearsal_id, space, plan.title, warehouse_id)
        rehearsal_id = plan.rehearsal_id
    else:
        rehearsal_id = port.create(space, plan.title, warehouse_id)
    report.rehearsal_id = rehearsal_id

    def bench(space_id: str, folder: str, run_keys: Mapping[str, str] | None = keys) -> BenchmarkResult:
        stamp = fingerprint(space) if folder == "candidate" else ""
        return run_benchmark(
            port, (space.key, space_id), history / folder,
            timeout=timeout, keys=run_keys, revision=revision, target=target, fingerprint=stamp, now=now,
        )  # fmt: skip

    try:
        report.candidate = bench(rehearsal_id, "candidate")
        if plan.published_id:
            published_keys = _published_keys(port, plan.published_id, keys, id_keys, report)
            report.published = bench(plan.published_id, "published", published_keys)
        if report.candidate.status == DONE and (report.published is None or report.published.status == DONE):
            report.comparison = compare_candidate(
                report.published.verdicts if report.published else None, report.candidate.verdicts
            )
    finally:
        if not keep:
            port.trash(rehearsal_id)
            report.trashed = True
    return report


class SdkRehearsal(SdkGenieQuality):
    """The Databricks SDK behind :class:`RehearsalPort`."""

    @staticmethod
    def _fields(space: GenieSpaceResource, title: str) -> dict[str, str]:
        fields = {"serialized_space": space.serialized_space, "title": title}
        if space.description:
            fields["description"] = space.description
        if space.parent_path and "${" not in space.parent_path:
            fields["parent_path"] = space.parent_path
        return fields

    def create(self, space: GenieSpaceResource, title: str, warehouse_id: str) -> str:
        """Create the space with ``genie.create_space`` and return its id."""
        created = self.client.genie.create_space(warehouse_id, **self._fields(space, title))
        return str(created.get("space_id", "") if isinstance(created, dict) else getattr(created, "space_id", ""))

    def update(self, space_id: str, space: GenieSpaceResource, title: str, warehouse_id: str) -> None:
        """Replace the space's body with ``genie.update_space``."""
        self.client.genie.update_space(space_id, warehouse_id=warehouse_id, **self._fields(space, title))

    def trash(self, space_id: str) -> None:
        """Move the space to the trash."""
        self.client.genie.trash_space(space_id)

    def benchmark_ids(self, space_id: str) -> dict[str, str]:
        """Read the serialized body (``genie.get_space(include_serialized_space=True)``): question -> benchmark id."""
        space = self.client.genie.get_space(space_id, include_serialized_space=True)
        raw = space.get("serialized_space") if isinstance(space, dict) else getattr(space, "serialized_space", None)
        body = json.loads(raw) if raw else {}
        found: dict[str, str] = {}
        for item in (body.get("benchmarks") or {}).get("questions") or []:
            question = item.get("question")
            text = "".join(question) if isinstance(question, list) else str(question or "")
            if text and item.get("id"):
                found[text] = str(item["id"])
        return found


def connect(context: ExecutionContext) -> RehearsalPort:
    """Build the SDK adapter for the context's explicit profile or workspace host (never a fallback profile)."""
    if context.profile is None and context.host is None:
        msg = "genie-rehearse --apply needs an explicit Databricks profile or workspace host: pass --profile"
        raise ConfigError(msg)
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return SdkRehearsal(Clients(context).workspace())
