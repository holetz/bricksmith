"""Protected targets are enforced by real runs and by ``bundle apply --apply`` (synthetic principals, no workspace)."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith import protection
from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.dab import deploy, guard
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.protection import OriginError
from bricksmith.runner import InMemoryTableIO, apply_plan, run_plan

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

TOML = '[targets.dev]\n\n[targets.prod]\nprotected = true\norigins = ["svc-pipeline"]\n'
NO_LOOKUP = "no identity lookup expected"
DOCUMENT: dict[str, Any] = {"plan_version": 2, "plan": {"resources.jobs.a": {"action": "create"}}}


def context(target: str | None, source: str = "argument") -> ExecutionContext:
    return ExecutionContext(environment="test", bundle_target=target, sources={"bundle_target": source})


def project(root: Path) -> None:
    path = root / "catalogs/main/sales/raw.py"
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
    (root / "bricksmith.toml").write_text(TOML, encoding="utf-8")


def test_a_run_from_an_undeclared_origin_writes_nothing(tmp_path: Path) -> None:
    project(tmp_path)
    graph = load_graph(tmp_path)
    plan = build_plan(graph)
    io = InMemoryTableIO()
    with pytest.raises(OriginError, match=r"declared origins: svc-pipeline"):
        apply_plan(
            plan, graph, project_root=tmp_path, execution=context("prod"), table_io=io, origin_lookup=lambda _: "me"
        )
    assert not io.tables


def test_a_run_from_a_declared_origin_writes(tmp_path: Path) -> None:
    project(tmp_path)
    graph = load_graph(tmp_path)
    io = InMemoryTableIO()
    report = apply_plan(
        build_plan(graph),
        graph,
        project_root=tmp_path,
        execution=context("prod"),
        table_io=io,
        origin_lookup=lambda _: "svc-pipeline",
    )
    assert report.ok
    assert io.tables


def test_an_unprotected_target_and_a_dry_run_need_no_identity(tmp_path: Path) -> None:
    project(tmp_path)
    graph = load_graph(tmp_path)
    plan = build_plan(graph)

    def forbidden(_: ExecutionContext) -> str:
        raise AssertionError(NO_LOOKUP)

    assert run_plan(
        plan, project_root=tmp_path, execution=context("dev"), table_io=InMemoryTableIO(), origin_lookup=forbidden
    ).ok
    report = run_plan(
        plan,
        project_root=tmp_path,
        execution=context("prod"),
        table_io=InMemoryTableIO(),
        dry_run=True,
        origin_lookup=forbidden,
    )
    assert report.dry_run


def test_a_protected_default_target_refuses_the_run(tmp_path: Path) -> None:
    project(tmp_path)
    graph = load_graph(tmp_path)
    with pytest.raises(Exception, match="cannot be a default"):
        run_plan(
            build_plan(graph),
            project_root=tmp_path,
            execution=context("prod", source="dotenv"),
            table_io=InMemoryTableIO(),
            origin_lookup=lambda _: "svc-pipeline",
        )


class Fake:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        if args[:2] == ["bundle", "plan"]:
            return deploy.CliResult(0, json.dumps(DOCUMENT), "")
        return deploy.CliResult(0, "deployed", "")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


def saved_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    monkeypatch.setattr(deploy, "run_cli", Fake())
    # The deploy guard has its own tests (tests/unit/dab/test_guard*.py); here only the origin is under test.
    monkeypatch.setattr(guard, "head_revision", lambda _: "r1")
    monkeypatch.setattr(guard, "check_deploy", lambda *_, **__: "r1")
    monkeypatch.setattr(guard, "write_marker", lambda *_, **__: None)
    saved = tmp_path / "plan.json"
    args = ["--profile", "p", "--target", "prod", "bundle", "plan", "--project", str(tmp_path), "--save", str(saved)]
    assert main(args) == 0
    return saved


def apply_args(saved: Path, *extra: str) -> list[str]:
    return ["--profile", "p", "--target", "prod", "bundle", "apply", str(saved), *extra]


def test_bundle_apply_refuses_an_undeclared_origin_and_deploys_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = saved_plan(tmp_path, monkeypatch)
    capsys.readouterr()
    fake = Fake()
    monkeypatch.setattr(deploy, "run_cli", fake)
    monkeypatch.setattr(protection, "workspace_principal", lambda _: "laptop-user")
    assert main(apply_args(saved, "--apply")) == 4
    err = capsys.readouterr().err
    assert "origin_not_authorized" in err
    assert "svc-pipeline" in err
    assert all(call[:2] != ["bundle", "deploy"] for call in fake.calls)


def test_bundle_apply_previews_without_an_identity_and_deploys_for_a_declared_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = saved_plan(tmp_path, monkeypatch)
    capsys.readouterr()
    fake = Fake()
    monkeypatch.setattr(deploy, "run_cli", fake)

    def forbidden(_: ExecutionContext) -> str:
        raise AssertionError(NO_LOOKUP)

    monkeypatch.setattr(protection, "workspace_principal", forbidden)
    assert main(apply_args(saved)) == 0
    assert "nothing deployed" in capsys.readouterr().out
    monkeypatch.setattr(protection, "workspace_principal", lambda _: "svc-pipeline")
    assert main(apply_args(saved, "--apply")) == 0
    assert fake.calls[-1][:2] == ["bundle", "deploy"]
