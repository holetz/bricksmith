"""The compute policy per target and origin: declaration, check and enforcement (synthetic principals, no workspace)."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith import protection
from bricksmith.cli.main import main
from bricksmith.compute_policy import ComputePolicyError, check_compute, check_computes, job_compute
from bricksmith.context import ExecutionContext
from bricksmith.dab import deploy, guard
from bricksmith.errors import ConfigError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.tasks.project import load_project
from tests.unit.dab.test_dab import project as bundle_project

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


def write(root: Path, toml: str) -> None:
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")


def test_a_target_declares_allowed_compute_and_per_origin_lists(tmp_path: Path) -> None:
    write(
        tmp_path,
        '[targets.prod]\ncompute = ["serverless", "serverless"]\n'
        '[targets.prod.origin_compute]\n"svc" = ["serverless", "job-cluster:*"]\n',
    )
    declared = load_project(tmp_path).targets["prod"]
    assert declared.compute == ("serverless",)
    assert dict(declared.origin_compute) == {"svc": ("serverless", "job-cluster:*")}


def test_a_target_without_policy_declares_none(tmp_path: Path) -> None:
    write(tmp_path, "[targets.dev]\n")
    declared = load_project(tmp_path).targets["dev"]
    assert declared.compute == ()
    assert not declared.origin_compute


@pytest.mark.parametrize(
    "body",
    ["compute = []", 'compute = "serverless"', "compute = [1]", 'origin_compute = ["a"]', "origin_compute = {a = []}"],
)
def test_a_malformed_policy_is_refused(tmp_path: Path, body: str) -> None:
    write(tmp_path, f"[targets.x]\n{body}\n")
    with pytest.raises(ConfigError, match=r"compute"):
        load_project(tmp_path)


POLICY = (
    '[targets.dev]\n\n[targets.prod]\ncompute = ["serverless"]\n'
    '[targets.prod.origin_compute]\n"svc-pipeline" = ["serverless", "job-cluster:*"]\n'
)
NO_LOOKUP = "no identity lookup expected"


def ctx(target: str | None, compute: str = "serverless") -> ExecutionContext:
    return ExecutionContext(environment="test", bundle_target=target, compute=compute)


def forbidden(_: ExecutionContext) -> str:
    raise AssertionError(NO_LOOKUP)


def test_the_target_list_applies_to_every_caller_without_an_identity(tmp_path: Path) -> None:
    write(tmp_path, '[targets.prod]\ncompute = ["serverless"]\n')
    check_compute(tmp_path, ctx("prod"), lookup=forbidden)
    with pytest.raises(
        ComputePolicyError, match=r"'cluster:abc' refused on target 'prod': allowed compute is serverless"
    ):
        check_compute(tmp_path, ctx("prod", "cluster:abc"), lookup=forbidden)


def test_an_origin_list_replaces_the_target_list_for_that_caller(tmp_path: Path) -> None:
    write(tmp_path, POLICY)
    check_computes(tmp_path, ctx("prod"), ["job-cluster:heavy"], lookup=lambda _: "SVC-Pipeline")
    with pytest.raises(ComputePolicyError, match=r"origin 'laptop'"):
        check_computes(tmp_path, ctx("prod"), ["job-cluster:heavy"], lookup=lambda _: "laptop")
    check_computes(tmp_path, ctx("prod"), ["serverless"], lookup=lambda _: "laptop")


def test_an_unknown_origin_fails_closed(tmp_path: Path) -> None:
    write(tmp_path, POLICY)

    def unknown(_: ExecutionContext) -> str:
        msg = "no identity"
        raise ConfigError(msg)

    with pytest.raises(ConfigError, match="no identity"):
        check_compute(tmp_path, ctx("prod"), lookup=unknown)


def test_no_policy_and_no_target_pass_without_an_identity(tmp_path: Path) -> None:
    write(tmp_path, POLICY)
    check_compute(tmp_path, ctx("dev", "cluster:x"), lookup=forbidden)
    check_compute(tmp_path, ctx(None, "cluster:x"), lookup=forbidden)
    check_compute(tmp_path, ctx("unlisted", "cluster:x"), lookup=forbidden)


def test_a_job_names_its_compute() -> None:
    assert job_compute(None) == "serverless"
    assert job_compute("heavy") == "job-cluster:heavy"


def test_a_real_run_on_disallowed_compute_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "catalogs/main/sales/raw.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent(
            """
            from bricksmith.tasks import Task

            class Raw(Task):
                outputs = "raw_orders"

                def run(self, ctx):
                    ctx.write("raw_orders", [1])
            """
        ),
        encoding="utf-8",
    )
    write(tmp_path, POLICY)
    graph = load_graph(tmp_path)
    plan = build_plan(graph)
    io = InMemoryTableIO()
    with pytest.raises(ComputePolicyError, match="cluster:abc"):
        apply_plan(
            plan,
            graph,
            project_root=tmp_path,
            execution=ctx("prod", "cluster:abc"),
            table_io=io,
            origin_lookup=lambda _: "someone",
        )
    assert not io.tables
    apply_plan(
        plan, graph, project_root=tmp_path, execution=ctx("prod"), table_io=io, origin_lookup=lambda _: "someone"
    )
    assert io.tables


class Fake:
    def __init__(self, document: Mapping[str, object]) -> None:
        self.calls: list[list[str]] = []
        self.document = document

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        if args[:2] == ["bundle", "plan"]:
            return deploy.CliResult(0, json.dumps(self.document), "")
        return deploy.CliResult(0, "deployed", "")


CLUSTERED = (
    '[bundle.clusters.heavy]\nspark_version = "15.4.x-scala2.12"\nnode_type_id = "n2-standard-4"\n'
    '[jobs.a]\nselect = ["main.sales.raw"]\ncluster = "heavy"\n'
)


def deploy_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: str) -> tuple[Path, Fake]:
    bundle_project(tmp_path, jobs)
    config = (tmp_path / "bricksmith.toml").read_text(encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(config + "\n" + POLICY, encoding="utf-8")
    fake = Fake({"plan_version": 2, "plan": {"resources.jobs.a": {"action": "create"}}})
    monkeypatch.setattr(deploy, "run_cli", fake)
    monkeypatch.setattr(guard, "head_revision", lambda _: "r1")
    saved = tmp_path / "plan.json"
    args = ["--profile", "p", "--target", "prod", "bundle", "plan", "--project", str(tmp_path), "--save", str(saved)]
    assert main(args) == 0
    return saved, fake


def test_a_deploy_of_a_clustered_job_needs_an_origin_that_allows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved, fake = deploy_ready(tmp_path, monkeypatch, CLUSTERED)
    capsys.readouterr()
    apply_args = ["--profile", "p", "--target", "prod", "bundle", "apply", str(saved), "--apply"]
    monkeypatch.setattr(protection, "workspace_principal", lambda _: "laptop")
    assert main(apply_args) == 4
    assert "compute_not_allowed" in capsys.readouterr().err
    assert all(call[:2] != ["bundle", "deploy"] for call in fake.calls)
    monkeypatch.setattr(protection, "workspace_principal", lambda _: "svc-pipeline")
    assert main(apply_args) == 0
    assert fake.calls[-1][:2] == ["bundle", "deploy"]


def test_a_preview_never_checks_the_compute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved, _ = deploy_ready(tmp_path, monkeypatch, CLUSTERED)
    capsys.readouterr()
    monkeypatch.setattr(protection, "workspace_principal", forbidden)
    assert main(["--profile", "p", "--target", "prod", "bundle", "apply", str(saved)]) == 0
    assert "nothing deployed" in capsys.readouterr().out
