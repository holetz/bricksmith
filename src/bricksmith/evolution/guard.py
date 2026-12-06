"""Fail a change that removes or retypes a published column without declaring it.

The guard compares the declared column snapshot of every ``Table`` task at a git base ref with the working
tree. Both snapshots come from static discovery (nothing is imported and no workspace is read); the base is
materialised with ``git archive`` into a temporary directory. A column that disappears, or a narrowing or
incompatible type change, is a violation unless the task declares it through its ``evolution`` policy.
"""

from __future__ import annotations

import subprocess
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.evolution.declaration import Declaration, declaration_from_options
from bricksmith.evolution.diff import CHANGE_TYPE, DROP_COLUMN, diff_schemas
from bricksmith.evolution.errors import SchemaSpecError
from bricksmith.evolution.types import INCOMPATIBLE, NARROW

if TYPE_CHECKING:
    from bricksmith.graph.model import TaskGraph

DROPPED = "dropped_column"
RETYPED = "retyped_column"
INVALID_RENAME = "invalid_rename"
INVALID_DECLARATION = "invalid_declaration"
_GIT_TIMEOUT = 60


@dataclass(frozen=True)
class Violation:
    """One undeclared removal or retype of a published column."""

    task: str
    kind: str
    path: str
    before: str | None
    after: str | None
    message: str

    def to_dict(self) -> dict[str, object]:
        """Return the stable serializable form."""
        return {
            "after": self.after,
            "before": self.before,
            "kind": self.kind,
            "message": self.message,
            "path": self.path,
            "task": self.task,
        }


@dataclass(frozen=True)
class GuardReport:
    """The outcome of a guard run: violations, compared tasks and tables that left the project."""

    base: str
    compared: tuple[str, ...] = ()
    violations: tuple[Violation, ...] = ()
    removed_tables: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        """Tell whether no violation was found."""
        return not self.violations

    def to_dict(self) -> dict[str, object]:
        """Return the stable serializable form."""
        return {
            "base": self.base,
            "compared": list(self.compared),
            "ok": self.ok,
            "removed_tables": list(self.removed_tables),
            "violations": [v.to_dict() for v in self.violations],
        }

    def to_text(self) -> str:
        """Return a short human summary."""
        lines = [f"{v.task}: {v.message}" for v in self.violations]
        lines += [f"{name}: table removed from the project (informational)" for name in self.removed_tables]
        verdict = "ok" if self.ok else f"{len(self.violations)} undeclared change(s)"
        lines.append(f"compared {len(self.compared)} table task(s) against {self.base}: {verdict}")
        return "\n".join(lines)


def declared_snapshot(graph: TaskGraph) -> tuple[dict[str, Declaration], dict[str, str]]:
    """Return the declaration of every task that declares a schema, and the errors of those that cannot be read."""
    found: dict[str, Declaration] = {}
    errors: dict[str, str] = {}
    for node in graph.tasks:
        options = dict(node.metadata)
        if not isinstance(options.get("schema"), list):
            continue
        options.pop("foreign_keys", None)  # references to other tables are not columns
        try:
            found[node.id] = declaration_from_options(options)
        except (SchemaSpecError, ValidationError) as error:
            errors[node.id] = getattr(error, "message", str(error))
    return found, errors


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    try:
        done = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            ["git", "-C", str(root), *args],  # noqa: S607 - git from PATH
            capture_output=True,
            check=False,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as error:
        msg = f"cannot run git: {error}"
        raise ValidationError(msg) from error
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        msg = f"git {args[0]} failed: {detail[-1] if detail else 'no output'}"
        raise ValidationError(msg)
    return done


def extract_ref(root: Path, ref: str, target: Path) -> str:
    """Extract the project ``root`` as it was at ``ref`` into ``target`` and return the resolved commit."""
    if not ref or ref.startswith("-"):
        msg = f"invalid base ref {ref!r}"
        raise ValidationError(msg)
    sha = _git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").stdout.decode().strip()
    prefix = _git(root, "rev-parse", "--show-prefix").stdout.decode().strip().rstrip("/")
    tree = f"{sha}:{prefix}" if prefix else sha
    archive = target / "base.tar"
    try:
        archive.write_bytes(_git(root, "archive", "--format=tar", tree).stdout)
        out = target / "tree"
        out.mkdir()
        with tarfile.open(archive) as tar:
            tar.extractall(out, filter="data")
    except (tarfile.TarError, OSError) as error:
        msg = f"cannot extract {ref}: {error}"
        raise ValidationError(msg) from error
    return sha


def compare_snapshots(
    base: dict[str, Declaration], head: dict[str, Declaration], head_errors: dict[str, str], base_ref: str
) -> GuardReport:
    """Compare two declared snapshots task by task and return the report."""
    violations: list[Violation] = [
        Violation(task, INVALID_DECLARATION, "", None, None, f"declaration cannot be read: {message}")
        for task, message in sorted(head_errors.items())
        if task in base
    ]
    compared: list[str] = []
    for task in sorted(set(base) & set(head)):
        compared.append(task)
        violations.extend(_task_violations(task, base[task], head[task]))
    removed = tuple(sorted(set(base) - set(head) - set(head_errors)))
    return GuardReport(base_ref, tuple(compared), tuple(violations), removed)


def _task_violations(task: str, base: Declaration, head: Declaration) -> list[Violation]:
    policy = head.policy
    try:
        changes = diff_schemas(head.schema, base.schema, policy.renames)
    except SchemaSpecError as error:
        return [Violation(task, INVALID_RENAME, "", None, None, error.message)]
    found: list[Violation] = []
    for change in changes:
        if change.kind == DROP_COLUMN and not policy.destructive:
            message = f"column {change.path} was removed; declare evolution renames or destructive"
            found.append(Violation(task, DROPPED, change.path, str(change.before), None, message))
        elif change.kind == CHANGE_TYPE:
            allowed = {NARROW: policy.narrowing, INCOMPATIBLE: policy.incompatible}.get(change.type_change, "checked")
            if allowed != "checked":
                message = f"column {change.path} changed type {change.before} -> {change.after} ({change.type_change})"
                found.append(Violation(task, RETYPED, change.path, str(change.before), str(change.after), message))
    return found


def guard(root: Path | str, base_ref: str) -> GuardReport:
    """Compare the project under ``root`` with its state at the git ``base_ref``."""
    from bricksmith.graph import load_graph  # noqa: PLC0415 - discovery only when the guard runs

    project = Path(root).resolve()
    with tempfile.TemporaryDirectory(prefix="bricksmith-guard-") as scratch:
        sha = extract_ref(project, base_ref, Path(scratch))
        base, _ = declared_snapshot(load_graph(Path(scratch) / "tree"))
    head, head_errors = declared_snapshot(load_graph(project))
    return compare_snapshots(base, head, head_errors, f"{base_ref} ({sha[:7]})")
