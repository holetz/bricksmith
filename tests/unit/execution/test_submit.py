"""``run submit``: a saved load sheet runs as a one-off job with a named compute profile and its ceiling.

Synthetic projects in ``tmp_path`` and an in-memory submitter: no Spark and no workspace.
"""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.compute_policy import ComputePolicyError
from bricksmith.context import ExecutionContext
from bricksmith.dab.spec import BundleSettings, ClusterSpec
from bricksmith.errors import UsageError, ValidationError
from bricksmith.runner.load import LoadSheet, PeriodLoad, TaskLoad
from bricksmith.runner.submit import DuplicateRunError, built_tasks, prepare_submit, run_name, submit

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

ROOT = "/Workspace/Users/someone/.bundle/demo/dev/files"
WHEEL = "/Volumes/main/libs/wheels/demo-1.0-py3-none-any.whl"
CLUSTERS = {"big": ClusterSpec("big", "15.4.x-scala2.12", "m5.xlarge", num_workers=4)}


class FakeSubmitter:
    def __init__(self, active: Mapping[str, int] | None = None) -> None:
        self.active = dict(active or {})
        self.uploads: list[tuple[str, bytes]] = []
        self.bodies: list[Mapping[str, Any]] = []

    def active_runs(self) -> Mapping[str, int]:
        return self.active

    def upload(self, path: str, data: bytes) -> None:
        self.uploads.append((path, data))

    def submit(self, body: Mapping[str, Any]) -> int:
        self.bodies.append(body)
        return 42


def sheet(verdict: str = "run", ceiling: int | None = 600) -> LoadSheet:
    tasks = (
        TaskLoad("main.sales.daily", (PeriodLoad("2026-01-31", "build", "no history"),), 120.0),
        TaskLoad("main.sales.monthly", (PeriodLoad("2026-01-31", "fresh", "write w1"),), 60.0),
    )
    return LoadSheet(verdict, "the load fits", tasks, (), 120.0, ceiling)


def context(target: str = "dev") -> ExecutionContext:
    return ExecutionContext(environment="free", bundle_target=target)


def test_the_run_name_digests_the_target_and_the_tasks_built() -> None:
    built = built_tasks(sheet())
    assert built == ("main.sales.daily",)
    name = run_name("dev", built)
    assert name.startswith("bricksmith-submit dev ") and len(name.rsplit(" ", 1)[-1]) == 12
    assert name == run_name("dev", built) != run_name("prod", built) != run_name("dev", ("other",))


def test_a_serverless_request_runs_the_entrypoint_with_the_sheet_under_the_ceiling() -> None:
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT, env="free")
    body = request.body
    assert body["timeout_seconds"] == 600
    assert body["run_name"] == request.run_name
    (task,) = body["tasks"]
    assert task["environment_key"] == "bricksmith" and "new_cluster" not in task
    assert body["environments"][0]["spec"] == {"environment_version": "3", "dependencies": [WHEEL]}
    assert task["python_wheel_task"]["entry_point"] == "bricksmith-run"
    parameters = task["python_wheel_task"]["parameters"]
    assert parameters[:6] == ["--project", ROOT, "--target", "dev", "--env", "free"]
    assert parameters[-2:] == ["--sheet", request.sheet_path]
    assert request.sheet_path.startswith(f"{ROOT}/.bricksmith/submit/")
    assert request.problems() == ()


def test_a_declared_cluster_gets_a_new_cluster_and_libraries_instead_of_environments() -> None:
    settings = BundleSettings(wheel=WHEEL, clusters=CLUSTERS)
    request = prepare_submit(sheet(), settings, target="dev", compute="big", root=ROOT)
    (task,) = request.body["tasks"]
    assert "environments" not in request.body and "environment_key" not in task
    assert task["new_cluster"]["node_type_id"] == "m5.xlarge" and task["new_cluster"]["num_workers"] == 4
    assert task["libraries"] == [{"whl": WHEEL}]
    assert request.body["timeout_seconds"] == 600


def test_an_unknown_compute_names_the_declared_profiles() -> None:
    with pytest.raises(UsageError, match=r"declared: big"):
        prepare_submit(sheet(), BundleSettings(clusters=CLUSTERS), target="dev", compute="huge")


def test_the_cost_is_the_rate_times_the_estimate_and_the_ceiling() -> None:
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT, rate=36.0)
    assert request.cost == (1.2, 6.0)
    assert prepare_submit(sheet(), BundleSettings(), target="dev").cost is None


@pytest.mark.parametrize(
    ("built", "match"),
    [
        (lambda: prepare_submit(sheet("reduce"), BundleSettings(wheel=WHEEL), target="d", root=ROOT), "says reduce"),
        (lambda: prepare_submit(sheet(ceiling=None), BundleSettings(wheel=WHEEL), target="d", root=ROOT), "ceiling"),
        (lambda: prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="d"), "--root"),
        (lambda: prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="d", root="/Users/x"), "/Workspace/"),
        (lambda: prepare_submit(sheet(), BundleSettings(), target="d", root=ROOT), "no wheel"),
        (lambda: prepare_submit(sheet(), BundleSettings(wheel="./dist/*.whl"), target="d", root=ROOT), "glob"),
    ],
)
def test_a_request_that_cannot_run_is_refused_before_any_remote_call(built: Any, match: str, tmp_path: Path) -> None:  # noqa: ANN401
    submitter = FakeSubmitter()
    with pytest.raises(ValidationError, match=match):
        submit(built(), sheet(), project_root=tmp_path, context=context(), submitter=submitter)
    assert submitter.uploads == [] and submitter.bodies == []


def test_apply_uploads_the_sheet_and_submits_the_body(tmp_path: Path) -> None:
    submitter = FakeSubmitter()
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT)
    assert submit(request, sheet(), project_root=tmp_path, context=context(), submitter=submitter) == 42
    assert submitter.uploads[0][0] == request.sheet_path
    assert LoadSheet.from_json(submitter.uploads[0][1].decode()).ceiling_seconds == 600
    assert submitter.bodies == [request.body]


def test_a_second_active_run_of_the_same_target_is_refused(tmp_path: Path) -> None:
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT)
    submitter = FakeSubmitter({request.run_name: 7})
    with pytest.raises(DuplicateRunError, match=r"run 7 of the same target is still active") as raised:
        submit(request, sheet(), project_root=tmp_path, context=context(), submitter=submitter)
    assert raised.value.code == "duplicate_run"
    assert submitter.uploads == [] and submitter.bodies == []


def test_a_disallowed_compute_is_refused_by_the_compute_policy(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[targets.dev]\ncompute = ["serverless"]\n', encoding="utf-8")
    settings = BundleSettings(wheel=WHEEL, clusters=CLUSTERS)
    request = prepare_submit(sheet(), settings, target="dev", compute="big", root=ROOT)
    submitter = FakeSubmitter()
    with pytest.raises(ComputePolicyError, match=r"job-cluster:big") as raised:
        submit(request, sheet(), project_root=tmp_path, context=context(), submitter=submitter)
    assert raised.value.code == "compute_not_allowed"
    assert submitter.uploads == [] and submitter.bodies == []
    serverless = prepare_submit(sheet(), settings, target="dev", root=ROOT)
    assert submit(serverless, sheet(), project_root=tmp_path, context=context(), submitter=submitter) == 42
