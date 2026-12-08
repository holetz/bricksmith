"""Promote a Genie agent to a protected target only through a benchmark gate, with version stamps and rollback.

```toml
[targets.prod]
protected = true
origins = ["svc-pipeline"]
branch = "main"
genie_min_pass_rate = 0.9        # optional: the share of graded benchmarks that must pass
genie_recreate = ["sales"]       # optional: agents whose recreation (key or folder change) is a declared migration
```

On a protected target every declared agent is compared with the **ledger**, a JSON file in the workspace beside the
deploy marker that records, per agent, the last :data:`KEEP` deployed bodies with the revision that deployed them.
An agent whose body (title and serialized space) differs from the latest entry, or that has none, is a change, and a
change needs **rehearsal evidence** for the revision being deployed: the latest finished candidate run that
``bundle genie-rehearse --target <target> --apply`` stored for that revision must have graded at least one benchmark,
must not fail a question the published space passed in the same rehearsal, and must meet ``genie_min_pass_rate``.
A plan that deletes or recreates an agent is refused unless the target declares the key in ``genie_recreate``.

After a deploy the ledger gains one entry per changed agent. :func:`rollback_entry` picks the body a rollback restores.
Every remote call goes through the Databricks CLI runner (injectable), so tests need no workspace.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from bricksmith.dab import deploy
from bricksmith.dab.genie_quality import DONE, PASS, compare
from bricksmith.dab.guard import MARKER_ROOT
from bricksmith.dab.model import GenieSpaceResource
from bricksmith.errors import AuthorizationError, ConfigError, UsageError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.plan import BundlePlan
    from bricksmith.tasks.project import TargetNames

    type CliRunner = Callable[[Sequence[str], Path, Mapping[str, str]], deploy.CliResult]

#: How many deployed bodies the ledger keeps per agent.
KEEP: Final = 5
LEDGER_VERSION: Final = 1
DEPLOY: Final = "deploy"
ROLLBACK: Final = "rollback"
_SPACE_PREFIX: Final = "resources.genie_spaces."
_ABSENT: Final = ("does not exist", "doesn't exist", "not found", "resource_does_not_exist")


class GenieGateError(AuthorizationError):
    """A protected deploy was refused because an agent change has no passing rehearsal or would recreate an agent."""

    code = "genie_gate_refused"


def fingerprint(space: GenieSpaceResource) -> str:
    """Return the sha256 of the agent's title and serialized body: what users see change."""
    return hashlib.sha256(f"{space.title}\x00{space.serialized_space}".encode()).hexdigest()


