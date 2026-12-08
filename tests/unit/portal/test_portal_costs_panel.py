"""The ``costs`` panel over fake SQL results and a fake Jobs API: availability, summary, inbox, cache and routes."""

from __future__ import annotations

from concurrent.futures import wait
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.monitor.errors import MonitorError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.costs import CACHE_SECONDS, PANEL, STATEMENT_TIMEOUT, Costs, _bounded_runner, project_jobs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.test_portal_costs import DAILY, FAILED, FakeSql

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "k" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _job(job_id: int, name: str, bundle: str | None = "demo") -> SimpleNamespace:
    path = f"/Workspace/Users/x/.bundle/{bundle}/dev/state/metadata.json" if bundle else ""
    return SimpleNamespace(
        job_id=job_id, settings=SimpleNamespace(name=name, deployment=SimpleNamespace(metadata_file_path=path))
    )


class Jobs:
    def list(self, **_kwargs: object) -> list[SimpleNamespace]:
        return [
            _job(11, "load_orders"),
            _job(22, "build_marts"),
            _job(33, "other", "elsewhere"),
            _job(44, "loose", None),
        ]


class Point:
    def __init__(self, value: object) -> None:
        self.name, self.value = "costs", value

    def load(self) -> object:
        return self.value


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def sql() -> FakeSql:
    return FakeSql(DAILY, FAILED)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def panel(sql: FakeSql, clock: Clock) -> Costs:
    built: list[str] = []

    def factory(profile: str) -> SimpleNamespace:
        built.append(profile)
        return SimpleNamespace(jobs=Jobs())

    costs = Costs(factory, sdk=True, clock=clock, now=lambda: NOW, runner=lambda _client, _warehouse: sql)
    costs.built = built  # type: ignore[attr-defined]
    return costs


def _ctx(project: Path, profile: str | None = "free", warehouse: str | None = "wh1") -> PortalContext:
    return PortalContext(project, PortalConfig(profile=profile, warehouse=warehouse), identity="ana@example.com")


def _settled(app: Any) -> None:  # noqa: ANN401 - the Starlette app, whose state the portal hangs on
    """Make the panel list wait for every summary, however long the host takes, instead of for 0.25 s of wall clock."""
    app.state.portal.summaries.wait_for = lambda futures, _seconds: wait(futures)


def _budget(project: Path, body: str) -> None:
    (project / "bricksmith.toml").write_text(f"[ops.budgets]\n{body}\n", encoding="utf-8")


def test_the_module_panel_keeps_the_contract() -> None:
    assert check(PANEL) is None
    assert (PANEL.id, PANEL.section) == ("costs", "engineering")
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()


def test_without_a_profile_a_warehouse_or_the_sdk_the_panel_says_why(project: Path) -> None:
    assert "no Databricks profile" in str(Costs(sdk=True).available(_ctx(project, None)))
    assert "no SQL warehouse" in str(Costs(sdk=True).available(_ctx(project, warehouse=None)))
    assert "databricks-sdk is not installed" in str(Costs(sdk=False).available(_ctx(project)))
    assert Costs(sdk=True).available(_ctx(project)) is None


def test_the_project_jobs_are_the_bundles() -> None:
    jobs = project_jobs(SimpleNamespace(jobs=Jobs()), "demo")
    assert jobs == [(11, "load_orders"), (22, "build_marts")]
    assert len(project_jobs(SimpleNamespace(jobs=Jobs()), None)) == 4


def test_the_summary_is_ok_without_a_budget_and_says_what_was_spent(panel: Costs, project: Path) -> None:
    summary = panel.summary(_ctx(project))
    assert (summary.state, summary.waiting) == ("ok", 0)
    assert summary.text == (
        "54.0 DBU, 37.80 USD at list price in the last 30 days, no budget declared · 2 failed runs wasted 4.20 USD"
    )
    assert summary.source == "Databricks billing system tables"
    assert panel.inbox(_ctx(project)) == []


def test_the_summary_is_ok_within_budget(panel: Costs, project: Path) -> None:
    _budget(project, "max_monthly_dbus = 5000")
    summary = panel.summary(_ctx(project))
    assert (summary.state, "within budget" in summary.text) == ("ok", True)


def test_the_summary_is_attention_when_over_budget_and_the_inbox_carries_it(panel: Costs, project: Path) -> None:
    _budget(project, "max_monthly_cost = 30")
    ctx = _ctx(project)
    summary = panel.summary(ctx)
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert "over the budget of 30" in summary.text
    [item] = panel.inbox(ctx)
    assert (item.panel, item.id, item.kind, item.href, item.state) == (
        "costs",
        "budget-2026-12",
        "budget",
        "#/costs",
        "critical",
    )


def test_a_forecast_over_the_limit_is_attention_before_the_month_is_over(panel: Costs, project: Path) -> None:
    _budget(project, "max_monthly_cost = 100")
    summary = panel.summary(_ctx(project))
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert "forecast" in summary.text
    assert panel.inbox(_ctx(project))[0].state == "attention"


