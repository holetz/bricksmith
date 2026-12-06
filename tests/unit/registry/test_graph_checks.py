"""``registry check --project``: the task graph checked against the registry and the naming rules."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG
from bricksmith.graph import load_graph
from bricksmith.registry import default_preset, parse_preset, parse_registry, run_check

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

REGISTRY = """
version = 1
[[columns]]
name = "order_id"
type = "bigint"
description = "Order key."
[[columns]]
name = "amount"
type = "decimal(18,2)"
description = "Amount."
[[columns]]
name = "status"
type = "string"
description = "Status."
[tables."main.sales.orders"]
grain = ["order_id"]
[tables."main.sales.orders".columns.order_id]
[tables."main.sales.orders".columns.amount]
"""
CLEAN = """
    from bricksmith.tasks import OverwriteTable

    class Orders(OverwriteTable):
        schema = {"order_id": {"registry": True}, "amount": "decimal(18,2)"}

        def build(self, ctx):
            return None
"""
BROKEN = """
    from bricksmith.tasks import OverwriteTable

    class SalesOrders(OverwriteTable):
        schema = {"order_id": "string", "BadName": "string", "ghost": "bigint", "status": {"registry": "nope"}}

        def build(self, ctx):
            return None
"""
OTHER = """
    from bricksmith.tasks import OverwriteTable

    class Items(OverwriteTable):
        schema = {"ghost": "string", "order_id": "bigint"}

        def build(self, ctx):
            return None
"""


def _project(root: Path, **files: str) -> Path:
    (root / "bricksmith.toml").write_text("", encoding="utf-8")
    (root / "registry").mkdir()
    (root / "registry/columns.toml").write_text(REGISTRY, encoding="utf-8")
    for name, text in files.items():
        path = root / "catalogs/main/sales" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def _ids(root: Path, preset: object | None = None) -> dict[str, str]:
    import tomllib  # noqa: PLC0415

    registry = parse_registry(tomllib.loads((root / "registry/columns.toml").read_text(encoding="utf-8")))
    report = run_check(registry, preset or default_preset(), graph=load_graph(root))  # pyright: ignore[reportArgumentType]
    return {f.id: f.severity for f in report.findings}


def test_a_clean_project_reports_nothing_for_the_graph(tmp_path: Path) -> None:
    ids = _ids(_project(tmp_path, orders=CLEAN))
    assert not [i for i in ids if i.startswith(("graph.", "naming.", "registry.type", "registry.column_unregistered"))]


def test_every_graph_rule_fires_on_a_broken_project(tmp_path: Path) -> None:
    ids = _ids(_project(tmp_path, orders=CLEAN, sales_orders=BROKEN, items=OTHER))
    assert ids["registry.type_mismatch:main.sales.sales_orders.order_id"] == "error"
    assert ids["registry.column_unregistered:main.sales.sales_orders.ghost"] == "warning"
    assert ids["registry.reference_unknown:main.sales.sales_orders.status"] == "error"
    assert ids["registry.type_conflict:ghost"] == "error"
    assert ids["registry.type_conflict:order_id"] == "error"
    assert ids["naming.redundant_word:main.sales.sales_orders"] == "error"
    assert ids["naming.case:column:BadName"] == "error"


def test_table_names_and_severity_come_from_the_preset(tmp_path: Path) -> None:
    root = _project(tmp_path, orders=CLEAN, sales_orders=BROKEN)
    preset = parse_preset(
        {
            "version": 1,
            "scopes": {"table": {"case": "snake", "prefixes": ["fact_"]}},
            "severity": {"naming.redundant_word": "off"},
        }
    )
    ids = _ids(root, preset)
    assert "naming.prefix:table:orders" in ids
    assert not [i for i in ids if i.startswith("naming.redundant_word")]


def test_an_invalid_graph_is_reported_not_skipped(tmp_path: Path) -> None:
    broken = BROKEN.replace("OverwriteTable", "OverwriteTable, ")  # a syntax error in the task module
    ids = _ids(_project(tmp_path, bad=broken))
    assert [i for i in ids if i.startswith("graph.invalid:")]


def test_the_command_fails_with_findings_and_is_unchanged_without_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, sales_orders=BROKEN)
    base = ["registry", "check", "--registry", str(root / "registry/columns.toml"), "--baseline", str(root / "b.json")]
    assert main([*base, "--json"]) in (0, 4)
    without = json.loads(capsys.readouterr().out)
    code = main([*base, "--project", str(root), "--json"])
    with_graph = json.loads(capsys.readouterr().out)
    assert code != 0
    assert not [f for f in without["findings"] if f["rule"].startswith("graph.")]
    assert {f["rule"] for f in with_graph["findings"]} >= {"registry.type_mismatch", "registry.reference_unknown"}


def test_project_must_hold_a_project_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "registry").mkdir()
    (tmp_path / "registry/columns.toml").write_text(REGISTRY, encoding="utf-8")
    argv = ["registry", "check", "--registry", str(tmp_path / "registry/columns.toml"), "--project", str(tmp_path)]
    assert main(argv) == EXIT_CONFIG
    assert "bricksmith.toml not found" in capsys.readouterr().err