@dataclass(frozen=True)
class Entry:
    """One deployed body of an agent, stamped with the revision that deployed it."""

    key: str
    revision: str
    fingerprint: str
    title: str
    warehouse_id: str
    serialized_space: str
    description: str = ""
    parent_path: str = ""
    deployed_at: str = ""
    action: str = DEPLOY

    @classmethod
    def deployed(cls, space: GenieSpaceResource, revision: str, now: datetime, action: str = DEPLOY) -> Entry:
        """Return the entry recording ``space`` as deployed at ``revision``."""
        return cls(
            key=space.key,
            revision=revision,
            fingerprint=fingerprint(space),
            title=space.title,
            warehouse_id=space.warehouse_id,
            serialized_space=space.serialized_space,
            description=space.description,
            parent_path=space.parent_path,
            deployed_at=now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            action=action,
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Entry:
        """Read one stored entry."""
        return cls(**{name: str(data.get(name, DEPLOY if name == "action" else "")) for name in _ENTRY_FIELDS})

    def to_dict(self) -> dict[str, str]:
        """Return the stored shape."""
        return {name: getattr(self, name) for name in _ENTRY_FIELDS}

    def resource(self) -> GenieSpaceResource:
        """Return the body as a resource, for the API that restores it."""
        return GenieSpaceResource(
            key=self.key,
            title=self.title,
            warehouse_id=self.warehouse_id,
            serialized_space=self.serialized_space,
            description=self.description,
            parent_path=self.parent_path,
        )

    def summary(self) -> str:
        """Return one line naming the revision, the time and how the body got there."""
        return f"{self.revision[:12] or '-'} {self.deployed_at or '-'} {self.action} {self.title!r}"


_ENTRY_FIELDS: Final = tuple(Entry.__dataclass_fields__)


@dataclass(frozen=True)
class Ledger:
    """The deployed bodies of every agent on one target, oldest first."""

    entries: Mapping[str, tuple[Entry, ...]] = field(default_factory=dict)

    def history(self, key: str) -> tuple[Entry, ...]:
        """Return the agent's entries, oldest first."""
        return self.entries.get(key, ())

    def latest(self, key: str) -> Entry | None:
        """Return the agent's last entry, or ``None`` when it was never recorded."""
        found = self.history(key)
        return found[-1] if found else None

    def record(self, items: Iterable[Entry]) -> Ledger:
        """Return the ledger with ``items`` appended, keeping the last :data:`KEEP` per agent."""
        entries = {key: list(values) for key, values in self.entries.items()}
        for item in items:
            entries.setdefault(item.key, []).append(item)
        return Ledger({key: tuple(values[-KEEP:]) for key, values in sorted(entries.items())})

    def to_dict(self) -> dict[str, Any]:
        """Return the stored shape."""
        return {
            "agents": {key: [item.to_dict() for item in values] for key, values in sorted(self.entries.items())},
            "version": LEDGER_VERSION,
        }

    @classmethod
    def from_dict(cls, data: Any) -> Ledger:  # noqa: ANN401 - parsed JSON of unknown shape
        """Read the stored shape; anything else raises ``TypeError`` or ``AttributeError``."""
        if not isinstance(data, dict) or not isinstance(data.get("agents"), dict):
            msg = "no agents table"
            raise TypeError(msg)
        agents: dict[str, Any] = data["agents"]
        return cls({str(key): tuple(Entry.from_dict(item) for item in values) for key, values in agents.items()})


def ledger_path(project: Path, declared: TargetNames) -> str:
    """Return the workspace path of the target's ledger: beside the declared marker, else a per-project default."""
    if declared.marker:
        stem = declared.marker.removesuffix(".json")
        return f"{stem}.genie.json"
    return f"{MARKER_ROOT}/{project.name}-{declared.name}.genie.json"


def read_ledger(
    project: Path, context: ExecutionContext, declared: TargetNames, cli: CliRunner | None = None
) -> Ledger:
    """Read the target's ledger; an absent file is an empty ledger, any other failure is an error."""
    run = cli or deploy.run_cli
    path = ledger_path(project, declared)
    result = run(
        ["workspace", "export", path, "--format", "AUTO", *deploy.scope_flags(context, None)],
        project,
        deploy.child_environment(context),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if any(word in detail.casefold() for word in _ABSENT):
            return Ledger()
        msg = f"cannot read the Genie ledger {path} ({detail.splitlines()[-1] if detail else 'no output'})"
        raise ConfigError(msg)
    try:
        return Ledger.from_dict(json.loads(result.stdout))
    except (json.JSONDecodeError, TypeError, AttributeError):
        msg = f"the Genie ledger {path} is not a bricksmith ledger; fix or remove it before deploying"
        raise ConfigError(msg) from None


def write_ledger(
    project: Path, context: ExecutionContext, declared: TargetNames, ledger: Ledger, cli: CliRunner | None = None
) -> None:
    """Write the target's ledger; a failure says what already happened and that the ledger is stale."""
    run = cli or deploy.run_cli
    path = ledger_path(project, declared)
    env = deploy.child_environment(context)
    scope = deploy.scope_flags(context, None)
    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / "ledger.json"
        descriptor = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(ledger.to_dict(), handle, indent=2, sort_keys=True)
        steps = (
            ["workspace", "mkdirs", path.rsplit("/", 1)[0] or "/", *scope],
            ["workspace", "import", path, "--file", str(local), "--format", "AUTO", "--overwrite", *scope],
        )
        for args in steps:
            result = run(args, project, env)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip().splitlines()
                msg = (
                    f"the Genie change is live but the ledger {path} could not be written "
                    f"({detail[-1] if detail else 'no output'}); it still names the previous bodies"
                )
                raise ConfigError(msg)


# -- the gate --------------------------------------------------------------------------------------------------------


def rehearsal_history(project: Path, key: str) -> Path:
    """Return where ``bundle genie-rehearse`` stores the agent's runs by default."""
    return project / ".bricksmith" / "genie" / key / "rehearsal"


def find_run(
    folder: Path, revision: str, target: str, *, body: str | None = None, any_status: bool = False
) -> dict[str, Any] | None:
    """Return the latest stored run in ``folder`` for ``revision`` and ``target`` that finished ``DONE``.

    ``body`` additionally requires the run's stored ``fingerprint`` to equal it, so a run without one never matches.
    ``any_status`` drops the ``DONE`` requirement, to learn that the latest run for the pair did not finish.
    """
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    for path in reversed(files):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        run: dict[str, Any] = data
        if run.get("revision") != revision or run.get("target") != target:
            continue
        if body is not None and run.get("fingerprint") != body:
            continue
        if any_status or run.get("status") == DONE:
            return {**run, "stored": str(path)}
    return None


@dataclass(frozen=True)
class GateResult:
    """Whether one agent may be deployed: unchanged, or changed with passing rehearsal evidence."""

    key: str
    changed: bool
    problems: tuple[str, ...] = ()
    pass_rate: float | None = None
    evidence: str = ""

    @property
    def ok(self) -> bool:
        """Whether nothing blocks this agent."""
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON shape."""
        return {
            "changed": self.changed,
            "evidence": self.evidence,
            "key": self.key,
            "ok": self.ok,
            "pass_rate": self.pass_rate,
            "problems": list(self.problems),
        }

    def text(self) -> str:
        """Return one line per agent, plus one per problem."""
        if not self.changed:
            return f"genie {self.key}: unchanged since the last recorded deploy"
        rate = f" pass rate {self.pass_rate:.0%}" if self.pass_rate is not None else ""
        head = f"genie {self.key}: changed;{rate} " + ("rehearsal passed" if self.ok else "blocked")
        return "\n".join([head, *(f"  FAIL {problem}" for problem in self.problems)])


def _same_agent(latest: Entry, space: GenieSpaceResource) -> bool:
    """Return whether the ledger entry matches ``space`` on title, body, warehouse, description and parent path."""
    return (
        latest.fingerprint == fingerprint(space)
        and latest.warehouse_id == space.warehouse_id
        and latest.description == space.description
        and latest.parent_path == space.parent_path
    )


def gate_space(  # noqa: PLR0913 - the evidence location and the threshold are keyword-only settings
    space: GenieSpaceResource,
    latest: Entry | None,
    history: Path,
    *,
    revision: str,
    target: str,
    min_pass_rate: float | None,
) -> GateResult:
    """Judge one agent: an unchanged body passes; a change needs a passing rehearsal for ``revision`` on ``target``."""
    if latest is not None and _same_agent(latest, space):
        return GateResult(space.key, changed=False)
    hint = f"run `bricksmith --target {target} bundle genie-rehearse --space {space.key} --apply` at this revision"
    candidate = find_run(history / "candidate", revision, target, body=fingerprint(space))
    if candidate is None:
        problem = f"no finished rehearsal of this body at revision {revision[:12]} for target {target!r}; {hint}"
        return GateResult(space.key, changed=True, problems=(problem,))
    verdicts = {str(key): str(value) for key, value in dict(candidate.get("verdicts") or {}).items()}
    problems: list[str] = []
    rate = sum(verdict == PASS for verdict in verdicts.values()) / len(verdicts) if verdicts else None
    if rate is None:
        problems.append("the rehearsal graded no benchmark; declare benchmarks so the change can be judged")
    elif min_pass_rate is not None and rate < min_pass_rate:
        problems.append(f"pass rate {rate:.0%} is below the target's genie_min_pass_rate {min_pass_rate:.0%}")
    published = find_run(history / "published", revision, target, any_status=True)
    if published is not None and published.get("status") != DONE:
        problems.append(
            f"the published agent's benchmark run ended {published.get('status')}, so no regression check is possible; "
            f"{hint}"
        )
    elif published is not None:
        before = {str(key): str(value) for key, value in dict(published.get("verdicts") or {}).items()}
        problems += [
            f"regression {change.question!r}: passes in the published agent, fails in the candidate"
            for change in compare(before, verdicts)
            if change.regression
        ]
    return GateResult(space.key, changed=True, problems=tuple(problems), pass_rate=rate, evidence=candidate["stored"])


def check_gate(
    project: Path, spaces: Iterable[GenieSpaceResource], ledger: Ledger, *, revision: str, declared: TargetNames
) -> list[GateResult]:
    """Judge every declared agent against the ledger and its rehearsal history."""
    return [
        gate_space(
            space,
            ledger.latest(space.key),
            rehearsal_history(project, space.key),
            revision=revision,
            target=declared.name,
            min_pass_rate=declared.genie_min_pass_rate,
        )
        for space in spaces
    ]


def recreations(plan: BundlePlan, allowed: Iterable[str]) -> list[str]:
    """Return the agents the plan deletes or recreates that the target does not declare in ``genie_recreate``."""
    declared = set(allowed)
    return sorted(
        f"{key} ({change.action})"
        for change in plan.changes
        if change.destructive
        and change.key.startswith(_SPACE_PREFIX)
        and (key := change.key.removeprefix(_SPACE_PREFIX)) not in declared
    )


def enforce(declared: TargetNames, results: Sequence[GateResult], recreated: Sequence[str]) -> None:
    """Raise :class:`GenieGateError` naming every blocked agent and every undeclared recreation."""
    reasons = [f"{result.key}: {problem}" for result in results for problem in result.problems]
    if recreated:
        reasons.append(
            f"the plan deletes or recreates {', '.join(recreated)}, losing its id, conversations and monitoring "
            "history; declare the key in genie_recreate of the target to migrate it on purpose"
        )
    if reasons:
        msg = f"Genie promotion to protected target {declared.name!r} refused: " + "; ".join(reasons)
        raise GenieGateError(msg)


def deployed_entries(
    spaces: Iterable[GenieSpaceResource], results: Sequence[GateResult], revision: str, now: datetime
) -> list[Entry]:
    """Return the ledger entries a successful deploy adds: one per changed agent."""
    changed = {result.key for result in results if result.changed}
    return [Entry.deployed(space, revision, now) for space in spaces if space.key in changed]


def rollback_entry(history: Sequence[Entry], to: str | None) -> Entry:
    """Return the entry a rollback restores: the one before the latest, or the latest deployed at revision ``to``."""
    if not history:
        msg = "no deployed body is recorded for this agent on this target; nothing to roll back to"
        raise UsageError(msg)
    if to is None:
        if len(history) < 2:  # noqa: PLR2004 - the latest plus one earlier body
            msg = "only one deployed body is recorded; there is no earlier body to roll back to"
            raise UsageError(msg)
        return history[-2]
    matches = [item for item in history[:-1] if item.revision.startswith(to)] if to else []
    if not matches:
        known = ", ".join(item.revision[:12] for item in history[:-1]) or "none"
        msg = f"no earlier recorded body was deployed at revision {to!r} (earlier revisions: {known})"
        raise UsageError(msg)
    return matches[-1]
