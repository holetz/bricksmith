"""The publish plan: which staged tables of a run publish together, and the record of how it went.

A staged run (``run apply --stage``) writes every output to a staging name; the plan it ran records,
per target, the staging name (``physical``) and the consumed name it stands for (``staged_from``).
A publication group is the set of those tables that publish together or not at all:

```toml
[publish.groups]                  # optional; without --group every staged table of the run publishes
daily = ["main.sales.*", "zone_visits"]   # fnmatch patterns on the consumed name or the logical name
```

`[publish] min_retention_days = 7` declares how long every existing destination must keep its table history;
publication refuses a destination retained for less, because a rollback could no longer reach the recorded version.

The :class:`PublishRecord` holds each destination's version before publication and what happened to it;
it is written before the first swap so a later rollback can find the versions to restore.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError, PlanError, UsageError
from bricksmith.tasks.project import PROJECT_FILE

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.plan.model import Plan
    from bricksmith.runner.report import RunReport

#: The group of every staged table of the run, used when no group is named.
ALL = "all"
#: The operation a protected destination's grant must name.
PUBLISH = "publish"
RECORD_VERSION = 1

# Destination states.
PENDING = "pending"
PUBLISHED = "published"
RESTORED = "restored"
DROPPED = "dropped"
UNCHANGED = "unchanged"
UNDO_FAILED = "undo_failed"

# Publication outcomes.
PUBLISHING = "publishing"
ROLLED_BACK = "rolled_back"
ROLLBACK_INCOMPLETE = "rollback_incomplete"

#: The ``[publish]`` key declaring the shortest table-history retention a destination may have, in days.
MIN_RETENTION = "min_retention_days"

_WHERE = f"{PROJECT_FILE}: [publish]"
_SUCCEEDED = "succeeded"


@dataclass(frozen=True)
class Destination:
    """One consumed table of a group and the staging table that replaces it."""

    consumed: str
    staging: str
    task_id: str
    name: str
    protected: bool = False

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "consumed": self.consumed,
            "name": self.name,
            "protected": self.protected,
            "staging": self.staging,
            "task_id": self.task_id,
        }


@dataclass(frozen=True)
class PublishPlan:
    """The destinations of one group of a staged run, in the run's plan order."""

    plan_fingerprint: str
    group: str
    destinations: tuple[Destination, ...]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "destinations": [d.to_dict() for d in self.destinations],
            "group": self.group,
            "plan_fingerprint": self.plan_fingerprint,
        }


def parse_groups(table: object) -> dict[str, tuple[str, ...]]:
    """Return the groups a ``[publish]`` table declares; unknown keys and non-string patterns are refused."""
    if not isinstance(table, dict):
        msg = f"{_WHERE} must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - {"groups", MIN_RETENTION})  # pyright: ignore[reportUnknownArgumentType]
    if unknown:
        msg = f"{_WHERE}: unknown keys {', '.join(unknown)}; expected groups, {MIN_RETENTION}"
        raise ConfigError(msg)
    declared: object = table.get("groups", {})  # pyright: ignore[reportUnknownMemberType]
    if not isinstance(declared, dict):
        msg = f"{_WHERE}: groups must be a table of name = [patterns]"
        raise ConfigError(msg)
    groups: dict[str, tuple[str, ...]] = {}
    for name, patterns in declared.items():  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p for p in patterns):  # pyright: ignore[reportUnknownVariableType]
            msg = f"{_WHERE}: group {name!r} must list one or more non-empty pattern strings"
            raise ConfigError(msg)
        groups[str(name)] = tuple(patterns)  # pyright: ignore[reportUnknownArgumentType]
    return groups


def _publish_table(project_root: Path | str) -> object:
    """Return the project's ``[publish]`` table, or ``None`` when the file or the table is absent."""
    path = Path(project_root) / PROJECT_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    return data.get("publish")


def load_groups(project_root: Path | str = ".") -> dict[str, tuple[str, ...]]:
    """Return the project's ``[publish.groups]``, or no groups when ``[publish]`` is absent."""
    table = _publish_table(project_root)
    return {} if table is None else parse_groups(table)


def load_min_retention_days(project_root: Path | str = ".") -> int | None:
    """Return the declared ``[publish] min_retention_days`` (whole days, at least 1), or ``None`` when not declared."""
    table = _publish_table(project_root)
    if table is None:
        return None
    parse_groups(table)
    days: object = table.get(MIN_RETENTION)  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType,reportUnknownVariableType]
    if days is None:
        return None
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        msg = f"{_WHERE}: {MIN_RETENTION} must be a whole number of days, at least 1"
        raise ConfigError(msg)
    return days


