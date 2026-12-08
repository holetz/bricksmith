"""The ``pin`` revision policy: a worker on another revision runs the opening revision's code (two versions)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import SUCCEEDED, MemoryQueueStore, freeze_plan
from bricksmith.runner.queue_revision import PIN, PINNED, REFUSED, PinnedRevision, RevisionPolicy
from tests.unit.execution.test_task_queue import plan_of, runs, tid, work, write_project

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

LOG = "Path(__file__).parents[3].joinpath('runs.log')"


def versioned(name: str, version: str) -> str:
    """A task ``name`` that logs ``name@version`` and writes ``version`` to its table."""
    return "\n".join([
        f"class {name.title()}(Task):",
        f"    outputs = '{name}_t'",
        "",
        "    def run(self, ctx):",
        f"        with {LOG}.open('a') as log:",
        f"            log.write('{name}@{version}\\n')",
        f"        ctx.write('{name}_t', '{version}')",
        "",
    ])  # fmt: skip


class Recording(InMemoryTableIO):
    """Keep the revision each write records as provenance."""

    def __init__(self) -> None:
        super().__init__()
        self.revisions: list[str] = []

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        provenance = (options or {}).get("provenance")
        if isinstance(provenance, dict):
            self.revisions.append(str(provenance.get("revision", "")))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        super().write(physical, data, operation=operation, options=options)


def two_versions(tmp_path: Path) -> tuple[MemoryQueueStore, Path, Path]:
    """A queue of ``a`` opened at ``v1``; the project at ``v1`` and at ``v2`` (where ``a`` changed its code)."""
    old = write_project(tmp_path / "v1", {"a": versioned("a", "v1")})
    new = write_project(tmp_path / "v2", {"a": versioned("a", "v2")})
    store = MemoryQueueStore()
    freeze_plan(plan_of(old), store, "run-1", revision="v1")
    return store, old, new


def test_under_pin_a_worker_on_another_revision_runs_the_opening_revisions_code(tmp_path: Path) -> None:
    store, old, new = two_versions(tmp_path)
    resolved: list[str] = []

    def artifact(revision: str) -> PinnedRevision:
        resolved.append(revision)
        return PinnedRevision(plan_of(old), old)

    io = Recording()
    summary = work(plan_of(new), store, new, io, revision="v2", revision_policy=RevisionPolicy(PIN, artifact))

    assert resolved == ["v1"]
    assert summary.revision is not None
    assert (summary.revision.action, summary.revision.policy) == (PINNED, PIN)
    assert runs(old) == ["a@v1"]
    assert runs(new) == []
    assert list(io.tables.values()) == ["v1"]
    assert io.revisions == ["v1"]
    assert {r.task_id: r.state for r in store.rows("run-1")} == {tid("a"): SUCCEEDED}


def test_without_pin_the_same_worker_would_run_the_new_code(tmp_path: Path) -> None:
    store, old, new = two_versions(tmp_path)
    policy = RevisionPolicy("adopt-if-compatible")

    work(plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=policy)

    assert runs(new) == ["a@v2"]
    assert runs(old) == []


@pytest.mark.parametrize("opened", ["unknown", "abc123+dirty"])
def test_an_opening_revision_that_names_no_clean_code_cannot_be_pinned(tmp_path: Path, opened: str) -> None:
    old = write_project(tmp_path / "v1", {"a": versioned("a", "v1")})
    store = MemoryQueueStore()
    freeze_plan(plan_of(old), store, "run-1", revision=opened)
    policy = RevisionPolicy(PIN, lambda _: PinnedRevision(plan_of(old), old))

    summary = work(plan_of(old), store, old, InMemoryTableIO(), revision="v2", revision_policy=policy)

    assert summary.revision is not None
    assert summary.revision.action == REFUSED
    assert "cannot be pinned" in summary.revision.reason
    assert runs(old) == []


def test_a_resolver_failure_refuses_the_pin_with_its_cause(tmp_path: Path) -> None:
    store, _, new = two_versions(tmp_path)

    def artifact(revision: str) -> PinnedRevision:
        msg = f"no wheel for {revision}"
        raise FileNotFoundError(msg)

    summary = work(
        plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=RevisionPolicy(PIN, artifact)
    )

    assert summary.revision is not None
    assert summary.revision.action == REFUSED
    assert "no wheel for v1" in summary.revision.reason
    assert runs(new) == []


def test_an_artifact_that_plans_another_run_is_refused(tmp_path: Path) -> None:
    store, _, new = two_versions(tmp_path)
    other = write_project(tmp_path / "other", {"a": versioned("a", "v1"), "b": versioned("b", "v1")})
    policy = RevisionPolicy(PIN, lambda _: PinnedRevision(plan_of(other), other))

    summary = work(plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=policy)

    assert summary.revision is not None
    assert summary.revision.action == REFUSED
    assert "another run" in summary.revision.reason
    assert runs(other) == []


def test_pin_needs_an_artifact_resolver() -> None:
    with pytest.raises(ValidationError, match="artifact resolver"):
        RevisionPolicy(PIN)
