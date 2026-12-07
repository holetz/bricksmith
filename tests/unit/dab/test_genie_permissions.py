"""Genie space permissions declared as code: validation at render and the snapshot; no Spark, no workspace."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.dab import ResourceSet
from bricksmith.dab.adapter import genie_dict
from bricksmith.dab.genie import GeniePermission, GenieSpaceSpec, TableSource, render_space
from bricksmith.dab.jobs import Findings
from bricksmith.graph import load_graph

if TYPE_CHECKING:
    from pathlib import Path


def spec(**changes: Any) -> GenieSpaceSpec:  # noqa: ANN401 - field overrides for one declaration
    base: dict[str, Any] = {
        "key": "sales",
        "title": "Sales",
        "warehouse_id": "w1",
        "sources": (TableSource(identifier="main.sales.orders"),),
    }
    return GenieSpaceSpec(**{**base, **changes})


def render(root: Path, declaration: GenieSpaceSpec) -> tuple[Any, list[str]]:
    (root / "bricksmith.toml").write_text('[tasks]\nroot = "catalogs"\n', encoding="utf-8")
    (root / "catalogs").mkdir(exist_ok=True)
    findings = Findings()
    resource = render_space(declaration, load_graph(root), findings)
    return resource, [f"{item.code}: {item.message}" for item in findings.items]


ANALYSTS = GeniePermission("CAN_RUN", group="analysts")
OWNER = GeniePermission("CAN_MANAGE", user="owner@example.com")
REPORTER = GeniePermission("CAN_RUN", service_principal="00000000-0000-0000-0000-000000000001", api_caller=True)


def test_declared_permissions_reach_the_resource_sorted(tmp_path: Path) -> None:
    resource, errors = render(tmp_path, spec(permissions=(REPORTER, OWNER, ANALYSTS)))
    assert errors == []
    assert resource.permissions == (ANALYSTS, REPORTER, OWNER)


def test_a_space_without_permissions_renders_none(tmp_path: Path) -> None:
    resource, errors = render(tmp_path, spec())
    assert errors == []
    assert resource.permissions == ()


@pytest.mark.parametrize(
    ("permission", "needle"),
    [
        (GeniePermission("CAN_USE", group="analysts"), "level 'CAN_USE'"),
        (GeniePermission("CAN_RUN"), "exactly one of group, user and service_principal"),
        (GeniePermission("CAN_RUN", group="analysts", user="a@example.com"), "exactly one of"),
        (GeniePermission("CAN_RUN", group="analysts", api_caller=True), "only a service_principal calls the API"),
    ],
)
def test_invalid_permissions_are_findings(tmp_path: Path, permission: GeniePermission, needle: str) -> None:
    resource, errors = render(tmp_path, spec(permissions=(permission,)))
    assert resource is None
    assert len(errors) == 1
    assert errors[0].startswith("genie_permission: ")
    assert needle in errors[0]


def test_the_same_principal_twice_is_a_finding(tmp_path: Path) -> None:
    twice = (ANALYSTS, GeniePermission("CAN_EDIT", group="analysts"))
    resource, errors = render(tmp_path, spec(permissions=twice))
    assert resource is None
    assert errors == ["genie_permission: group 'analysts' is declared twice"]


def test_identity_principal_and_consumer() -> None:
    assert (ANALYSTS.identity, ANALYSTS.principal, ANALYSTS.consumer) == ("group", "analysts", True)
    assert (REPORTER.identity, REPORTER.api_caller) == ("service_principal", True)
    assert not GeniePermission("CAN_VIEW", user="viewer@example.com").consumer
    assert OWNER.consumer


def test_permissions_survive_a_snapshot_round_trip(tmp_path: Path) -> None:
    resource, _ = render(tmp_path, spec(permissions=(ANALYSTS, REPORTER)))
    snapshot = ResourceSet(genie_spaces=(resource,))
    assert ResourceSet.from_json(snapshot.to_json()) == snapshot


def test_an_old_snapshot_without_permissions_still_loads(tmp_path: Path) -> None:
    resource, _ = render(tmp_path, spec())
    data = ResourceSet(genie_spaces=(resource,)).to_dict()
    for item in data["genie_spaces"]:  # type: ignore[union-attr]
        item.pop("permissions")
    assert ResourceSet.from_dict(data).genie_spaces[0].permissions == ()


def test_genie_dict_renders_the_permissions_block(tmp_path: Path) -> None:
    resource, _ = render(tmp_path, spec(permissions=(OWNER, REPORTER, ANALYSTS)))
    assert genie_dict(resource)["permissions"] == [
        {"level": "CAN_RUN", "group_name": "analysts"},
        {"level": "CAN_RUN", "service_principal_name": "00000000-0000-0000-0000-000000000001"},
        {"level": "CAN_MANAGE", "user_name": "owner@example.com"},
    ]


def test_genie_dict_without_permissions_is_unchanged(tmp_path: Path) -> None:
    resource, _ = render(tmp_path, spec())
    assert "permissions" not in genie_dict(resource)


SPACE_FILE = """
from bricksmith.dab.genie import GeniePermission, GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",
    title="Sales",
    warehouse_id="w1",
    sources=(TableSource(identifier="main.sales.orders"),),
    permissions=(
        GeniePermission("CAN_RUN", group="analysts"),
        GeniePermission("CAN_MANAGE", service_principal="00000000-0000-0000-0000-000000000002"),
    ),
)
"""


def test_the_native_bundle_resource_carries_the_permissions(tmp_path: Path) -> None:
    pytest.importorskip("databricks.bundles")
    from databricks.bundles.core import Bundle  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    from bricksmith.dab import load_resources  # noqa: PLC0415

    (tmp_path / "catalogs").mkdir()
    (tmp_path / "genie").mkdir()
    (tmp_path / "genie" / "sales.py").write_text(SPACE_FILE, encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(
        '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/sales.py"]\n', encoding="utf-8"
    )
    native: Any = load_resources(Bundle(target="dev"), tmp_path)
    found = [item.as_dict() for item in native.genie_spaces["sales"].permissions]
    assert found == [
        {"level": "CAN_RUN", "group_name": "analysts"},
        {"level": "CAN_MANAGE", "service_principal_name": "00000000-0000-0000-0000-000000000002"},
    ]
