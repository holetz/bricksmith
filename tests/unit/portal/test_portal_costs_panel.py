"""The ``costs`` panel over fake SQL results and a fake Jobs API: availability, summary, inbox, cache and routes."""

from __future__ import annotations

from concurrent.futures import wait
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.monitor.errors import MonitorError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Partial, PortalContext, check
from bricksmith.portal.panels.costs import CACHE_SECONDS, PANEL, STATEMENT_TIMEOUT, Costs, _bounded_runner, project_jobs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.test_portal_costs import DAILY, FAILED, FakeSql

if TYPE_CHECKING:
    from collections.abc import Iterator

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
def portal_costs_panel_project(tmp_path: Path) -> Path:
    (tmp_path / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def portal_costs_panel_sql() -> FakeSql:
    return FakeSql(DAILY, FAILED)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def portal_costs_panel_panel(portal_costs_panel_sql: FakeSql, clock: Clock) -> Costs:
    built: list[str] = []

    def factory(profile: str) -> SimpleNamespace:
        built.append(profile)
        return SimpleNamespace(jobs=Jobs())

    costs = Costs(
        factory, sdk=True, clock=clock, now=lambda: NOW, runner=lambda _client, _warehouse: portal_costs_panel_sql
    )
    costs.built = built  # type: ignore[attr-defined]
    return costs


def _ctx(
    portal_costs_panel_project: Path, profile: str | None = "free", warehouse: str | None = "wh1"
) -> PortalContext:
    return PortalContext(
        portal_costs_panel_project, PortalConfig(profile=profile, warehouse=warehouse), identity="ana@example.com"
    )


def _settled(app: Any) -> None:  # noqa: ANN401 - the Starlette app, whose state the portal hangs on
    """Make the panel list wait for every summary, however long the host takes, instead of for 0.25 s of wall clock."""
    app.state.portal.summaries.wait_for = lambda futures, _seconds: wait(futures)


def _budget(portal_costs_panel_project: Path, body: str) -> None:
    (portal_costs_panel_project / "bricksmith.toml").write_text(f"[ops.budgets]\n{body}\n", encoding="utf-8")


def test_the_module_panel_keeps_the_contract() -> None:
    assert check(PANEL) is None
    assert (PANEL.id, PANEL.section) == ("costs", "engineering")
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()


@pytest.fixture
def portal_costs_panel_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Define the profile the tests declare: a wrong one is said before a missing warehouse."""
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))


@pytest.mark.usefixtures("portal_costs_panel_profile")
def test_without_a_profile_a_warehouse_or_the_sdk_the_panel_says_why(portal_costs_panel_project: Path) -> None:
    assert "no Databricks profile" in str(Costs(sdk=True).available(_ctx(portal_costs_panel_project, None)))
    assert "no SQL warehouse" in str(Costs(sdk=True).available(_ctx(portal_costs_panel_project, warehouse=None)))
    assert "databricks-sdk is not installed" in str(Costs(sdk=False).available(_ctx(portal_costs_panel_project)))
    assert Costs(sdk=True).available(_ctx(portal_costs_panel_project)) is None


def test_the_project_jobs_are_the_bundles() -> None:
    jobs = project_jobs(SimpleNamespace(jobs=Jobs()), "demo")
    assert jobs == [(11, "load_orders"), (22, "build_marts")]
    assert len(project_jobs(SimpleNamespace(jobs=Jobs()), None)) == 4


def test_the_summary_is_ok_without_a_budget_and_says_what_was_spent(
    portal_costs_panel_panel: Costs, portal_costs_panel_project: Path
) -> None:
    summary = portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project))
    assert (summary.state, summary.waiting) == ("ok", 0)
    assert summary.text == (
        "54.0 DBU, 37.80 USD at list price in the last 30 days, no budget declared · 2 failed runs wasted 4.20 USD, "
        "1 failed run not billed"
    )
    assert summary.source == "Databricks billing system tables"
    assert portal_costs_panel_panel.inbox(_ctx(portal_costs_panel_project)) == []


def test_the_summary_is_ok_within_budget(portal_costs_panel_panel: Costs, portal_costs_panel_project: Path) -> None:
    _budget(portal_costs_panel_project, "max_monthly_dbus = 5000")
    summary = portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project))
    assert (summary.state, "within budget" in summary.text) == ("ok", True)


def test_the_summary_is_attention_when_over_budget_and_the_inbox_carries_it(
    portal_costs_panel_panel: Costs, portal_costs_panel_project: Path
) -> None:
    _budget(portal_costs_panel_project, "max_monthly_cost = 30")
    ctx = _ctx(portal_costs_panel_project)
    summary = portal_costs_panel_panel.summary(ctx)
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert "over the budget of 30" in summary.text
    [item] = portal_costs_panel_panel.inbox(ctx)
    assert (item.panel, item.id, item.kind, item.href, item.state) == (
        "costs",
        "budget-2026-12",
        "budget",
        "#/costs",
        "critical",
    )


UNPRICED = [{**r, "currency": None, "cost": "0", "unpriced_dbus": r["dbus"]} for r in DAILY]


@pytest.mark.parametrize(
    ("body", "daily", "state", "text"),
    [
        ("max_monthly_cost = 30", UNPRICED, "unknown", "money limit not measured: no list price"),
        ("max_monthly_cost = 30", [], "unknown", "money limit not measured: no usage billed"),
        (
            "max_monthly_cost = 30\nmax_monthly_dbus = 5000", UNPRICED, "unknown",
            "DBU within budget, money limit not measured: no list price",
        ),
        ("max_monthly_cost = 30\nmax_monthly_dbus = 40", UNPRICED, "attention", "over the budget of 40"),
        ("max_monthly_dbus = 5000", UNPRICED, "ok", "within budget"),
    ],
)  # fmt: skip
def test_a_money_limit_with_nothing_priced_is_not_measured(  # noqa: PLR0913, PLR0917 - the case and the fixtures
    portal_costs_panel_panel: Costs, portal_costs_panel_sql: FakeSql, portal_costs_panel_project: Path,
    body: str, daily: list[dict[str, Any]], state: str, text: str,
) -> None:  # fmt: skip
    portal_costs_panel_sql.daily, portal_costs_panel_sql.failed = daily, []
    _budget(portal_costs_panel_project, body)
    summary = portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project))
    assert (summary.state, text in summary.text) == (state, True), summary.text
    assert summary.partial == ("cost" in body)
    if "cost" in body:
        assert "within budget" not in summary.text.replace("DBU within budget", "")


@pytest.mark.parametrize(
    ("daily", "failed", "said"),
    [
        (UNPRICED, [], "54.0 DBU, no list price in the last 30 days"),
        (
            DAILY, [{**FAILED[0], "currency": "USD"}, {**FAILED[0], "currency": "EUR", "cost": "1", "dbus": "1"}],
            "1 failed run wasted at least 4.20 USD",
        ),
    ],
)  # fmt: skip
def test_the_summary_words_what_the_money_leaves_out(  # noqa: PLR0913, PLR0917 - the case and the fixtures
    portal_costs_panel_panel: Costs, portal_costs_panel_sql: FakeSql, portal_costs_panel_project: Path,
    daily: list[dict[str, Any]], failed: list[dict[str, Any]], said: str,
) -> None:  # fmt: skip
    portal_costs_panel_sql.daily, portal_costs_panel_sql.failed = daily, failed
    assert said in portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project)).text


def test_a_month_with_no_price_is_not_a_money_budget_of_zero(
    portal_costs_panel_panel: Costs, portal_costs_panel_sql: FakeSql, portal_costs_panel_project: Path
) -> None:
    portal_costs_panel_sql.daily = [
        {**DAILY[4]},  # November, priced in USD
        {**DAILY[2], "currency": None, "cost": "0", "unpriced_dbus": "20"},
    ]
    portal_costs_panel_sql.failed = []
    _budget(portal_costs_panel_project, "max_monthly_cost = 30")
    summary = portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project))
    assert (summary.state, "money limit not measured: no list price in USD" in summary.text) == ("unknown", True)


def test_without_a_job_the_summary_says_nothing_was_read(
    portal_costs_panel_panel: Costs, portal_costs_panel_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Jobs, "list", lambda *_a, **_k: [])
    _budget(portal_costs_panel_project, "max_monthly_cost = 30")
    summary = portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project))
    assert (summary.state, summary.text, summary.partial) == (
        "ok",
        "no job of this project was found, so no spend or budget was read",
        True,
    )
    (portal_costs_panel_project / "bricksmith.toml").unlink()
    assert not portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project)).partial


@pytest.mark.parametrize("body", ["", "max_monthly_cost = 10000", "max_monthly_dbus = 10000"])
@pytest.mark.parametrize("count", [2, 51], ids=["whole", "capped"])
def test_the_summary_is_partial_only_while_a_declared_budget_cannot_be_measured(
    portal_costs_panel_project: Path, count: int, body: str
) -> None:
    if body:
        _budget(portal_costs_panel_project, body)
    summary = _many(count, FakeSql(DAILY, FAILED)).summary(_ctx(portal_costs_panel_project))
    assert summary.partial == bool(body and count > 50)


@pytest.mark.parametrize("body", ["", "max_monthly_cost = 30", "max_monthly_cost = 30\nmax_monthly_dbus = 40"])
def test_the_panel_list_carries_the_floor_of_an_unmeasured_budget(
    portal_costs_panel_panel: Costs, portal_costs_panel_sql: FakeSql, portal_costs_panel_project: Path, body: str
) -> None:
    portal_costs_panel_sql.daily, portal_costs_panel_sql.failed = UNPRICED, []
    if body:
        _budget(portal_costs_panel_project, body)
    registry = Registry([portal_costs_panel_panel])
    aggregate = registry.aggregate(_ctx(portal_costs_panel_project))
    (row,) = [r for r in aggregate["panels"] if r["id"] == "costs"]
    assert (row["partial"], row["unread"], row["waiting"]) == (bool(body), False, int("dbus" in body))


def test_a_forecast_over_the_limit_is_attention_before_the_month_is_over(
    portal_costs_panel_panel: Costs, portal_costs_panel_project: Path
) -> None:
    _budget(portal_costs_panel_project, "max_monthly_cost = 100")
    summary = portal_costs_panel_panel.summary(_ctx(portal_costs_panel_project))
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert "forecast" in summary.text
    assert portal_costs_panel_panel.inbox(_ctx(portal_costs_panel_project))[0].state == "attention"


def test_an_overview_is_reused_inside_the_cache_window_and_read_again_after_it(
    portal_costs_panel_panel: Costs, portal_costs_panel_sql: FakeSql, clock: Clock, portal_costs_panel_project: Path
) -> None:
    ctx = _ctx(portal_costs_panel_project)
    first = portal_costs_panel_panel.overview(ctx)
    assert (first["cached"], len(portal_costs_panel_sql.calls)) == (False, 4)
    clock.now += 60
    again = portal_costs_panel_panel.overview(ctx)
    assert (again["cached"], again["cache_age_seconds"], len(portal_costs_panel_sql.calls)) == (True, 60, 4)
    assert portal_costs_panel_panel.overview(ctx, fresh=True)["cached"] is False
    assert len(portal_costs_panel_sql.calls) == 8
    clock.now += CACHE_SECONDS + 1
    assert portal_costs_panel_panel.overview(ctx)["cached"] is False
    assert len(portal_costs_panel_sql.calls) == 12
    assert portal_costs_panel_panel.overview(ctx, 7)["days"] == 7  # another window is another read
    assert portal_costs_panel_panel.built == ["free"]  # type: ignore[attr-defined]


def test_the_overview_names_the_scope_and_the_profile(
    portal_costs_panel_panel: Costs, portal_costs_panel_project: Path
) -> None:
    found = portal_costs_panel_panel.overview(_ctx(portal_costs_panel_project))
    assert (found["profile"], found["bundle"], found["jobs"], found["warehouse"]) == ("free", "demo", 2, "wh1")
    assert found["portal_reads"]["statements"] == 4


@pytest.mark.usefixtures("portal_costs_panel_profile")
def test_the_cli_names_the_profile(portal_costs_panel_panel: Costs, portal_costs_panel_project: Path) -> None:
    assert portal_costs_panel_panel.describe(_ctx(portal_costs_panel_project))["cli"].endswith("--profile free")
    assert portal_costs_panel_panel.describe(_ctx(portal_costs_panel_project, None))["cli"].endswith(
        "--profile <profile>"
    )


@pytest.fixture
def portal_costs_panel_client(
    portal_costs_panel_panel: Costs, portal_costs_panel_project: Path
) -> Iterator[TestClient]:
    registry = Registry.load(builtins=(), plugins=[Point(portal_costs_panel_panel)])
    app = create_portal(
        registry,
        project=portal_costs_panel_project,
        config=PortalConfig(profile="free", warehouse="wh1"),
        allowed_hosts=(HOST,),
        session=Session(TOKEN),
        access=Access(local_author="ana@example.com"),
    )
    with TestClient(app, base_url=f"http://{HOST}") as found:
        yield found


def test_the_routes_serve_the_overview_and_the_screen(
    portal_costs_panel_client: TestClient, portal_costs_panel_sql: FakeSql
) -> None:
    found = portal_costs_panel_client.get("/api/panels/costs/overview", headers=BEARER)
    assert found.status_code == 200
    assert found.json()["totals"]["dbus"] == 54
    days = portal_costs_panel_client.get("/api/panels/costs/overview?days=7&fresh=1", headers=BEARER).json()
    assert (days["days"], days["cached"]) == (7, False)
    junk = portal_costs_panel_client.get("/api/panels/costs/overview?days=abc", headers=BEARER).json()
    assert junk["days"] == 30
    screen = portal_costs_panel_client.get("/screens/costs.js", headers=BEARER)
    assert screen.status_code == 200
    assert "export default function CostsScreen" in screen.text
    assert len(portal_costs_panel_sql.calls) >= 8


@pytest.mark.usefixtures("portal_costs_panel_profile")
def test_a_panel_without_a_warehouse_is_unknown_with_the_reason(
    portal_costs_panel_project: Path, portal_costs_panel_panel: Costs
) -> None:
    registry = Registry.load(builtins=(), plugins=[Point(portal_costs_panel_panel)])
    app = create_portal(
        registry, project=portal_costs_panel_project, config=PortalConfig(profile="free"), allowed_hosts=(HOST,),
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


def test_an_expired_statement_makes_the_panel_unknown_with_a_short_reason(
    portal_costs_panel_project: Path, clock: Clock
) -> None:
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
        registry,
        project=portal_costs_panel_project,
        config=PortalConfig(profile="free", warehouse="wh1"),
        allowed_hosts=(HOST,),
        session=Session(TOKEN),
        access=Access(local_author="ana@example.com"),
    )
    _settled(app)
    with TestClient(app, base_url=f"http://{HOST}") as found:
        rows: list[Any] = found.get("/api/panels", headers=BEARER).json()["panels"]
    [row] = [r for r in rows if r["id"] == "costs"]
    assert row["summary"]["state"] == "unknown"
    assert row["summary"]["reason"] == (
        "the summary failed: billing query timed out after 120 s (cancelled); narrow the window or try again"
    )


@pytest.mark.parametrize(
    ("manifest", "result", "said"),
    [
        ({"truncated": True}, {}, "more than one read holds"),
        ({"total_chunk_count": 2}, {}, "1 of 2 chunks"),
        ({}, {"next_chunk_index": 1}, "chunk 1 of its result could not be read"),
    ],
)
def test_a_result_that_cannot_be_read_whole_shows_no_figure(
    portal_costs_panel_project: Path, manifest: dict[str, Any], result: dict[str, Any], said: str
) -> None:
    response = SimpleNamespace(
        statement_id="s1",
        status=SimpleNamespace(state="SUCCEEDED", error=None),
        manifest=SimpleNamespace(schema=None, **manifest),
        result=SimpleNamespace(data_array=[], **result),
    )
    client = SimpleNamespace(jobs=Jobs(), statement_execution=SimpleNamespace(execute_statement=lambda **_: response))

    def runner(found: object, warehouse: str) -> object:
        built = _bounded_runner(found, warehouse)
        built._parameter = lambda name, value: (name, value)  # noqa: SLF001 - no SDK object in this test
        return built

    panel = Costs(lambda _profile: client, sdk=True, now=lambda: NOW, runner=runner)
    with pytest.raises(MonitorError, match=said):
        panel.summary(_ctx(portal_costs_panel_project))


def test_the_panel_list_summary_does_not_depend_on_the_deadline(
    portal_costs_panel_project: Path, portal_costs_panel_panel: Costs
) -> None:
    registry = Registry.load(builtins=(), plugins=[Point(portal_costs_panel_panel)])
    app = create_portal(
        registry,
        project=portal_costs_panel_project,
        config=PortalConfig(profile="free", warehouse="wh1"),
        allowed_hosts=(HOST,),
        session=Session(TOKEN),
        access=Access(local_author="ana@example.com"),
    )
    _settled(app)
    app.state.portal.summaries.panels_wait = 0.0  # a loaded host: the summary thread is late for any deadline
    with TestClient(app, base_url=f"http://{HOST}") as found:
        rows: list[Any] = found.get("/api/panels", headers=BEARER).json()["panels"]
    [row] = [r for r in rows if r["id"] == "costs"]
    assert (row["summary"]["state"], row["summary"].get("pending")) == ("ok", None)


class ManyJobs:
    """A workspace with ``count`` jobs of the bundle, ids from 11, so the two billed jobs are among the first."""

    def __init__(self, count: int) -> None:
        self.count = count

    def list(self, **_kwargs: object) -> list[SimpleNamespace]:
        return [_job(11 + 11 * n, f"job_{n}") for n in range(self.count)]


def _many(count: int, sql: FakeSql) -> Costs:
    return Costs(
        lambda _profile: SimpleNamespace(jobs=ManyJobs(count)), sdk=True, now=lambda: NOW, runner=lambda _c, _w: sql
    )


@pytest.mark.parametrize(("count", "capped"), [(50, False), (51, True)])
def test_the_job_list_is_capped_only_past_fifty_jobs(
    portal_costs_panel_project: Path, count: int, *, capped: bool
) -> None:
    _budget(portal_costs_panel_project, "max_monthly_cost = 10000\nmax_monthly_dbus = 10000")
    costs = _many(count, FakeSql(DAILY, FAILED))
    ctx = _ctx(portal_costs_panel_project)
    found = costs.overview(ctx)
    assert (found["jobs"], found["capped"]) == (50, capped)
    summary = costs.summary(ctx)
    if capped:
        assert summary.state == "unknown"
        assert summary.text == (
            "at least 54.0 DBU, at least 37.80 USD at list price in the last 30 days, "
            "budget not known: only 50 jobs are read · at least 2 failed runs wasted at least 4.20 USD, "
            "1 failed run not billed"
        )
    else:
        assert summary.state == "ok"
        assert "within budget" in summary.text
        assert "at least" not in summary.text


@pytest.mark.parametrize(("limit", "state", "word"), [(30, "attention", "is over"), (100, "attention", "forecast")])
def test_a_capped_job_list_keeps_over_and_forecast_over(
    portal_costs_panel_project: Path, limit: int, state: str, word: str
) -> None:
    _budget(portal_costs_panel_project, f"max_monthly_cost = {limit}")
    costs = _many(51, FakeSql(DAILY, FAILED))
    ctx = _ctx(portal_costs_panel_project)
    summary = costs.summary(ctx)
    assert summary.state == state
    assert word in summary.text
    assert "at least" in summary.text
    assert "at least" in costs.inbox(ctx)[0].title


def test_the_summary_says_a_cut_list_of_failed_runs_and_unpriced_money_are_floors(
    portal_costs_panel_project: Path,
) -> None:
    many = [{**FAILED[0], "run_id": str(n)} for n in range(51)]
    costs = _many(2, FakeSql(DAILY, many))
    assert "at least 50 failed runs wasted at least 210.00 USD" in costs.summary(_ctx(portal_costs_panel_project)).text
    _budget(portal_costs_panel_project, "max_monthly_cost = 10000")
    unpriced = {**DAILY[0], "currency": None, "cost": "0", "unpriced_dbus": "3"}
    summary = _many(2, FakeSql([*DAILY, unpriced])).summary(_ctx(portal_costs_panel_project))
    assert summary.state == "unknown"
    assert "at least 37.80 USD" in summary.text
    assert "within budget" not in summary.text


@pytest.mark.parametrize(
    ("failed", "said"),
    [
        ([FAILED[1]], " · 1 failed run not billed"),
        (
            [{**FAILED[1], "run_id": str(n)} for n in range(51)],
            " · at least 50 failed runs, none billed among those read",
        ),
        ([{**FAILED[0], "currency": None, "cost": "0"}], " · 1 failed run wasted no list price"),
        (FAILED, " · 2 failed runs wasted 4.20 USD, 1 failed run not billed"),
    ],
)
def test_the_summary_says_not_billed_where_the_screen_does(
    portal_costs_panel_project: Path, failed: list[dict[str, Any]], said: str
) -> None:
    text = _many(2, FakeSql(DAILY, failed)).summary(_ctx(portal_costs_panel_project)).text
    assert text.endswith(said)
    assert " 0.00 " not in text


def test_the_how_to_uses_the_screens_words_for_a_capped_count() -> None:
    how_to = (Path(__file__).parents[3] / "docs" / "how-to" / "costs.md").read_text(encoding="utf-8")
    assert "`at least 50`" in how_to
    assert "50+" not in how_to


def test_the_stored_read_answers_what_was_kept_and_starts_no_statement(
    portal_costs_panel_panel: Costs, portal_costs_panel_sql: FakeSql, portal_costs_panel_project: Path, clock: Clock
) -> None:
    ctx = _ctx(portal_costs_panel_project)
    assert portal_costs_panel_panel.stored(ctx, {}) == {"stored": False}
    portal_costs_panel_panel.overview(ctx, 7)
    assert portal_costs_panel_panel.stored(ctx, {}) == {"stored": False}  # another window is not the 30 days
    overview = portal_costs_panel_panel.overview(ctx)
    asked = len(portal_costs_panel_sql.calls)
    clock.now += CACHE_SECONDS * 10
    found = portal_costs_panel_panel.stored(ctx, {})
    assert isinstance(found, Partial)  # never held by the read cache
    assert (found["stored"], found["days"], found["job_ids"]) == (True, 30, ["11", "22"])
    assert found["generated"] == overview["generated"]
    assert found["usage"] == overview["usage"] == {"11": 34.0, "22": 20.0}
    assert len(portal_costs_panel_sql.calls) == asked