def test_an_overview_is_reused_inside_the_cache_window_and_read_again_after_it(
    panel: Costs, sql: FakeSql, clock: Clock, project: Path
) -> None:
    ctx = _ctx(project)
    first = panel.overview(ctx)
    assert (first["cached"], len(sql.calls)) == (False, 4)
    clock.now += 60
    again = panel.overview(ctx)
    assert (again["cached"], again["cache_age_seconds"], len(sql.calls)) == (True, 60, 4)
    assert panel.overview(ctx, fresh=True)["cached"] is False
    assert len(sql.calls) == 8
    clock.now += CACHE_SECONDS + 1
    assert panel.overview(ctx)["cached"] is False
    assert len(sql.calls) == 12
    assert panel.overview(ctx, 7)["days"] == 7  # another window is another read
    assert panel.built == ["free"]  # type: ignore[attr-defined]


def test_the_overview_names_the_scope_and_the_profile(panel: Costs, project: Path) -> None:
    found = panel.overview(_ctx(project))
    assert (found["profile"], found["bundle"], found["jobs"], found["warehouse"]) == ("free", "demo", 2, "wh1")
    assert found["portal_reads"]["statements"] == 4


def test_the_cli_names_the_profile(panel: Costs, project: Path) -> None:
    assert panel.describe(_ctx(project))["cli"].endswith("--profile free")
    assert panel.describe(_ctx(project, None))["cli"].endswith("--profile <profile>")


@pytest.fixture
def client(panel: Costs, project: Path) -> Iterator[TestClient]:
    registry = Registry.load(builtins=(), plugins=[Point(panel)])
    app = create_portal(
        registry, project=project, config=PortalConfig(profile="free", warehouse="wh1"), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    with TestClient(app, base_url=f"http://{HOST}") as found:
        yield found


def test_the_routes_serve_the_overview_and_the_screen(client: TestClient, sql: FakeSql) -> None:
    found = client.get("/api/panels/costs/overview", headers=BEARER)
    assert found.status_code == 200
    assert found.json()["totals"]["dbus"] == 54
    days = client.get("/api/panels/costs/overview?days=7&fresh=1", headers=BEARER).json()
    assert (days["days"], days["cached"]) == (7, False)
    junk = client.get("/api/panels/costs/overview?days=abc", headers=BEARER).json()
    assert junk["days"] == 30
    screen = client.get("/screens/costs.js", headers=BEARER)
    assert screen.status_code == 200
    assert "export default function CostsScreen" in screen.text
    assert len(sql.calls) >= 8


def test_a_panel_without_a_warehouse_is_unknown_with_the_reason(project: Path, panel: Costs) -> None:
    registry = Registry.load(builtins=(), plugins=[Point(panel)])
    app = create_portal(
        registry, project=project, config=PortalConfig(profile="free"), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    _settled(app)
    with TestClient(app, base_url=f"http://{HOST}") as found:
        rows: list[Any] = found.get("/api/panels", headers=BEARER).json()["panels"]
    [row] = [r for r in rows if r["id"] == "costs"]
    assert row["summary"]["state"] == "unknown"
    assert "no SQL warehouse" in row["summary"]["reason"]


def test_the_default_runner_bounds_every_statement() -> None:
    runner = _bounded_runner(SimpleNamespace(), "wh1")
    assert runner._timeout == STATEMENT_TIMEOUT == 120  # noqa: SLF001


def test_an_expired_statement_makes_the_panel_unknown_with_a_short_reason(project: Path, clock: Clock) -> None:
    class Expired:
        def run(self, *_: object, **__: object) -> list[dict[str, Any]]:
            msg = "stability sql: statement s1 timed out after 120 s and was cancelled"
            raise MonitorError(msg)

    panel = Costs(
        lambda _p: SimpleNamespace(jobs=Jobs()), sdk=True, clock=clock, now=lambda: NOW,
        runner=lambda _client, _warehouse: Expired(),
    )  # fmt: skip
    registry = Registry.load(builtins=(), plugins=[Point(panel)])
    app = create_portal(
        registry, project=project, config=PortalConfig(profile="free", warehouse="wh1"), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    _settled(app)
    with TestClient(app, base_url=f"http://{HOST}") as found:
        rows: list[Any] = found.get("/api/panels", headers=BEARER).json()["panels"]
    [row] = [r for r in rows if r["id"] == "costs"]
    assert row["summary"]["state"] == "unknown"
    assert row["summary"]["reason"] == (
        "the summary failed: billing query timed out after 120 s (cancelled); narrow the window or try again"
    )


def test_the_panel_list_summary_does_not_depend_on_the_deadline(project: Path, panel: Costs) -> None:
    registry = Registry.load(builtins=(), plugins=[Point(panel)])
    app = create_portal(
        registry, project=project, config=PortalConfig(profile="free", warehouse="wh1"), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    _settled(app)
    app.state.portal.summaries.panels_wait = 0.0  # a loaded host: the summary thread is late for any deadline
    with TestClient(app, base_url=f"http://{HOST}") as found:
        rows: list[Any] = found.get("/api/panels", headers=BEARER).json()["panels"]
    [row] = [r for r in rows if r["id"] == "costs"]
    assert (row["summary"]["state"], row["summary"].get("pending")) == ("ok", None)
