"""``run plan`` resolves the read fallback for a target that declares it; a reviewed plan never probes again."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK
from bricksmith.plan import StaticInspector
from bricksmith.runner import service

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from bricksmith.context import ExecutionContext

TASKS = {
    "catalogs/core/sales/orders.py": """
        from bricksmith.tasks import Task

        class Orders(Task):
            def run(self, ctx): ...
    """,
    "catalogs/core/sales/totals.py": """
        from bricksmith.tasks import Task

        class Totals(Task):
            reads = "orders"
            def run(self, ctx):
                ctx.write("totals", ctx.read("orders"))
    """,
}

TOML = """
[targets.dev]
schema_prefix = "{user}_"
read_fallback = ["prod"]

[targets.prod]
"""


def project(root: Path) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    return root


def plan_args(root: Path, *extra: str) -> list[str]:
    return ["run", "plan", "--project", str(root), "--task", "core.sales.totals", "--no-upstream", *extra]


def test_run_plan_binds_the_unbuilt_read_to_the_prod_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    monkeypatch.setenv("BRICKSMITH_USER", "ana")
    seen: list[str | None] = []

    def factory(context: ExecutionContext) -> StaticInspector:
        seen.append(context.bundle_target)
        return StaticInspector.of(["core.sales.orders"])

    monkeypatch.setattr(service, "inspector_factory", factory)
    out = tmp_path / "plan.json"
    assert main([*plan_args(root, "--target", "dev", "--out", str(out)), "--json"]) == EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    entry = next(e for e in plan["entries"] if e["task_id"] == "core.sales.totals")
    assert entry["reads"] == [{"kind": "data", "level": "prod", "physical": "core.sales.orders", "reference": "orders"}]
    assert [t["physical"] for t in entry["targets"]] == ["core.ana_sales.totals"]
    assert plan["selection"]["fallback"] == {"core.sales.orders": "prod"}
    assert plan["issues"] == []
    assert seen == ["dev"]

    assert main(plan_args(root, "--target", "dev")) == EXIT_OK
    assert "<- core.sales.orders (read from prod)" in capsys.readouterr().out

    def refuse(_: ExecutionContext) -> StaticInspector:
        msg = "a reviewed plan must not probe the workspace"
        raise AssertionError(msg)

    monkeypatch.setattr(service, "inspector_factory", refuse)
    code = main(["run", "apply", "--project", str(root), "--target", "dev", "--plan", str(out), "--dry-run"])
    assert code == EXIT_OK


def test_a_target_without_fallback_never_builds_an_inspector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)

    def refuse(_: ExecutionContext) -> StaticInspector:
        msg = "no read_fallback, no probe"
        raise AssertionError(msg)

    monkeypatch.setattr(service, "inspector_factory", refuse)
    main([*plan_args(root, "--target", "prod"), "--json"])
    plan = json.loads(capsys.readouterr().out)
    assert {i["code"] for i in plan["issues"]} == {"missing_upstream"}
    assert "fallback" not in plan["selection"]


def test_a_three_level_chain_with_work_item_and_variant_names_resolves_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    (root / "bricksmith.toml").write_text(
        textwrap.dedent(
            """
            [targets.dev]
            schema_prefix = "{workitem}_"
            read_fallback = ["variant", "prod"]

            [targets.variant]
            schema_prefix = "{workitem}_{variant}_"

            [targets.prod]
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BRICKSMITH_WORKITEM", "WI-7")
    monkeypatch.setenv("BRICKSMITH_VARIANT", "blue")
    monkeypatch.setattr(
        service, "inspector_factory", lambda _: StaticInspector.of(["core.wi_7_blue_sales.orders", "core.sales.orders"])
    )
    assert main([*plan_args(root, "--target", "dev"), "--json"]) == EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    entry = next(e for e in plan["entries"] if e["task_id"] == "core.sales.totals")
    assert entry["reads"] == [
        {"kind": "data", "level": "variant", "physical": "core.wi_7_blue_sales.orders", "reference": "orders"}
    ]
    assert [t["physical"] for t in entry["targets"]] == ["core.wi_7_sales.totals"]
    assert plan["selection"]["fallback"] == {"core.sales.orders": "variant"}

    assert main(plan_args(root, "--target", "dev")) == EXIT_OK
    assert "<- core.wi_7_blue_sales.orders (read from variant)" in capsys.readouterr().out
