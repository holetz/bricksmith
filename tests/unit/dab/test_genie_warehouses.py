"""The Genie warehouse tags and budget policy check on synthetic spaces with an in-memory reader; no workspace."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import genie_warehouses as check
from bricksmith.dab.model import GenieSpaceResource
from bricksmith.dab.spec import GenieWarehouseSpec, load_settings
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

DECLARED = GenieWarehouseSpec(tags={"cost_center": "analytics", "owner": "genie"}, budget_policy="bp-1")


def space(key: str, warehouse: str) -> GenieSpaceResource:
    return GenieSpaceResource(key=key, title=key, warehouse_id=warehouse, serialized_space="{}")


class FakeReader:
    """Answers from a map of warehouse states; a missing warehouse reads as ``None``. Records every read."""

    def __init__(self, states: dict[str, check.WarehouseState]) -> None:
        self.states = states
        self.reads: list[str] = []

    def read(self, warehouse_id: str) -> check.WarehouseState | None:
        self.reads.append(warehouse_id)
        return self.states.get(warehouse_id)


def test_a_compliant_warehouse_passes_and_is_read_once() -> None:
    reader = FakeReader({"w1": check.WarehouseState({"cost_center": "analytics", "owner": "genie"}, "bp-1")})
    (found,) = check.check_warehouses([space("b", "w1"), space("a", "w1")], DECLARED, reader)
    assert found.status is check.Status.OK
    assert found.spaces == ("a", "b")
    assert reader.reads == ["w1"]


def test_missing_and_different_tags_and_a_different_policy_fail() -> None:
    reader = FakeReader({"w1": check.WarehouseState({"cost_center": "sales"}, "bp-9")})
    (found,) = check.check_warehouses([space("a", "w1")], DECLARED, reader)
    assert found.status is check.Status.FAILED
    assert found.findings == (
        "tag cost_center is 'sales', declared 'analytics'",
        "tag owner is missing (declared 'genie')",
        "budget policy is bp-9, declared bp-1",
    )


def test_what_cannot_be_confirmed_is_unknown_never_a_pass() -> None:
    reader = FakeReader({"w1": check.WarehouseState({"cost_center": "analytics", "owner": "genie"}, None)})
    spaces = [space("a", "w1"), space("b", "w-unreadable"), space("c", "${var.genie_warehouse}")]
    found = {item.warehouse: item for item in check.check_warehouses(spaces, DECLARED, reader)}
    assert set(found) == {"w1", "w-unreadable", "${var.genie_warehouse}"}
    assert {item.status for item in found.values()} == {check.Status.UNKNOWN}
    assert "could not confirm bp-1" in found["w1"].unknown[0]
    assert "${var.genie_warehouse}" not in reader.reads


def test_tags_only_declaration_ignores_the_policy() -> None:
    reader = FakeReader({"w1": check.WarehouseState({"owner": "genie"}, None)})
    (found,) = check.check_warehouses([space("a", "w1")], GenieWarehouseSpec(tags={"owner": "genie"}), reader)
    assert found.status is check.Status.OK


def test_sdk_adapter_reads_custom_tags_and_the_effective_policy() -> None:
    tags = SimpleNamespace(custom_tags=[SimpleNamespace(key="owner", value="genie")])
    raw = SimpleNamespace(tags=tags, effective_budget_policy_id="bp-1", budget_policy_id=None)

    def get(warehouse_id: str) -> Any:  # noqa: ANN401 - an SDK object
        if warehouse_id == "gone":
            raise RuntimeError(warehouse_id)
        return raw if warehouse_id == "w1" else SimpleNamespace(tags=None)

    reader = check.SdkWarehouses(SimpleNamespace(warehouses=SimpleNamespace(get=get)))
    assert reader.read("w1") == check.WarehouseState({"owner": "genie"}, "bp-1")
    assert reader.read("w2") == check.WarehouseState({}, None)
    assert reader.read("gone") is None


def test_settings_read_the_declaration(tmp_path: Path) -> None:
    toml = '[bundle.genie_warehouses]\nbudget_policy = "bp-1"\n[bundle.genie_warehouses.tags]\nowner = "genie"\n'
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    assert load_settings(tmp_path).genie_warehouses == GenieWarehouseSpec({"owner": "genie"}, "bp-1")
    (tmp_path / "bricksmith.toml").write_text("[bundle.genie_warehouses]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="declare tags, budget_policy or both"):
        load_settings(tmp_path)
    (tmp_path / "bricksmith.toml").write_text('[bundle.genie_warehouses]\npolicy = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown key"):
        load_settings(tmp_path)
    (tmp_path / "bricksmith.toml").write_text("[bundle]\n", encoding="utf-8")
    assert load_settings(tmp_path).genie_warehouses is None


SPACES = """
from bricksmith.dab.genie import GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(key="sales", title="Sales", warehouse_id="w1", sources=(TableSource(task="main.sales.orders"),))
"""

TASK = """
from bricksmith.tasks import Task
class Orders(Task):
    outputs = "orders"
    def run(self, ctx): ...
"""


@pytest.fixture
def genie_warehouses_declared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    for relative, text in {"catalogs/main/sales/orders.py": TASK, "genie/spaces.py": SPACES}.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    toml = '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/spaces.py"]\n'
    toml += '[bundle.genie_warehouses]\nbudget_policy = "bp-1"\n[bundle.genie_warehouses.tags]\nowner = "genie"\n'
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return tmp_path


def run_cli(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], reader: FakeReader, *flags: str
) -> tuple[int, str]:
    monkeypatch.setattr(check, "connect", lambda context: reader)  # noqa: ARG005
    code = main(["--profile", "p", "bundle", "genie-warehouses", "--project", str(root), *flags])
    return code, capsys.readouterr().out


def test_cli_fails_on_a_missing_tag(
    genie_warehouses_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run_cli(
        genie_warehouses_declared, monkeypatch, capsys, FakeReader({"w1": check.WarehouseState({}, "bp-1")}), "--json"
    )
    assert code == 4
    [found] = json.loads(out)["warehouses"]
    assert found["status"] == "failed"
    assert found["spaces"] == ["sales"]


def test_cli_reports_an_unconfirmed_policy_without_failing(
    genie_warehouses_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reader = FakeReader({"w1": check.WarehouseState({"owner": "genie"}, None)})
    code, out = run_cli(genie_warehouses_declared, monkeypatch, capsys, reader)
    assert code == 0
    assert "warehouse w1 (sales): unknown" in out
    assert out.rstrip().endswith("failed: 0, unconfirmed: 1; nothing was changed")


def test_cli_without_a_declaration_needs_no_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bricksmith.toml").write_text('[tasks]\nroot = "catalogs"\n', encoding="utf-8")
    monkeypatch.setattr(check, "connect", lambda context: pytest.fail("no workspace"))  # noqa: ARG005
    assert main(["--profile", "p", "bundle", "genie-warehouses", "--project", str(tmp_path)]) == 0
    assert "nothing to check" in capsys.readouterr().out
