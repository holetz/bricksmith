"""The Genie doctor's six codes on synthetic agents with in-memory ports; no workspace."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import genie_doctor as doctor
from bricksmith.dab.genie import serialize
from bricksmith.dab.genie_quality import RemoteSpace
from bricksmith.dab.model import GeniePermission, GenieSpaceResource
from bricksmith.monitor.genie_cost import GenieBudget

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
BODY = {"data_sources": {"tables": [{"identifier": "main.sales.orders"}]}}
ANALYSTS = GeniePermission("CAN_RUN", group="analysts")
FULL = {("catalog", "main"): {"USE_CATALOG"}, ("schema", "main.sales"): {"USE_SCHEMA"},
        ("table", "main.sales.orders"): {"SELECT"}}  # fmt: skip


def resource(*permissions: GeniePermission, warehouse: str = "w1") -> GenieSpaceResource:
    return GenieSpaceResource(
        key="sales", title="Sales", warehouse_id=warehouse, serialized_space=serialize(BODY), permissions=permissions
    )


class FakeWorkspace:
    def __init__(
        self, spaces: list[RemoteSpace], states: dict[str, str] | None = None, *, listing: bool = True
    ) -> None:
        self._spaces = spaces
        self.states = states or {}
        self.listing = listing

    def spaces(self) -> list[RemoteSpace]:
        if not self.listing:
            msg = "403 forbidden"
            raise PermissionError(msg)
        return self._spaces

    def warehouse_state(self, warehouse_id: str) -> str | None:
        return self.states.get(warehouse_id)


class FakeGrants:
    def __init__(self, held: dict[tuple[str, str], set[str]]) -> None:
        self.held = held

    def privileges(self, securable_type: str, name: str, principal: str) -> frozenset[str] | None:  # noqa: ARG002
        found = self.held.get((securable_type, name))
        return None if found is None else frozenset(found)

    def warehouse_levels(self, warehouse_id: str, principal: str, identity: str) -> frozenset[str] | None:  # noqa: ARG002
        return frozenset({"CAN_USE"})


def by_code(checks: tuple[doctor.Check, ...]) -> dict[str, doctor.Check]:
    return {check.code: check for check in checks}


def store_run(history: Path, stamp: str, verdicts: dict[str, str]) -> None:
    history.mkdir(parents=True, exist_ok=True)
    payload = {"run_id": "r1", "status": "DONE", "verdicts": verdicts}
    (history / f"{stamp}-r1.json").write_text(json.dumps(payload), encoding="utf-8")


def healthy_workspace() -> FakeWorkspace:
    return FakeWorkspace([RemoteSpace("s1", "Sales")], {"w1": "RUNNING"})


def test_a_bare_run_proves_only_what_it_reads_and_names_what_is_missing() -> None:
    found = by_code(doctor.diagnose(resource(), healthy_workspace(), doctor.Inputs(), now=NOW))
    assert tuple(found) == doctor.CODES
    assert found["GD001"].status is doctor.Status.OK
    assert found["GD002"].status is doctor.Status.OK
    for code in ("GD003", "GD004", "GD005", "GD006"):
        assert found[code].status is doctor.Status.UNKNOWN
    assert "no benchmark history" in found["GD004"].detail


def test_gd001_fails_for_a_missing_ambiguous_or_unlistable_agent_and_skips_what_needs_the_id() -> None:
    gone = by_code(doctor.diagnose(resource(), FakeWorkspace([]), doctor.Inputs(), now=NOW))
    assert gone["GD001"].status is doctor.Status.FAILED
    assert gone["GD005"].status is doctor.Status.UNKNOWN
    twice = FakeWorkspace([RemoteSpace("s1", "Sales"), RemoteSpace("s2", "Sales")])
    assert (
        "2 deployed agents are titled"
        in by_code(doctor.diagnose(resource(), twice, doctor.Inputs(), now=NOW))["GD001"].detail
    )
    refused = FakeWorkspace([], listing=False)
    assert "cannot be listed" in by_code(doctor.diagnose(resource(), refused, doctor.Inputs(), now=NOW))["GD001"].detail
    pinned = doctor.diagnose(resource(), twice, doctor.Inputs(), space_id="s2", now=NOW)
    assert pinned[0].status is doctor.Status.OK


def test_gd002_a_stopped_unreadable_or_variable_warehouse_is_never_a_pass() -> None:
    def state(workspace: FakeWorkspace, warehouse: str = "w1") -> doctor.Check:
        return doctor.diagnose(resource(warehouse=warehouse), workspace, doctor.Inputs(), now=NOW)[1]

    stopped = FakeWorkspace([RemoteSpace("s1", "Sales")], {"w1": "STOPPED"})
    assert state(stopped).status is doctor.Status.FAILED
    assert state(FakeWorkspace([RemoteSpace("s1", "Sales")])).status is doctor.Status.UNKNOWN
    assert state(healthy_workspace(), "${var.wh}").status is doctor.Status.UNKNOWN


def test_gd003_reports_a_missing_grant_and_an_unreadable_one() -> None:
    def grants(held: dict[tuple[str, str], set[str]]) -> doctor.Check:
        inputs = doctor.Inputs(grants=FakeGrants(held))
        return doctor.diagnose(resource(ANALYSTS), healthy_workspace(), inputs, now=NOW)[2]

    assert grants(FULL).status is doctor.Status.OK
    assert grants({**FULL, ("table", "main.sales.orders"): set()}).status is doctor.Status.FAILED
    assert grants({k: v for k, v in FULL.items() if k[0] != "table"}).status is doctor.Status.UNKNOWN


def test_gd004_judges_the_age_and_the_pass_rate_of_the_latest_finished_run(tmp_path: Path) -> None:
    def bench(stamp: str, verdicts: dict[str, str]) -> doctor.Check:
        history = tmp_path / stamp
        store_run(history, stamp, verdicts)
        return doctor.diagnose(resource(), healthy_workspace(), doctor.Inputs(history=history), now=NOW)[3]

    assert bench("20261207T120000Z", {"a": "pass", "b": "pass"}).status is doctor.Status.OK
    old = bench("20261101T120000Z", {"a": "pass"})
    assert old.status is doctor.Status.FAILED
    assert "older than 14 day(s)" in old.detail
    low = bench("20261208T100000Z", {"a": "pass", "b": "fail", "c": "review"})
    assert low.status is doctor.Status.FAILED
    assert "below the pass rate 80%" in low.detail
    empty = doctor.diagnose(resource(), healthy_workspace(), doctor.Inputs(history=tmp_path / "none"), now=NOW)[3]
    assert empty.status is doctor.Status.UNKNOWN


def test_gd005_error_rate_counts_only_this_agent_in_the_window() -> None:
    def rows(failed: Sequence[object], *, other: bool = False) -> list[dict[str, Any]]:
        mine = [{"space_id": "s1", "created_at": "2026-12-07T10:00:00+00:00", "failed": f} for f in failed]
        noise = [{"space_id": "s2", "created_at": "2026-12-07T10:00:00+00:00", "failed": True}] * 5
        old = [{"space_id": "s1", "created_at": "2026-11-01T10:00:00+00:00", "failed": True}] * 5
        return [*mine, *old, *(noise if other else [])]

    def rate(data: list[dict[str, Any]]) -> doctor.Check:
        return doctor.diagnose(resource(), healthy_workspace(), doctor.Inputs(messages=data), now=NOW)[4]

    assert rate(rows([False] * 9 + ["false"], other=True)).status is doctor.Status.OK
    bad = rate(rows([True, "true", False, False]))
    assert bad.status is doctor.Status.FAILED
    assert "2 of 4" in bad.detail
    assert rate([]).status is doctor.Status.UNKNOWN


def test_gd006_budget_crossings_fail_and_missing_inputs_are_unknown() -> None:
    budget = GenieBudget("s1", 100.0)

    def used(spent: float, *, cost: bool = True, budgets: tuple[GenieBudget, ...] = (budget,)) -> doctor.Check:
        rows = [{"space_id": "s1", "usage_date": "2026-12-03", "list_cost": spent, "complete": True}] if cost else None
        inputs = doctor.Inputs(cost=rows, budgets=budgets)
        return doctor.diagnose(resource(), healthy_workspace(), inputs, now=NOW)[5]

    assert used(10).status is doctor.Status.OK
    crossed = used(85)
    assert crossed.status is doctor.Status.FAILED
    assert "80% threshold" in crossed.detail
    assert used(10, cost=False).status is doctor.Status.UNKNOWN
    assert used(10, budgets=()).status is doctor.Status.UNKNOWN


def test_failed_ignores_unknown() -> None:
    ok, unknown = doctor.Check("GD001", doctor.Status.OK, ""), doctor.Check("GD002", doctor.Status.UNKNOWN, "")
    assert not doctor.failed([ok, unknown])
    assert doctor.failed([ok, doctor.Check("GD003", doctor.Status.FAILED, "")])


def test_sdk_workspace_reads_the_state_as_text_and_a_refusal_as_none() -> None:
    def get(warehouse_id: str) -> Any:  # noqa: ANN401 - an SDK object
        if warehouse_id == "gone":
            raise RuntimeError(warehouse_id)
        return SimpleNamespace(state=SimpleNamespace(value="RUNNING")) if warehouse_id == "w1" else {"state": "STOPPED"}

    client = SimpleNamespace(warehouses=SimpleNamespace(get=get))
    workspace = doctor.SdkWorkspace(client)
    assert workspace.warehouse_state("w1") == "RUNNING"
    assert workspace.warehouse_state("w2") == "STOPPED"
    assert workspace.warehouse_state("gone") is None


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
def genie_doctor_declared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    for relative, text in {"catalogs/main/sales/orders.py": TASK, "genie/spaces.py": SPACES}.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    toml = '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/spaces.py"]\n'
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return tmp_path


def run_cli(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workspace: FakeWorkspace,
    *flags: str,
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(doctor, "connect", lambda context: (workspace, FakeGrants(FULL)))  # noqa: ARG005
    code = main(["--profile", "p", "--json", "bundle", "genie-doctor", "sales", "--project", str(root), *flags])
    return code, json.loads(capsys.readouterr().out)


def test_cli_exits_4_on_a_failed_check_and_names_every_code(
    genie_doctor_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stopped = FakeWorkspace([RemoteSpace("s1", "Sales")], {"w1": "STOPPED"})
    code, payload = run_cli(genie_doctor_declared, monkeypatch, capsys, stopped)
    assert code == 4
    assert [item["code"] for item in payload["checks"]] == list(doctor.CODES)
    assert payload["ok"] is False


def test_cli_exits_0_when_nothing_failed_even_with_unconfirmed_checks(
    genie_doctor_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = run_cli(genie_doctor_declared, monkeypatch, capsys, healthy_workspace())
    assert code == 0
    assert {item["status"] for item in payload["checks"]} == {"ok", "unknown"}


def test_cli_refuses_an_undeclared_agent(
    genie_doctor_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(doctor, "connect", lambda context: (healthy_workspace(), FakeGrants(FULL)))  # noqa: ARG005
    code = main(["--profile", "p", "bundle", "genie-doctor", "nope", "--project", str(genie_doctor_declared)])
    assert code != 0
    assert "no genie space 'nope'" in capsys.readouterr().err


def test_cli_from_tables_answers_the_message_and_budget_checks_from_the_usage_tables(
    genie_doctor_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    messages = [
        {"space_id": "s1", "created_at": now.isoformat(), "failed": "true" if i < 5 else "false"} for i in range(10)
    ]
    cost = [{"usage_date": now.date().isoformat(), "space_id": "s1", "list_cost": "85", "complete": "true"}]
    seen: list[str] = []

    class Runner:
        def run(self, statement: str, params: object = None) -> list[dict[str, Any]]:  # noqa: ARG002
            seen.append(statement)
            return messages if "`usage_messages`" in statement else cost

    folder = genie_doctor_declared / "catalogs" / "main" / "sales"
    for kind, name, extra in (
        ("messages", "usage_messages", ""),
        ("agent_cost", "usage_cost", '\n    usage_warehouses = ("w1",)'),
    ):
        (folder / f"{name}.py").write_text(
            "from bricksmith.tasks import GenieUsageTable\n\n\n"
            f"class {name.title().replace('_', '')}(GenieUsageTable):\n    usage = {kind!r}{extra}\n",
            encoding="utf-8",
        )
    toml = genie_doctor_declared / "bricksmith.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + "[genie.budgets.sales]\nmonthly = 100\n", encoding="utf-8")
    monkeypatch.setattr("bricksmith.monitor.cli.genie_runner", lambda _context, _warehouse: Runner())
    code, payload = run_cli(genie_doctor_declared, monkeypatch, capsys, healthy_workspace(), "--from-tables")
    states = {item["code"]: item["status"] for item in payload["checks"]}
    assert code == 4
    assert states["GD005"] == "failed"
    assert states["GD006"] == "failed"
    assert len(seen) == 2
    reject = main(["--profile", "p", "bundle", "genie-doctor", "sales", "--project", str(genie_doctor_declared),
                   "--from-tables", "--messages", "x.csv"])  # fmt: skip
    assert reject != 0