def build_publish_plan(
    plan: Plan,
    *,
    report: RunReport | None = None,
    group: str = "",
    groups: Mapping[str, tuple[str, ...]] | None = None,
) -> PublishPlan:
    """Return the destinations of ``group`` (default: every staged table) of the staged run ``plan``.

    With ``report``, it must belong to ``plan`` and every task that wrote a member of the group must
    have succeeded: a group publishes whole or not at all.
    """
    staged = [
        Destination(t.staged_from, t.physical, e.task_id, t.name, t.protected)
        for e in plan.to_run
        for t in e.targets
        if t.staged_from
    ]
    if not staged:
        msg = "not a staged plan: no target of a running task has a staging name; plan it with --stage"
        raise PlanError(msg)
    chosen = _members(staged, group, groups or {})
    if report is not None:
        _check_report(report, plan.fingerprint, chosen)
    return PublishPlan(plan.fingerprint, group or ALL, tuple(chosen))


def _members(staged: list[Destination], group: str, groups: Mapping[str, tuple[str, ...]]) -> list[Destination]:
    if not group or group == ALL:
        return staged
    patterns = groups.get(group)
    if patterns is None:
        known = ", ".join(sorted(groups)) or "none"
        msg = f"no publication group {group!r} in {PROJECT_FILE} [publish.groups] (declared: {known})"
        raise UsageError(msg)
    chosen = [d for d in staged if any(fnmatchcase(d.consumed, p) or fnmatchcase(d.name, p) for p in patterns)]
    if not chosen:
        msg = f"publication group {group!r} matches no staged table of this run"
        raise UsageError(msg)
    return chosen


def _check_report(report: RunReport, fingerprint: str, chosen: list[Destination]) -> None:
    if report.plan_fingerprint != fingerprint:
        msg = "the run report belongs to another plan; give the plan the run applied"
        raise PlanError(msg)
    if report.dry_run:
        msg = "the run report is a dry run; it staged nothing to publish"
        raise PlanError(msg)
    states = {r.task_id: r.state for r in report.results}
    failed = sorted({d.task_id for d in chosen if states.get(d.task_id) != _SUCCEEDED})
    if failed:
        msg = f"the group publishes whole or not at all, and these tasks did not succeed: {', '.join(failed)}"
        raise PlanError(msg)


@dataclass(frozen=True)
class DestinationRecord:
    """What publication did to one destination, with the version to return it to.

    ``previous_version`` is ``None`` when the consumed table did not exist before publication; ``undo``
    is the statement that would finish an undo that failed. ``published_version`` is the version the swap
    produced, so a rollback can tell whether the table moved on; ``None`` in a record that predates it.
    """

    consumed: str
    staging: str
    task_id: str
    previous_version: int | None
    state: str = PENDING
    error: str = ""
    undo: str = ""
    published_version: int | None = None

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; ``error`` and ``undo`` appear only when set."""
        data: dict[str, object] = {
            "consumed": self.consumed,
            "previous_version": self.previous_version,
            "staging": self.staging,
            "state": self.state,
            "task_id": self.task_id,
        }
        if self.error:
            data["error"] = self.error
        if self.undo:
            data["undo"] = self.undo
        if self.published_version is not None:
            data["published_version"] = self.published_version
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DestinationRecord:
        """Rebuild a destination record from :meth:`to_dict` output."""
        version = data.get("previous_version")
        published = data.get("published_version")
        return cls(
            str(data["consumed"]),
            str(data["staging"]),
            str(data["task_id"]),
            None if version is None else int(version),
            str(data["state"]),
            str(data.get("error", "")),
            str(data.get("undo", "")),
            None if published is None else int(published),
        )


@dataclass(frozen=True)
class PublishRecord:
    """The versions a group had before publication and what publication did to each destination."""

    plan_fingerprint: str
    group: str
    outcome: str
    destinations: tuple[DestinationRecord, ...]
    error: str = ""

    def with_destination(self, index: int, **changes: object) -> PublishRecord:
        """Return a copy whose destination ``index`` carries ``changes``."""
        items = list(self.destinations)
        items[index] = replace(items[index], **changes)  # pyright: ignore[reportArgumentType]
        return replace(self, destinations=tuple(items))

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; ``error`` appears only when set."""
        data: dict[str, object] = {
            "destinations": [d.to_dict() for d in self.destinations],
            "group": self.group,
            "outcome": self.outcome,
            "plan_fingerprint": self.plan_fingerprint,
            "version": RECORD_VERSION,
        }
        if self.error:
            data["error"] = self.error
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PublishRecord:
        """Rebuild a record from :meth:`to_dict` output, refusing an unknown version."""
        if data.get("version") != RECORD_VERSION:
            msg = f"unsupported publish record version {data.get('version')!r}; expected {RECORD_VERSION}"
            raise PlanError(msg)
        return cls(
            str(data["plan_fingerprint"]),
            str(data["group"]),
            str(data["outcome"]),
            tuple(DestinationRecord.from_dict(d) for d in data["destinations"]),
            str(data.get("error", "")),
        )

    def to_json(self) -> str:
        """Return sorted, indented JSON."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> PublishRecord:
        """Rebuild a record from :meth:`to_json` output."""
        return cls.from_dict(json.loads(text))
