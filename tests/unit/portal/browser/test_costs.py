"""The costs screen in Chromium, offline: the real portal over fake SQL results and a fake Jobs API."""

from __future__ import annotations

import re
import socket
import threading
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from bricksmith.app.access import Access
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link
from tests.unit.portal.browser.harness import serve
from tests.unit.portal.test_portal_costs import DAILY, FAILED, FakeSql
from tests.unit.portal.test_portal_costs_panel import Jobs

uvicorn = pytest.importorskip("uvicorn")

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

TOKEN = "e" * 40
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


class Point:
    """A fake entry point."""

    def __init__(self, value: object) -> None:
        """Hold the panel."""
        self.name, self.value = "costs", value

    def load(self) -> object:
        """Return the panel."""
        return self.value


class Portal:
    """The portal with the costs panel, on a free port, over the fakes."""

    def __init__(self, root: Path, budget: str) -> None:
        """Write the project (bundle and budget), build the panel and the app."""
        project = root / "demo-project"
        project.mkdir()
        (project / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
        if budget:
            (project / "bricksmith.toml").write_text(f"[ops.budgets]\n{budget}\n", encoding="utf-8")
        self.sql = FakeSql(DAILY, FAILED)
        costs = Costs(
            lambda _profile: SimpleNamespace(jobs=Jobs()), sdk=True, now=lambda: NOW, runner=lambda _c, _w: self.sql
        )
        registry = Registry.load(builtins=(), plugins=[Point(costs)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            registry, project=project, config=PortalConfig(profile="free", warehouse="wh1", refresh_seconds=30),
            allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session,
            access=Access(local_author="ana@example.com"),
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def link(self) -> str:
        """Return a fresh one-use link."""
        return link(self.session, "127.0.0.1", self.port)

    def start(self) -> Portal:
        """Serve in a thread and wait until the server accepts connections."""
        serve(self.server, self._thread)
        return self

    def stop(self) -> None:
        """Stop serving."""
        self.server.should_exit = True
        self._thread.join(timeout=10)


@pytest.fixture
def budget() -> str:
    """The ``[ops.budgets]`` body of the project."""
    return "max_monthly_cost = 30"


@pytest.fixture
def costs_served(tmp_path: Path, budget: str) -> Iterator[Portal]:
    """The portal over the fakes."""
    started = Portal(tmp_path, budget).start()
    yield started
    started.stop()


PORTAL_FIXTURE = "costs_portal"  # the portal the shared ``page`` fixture signs in to
pytestmark = pytest.mark.usefixtures(PORTAL_FIXTURE)


@pytest.fixture
def costs_portal(costs_served: Portal) -> Portal:
    """Alias the portal as the ``portal`` the shared ``page`` fixture signs in to."""
    return costs_served


def test_the_panel_is_in_engineering_with_its_state_word(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator(".nav-group h2")).to_have_text(["engineering"], ignore_case=True)
    page.expect_nav_states({"costs": "attention"})
    expect(page.page.locator("[data-panel=costs] .count")).to_have_text("1", use_inner_text=True)
    assert page.console == []


def test_the_screen_shows_kpis_tables_charts_and_the_over_budget_alert_in_text(page: Page) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=kpis]")
    expect(page.page.locator("[data-test=kpi-dbus]")).to_have_text("54.0", use_inner_text=True)
    expect(page.page.locator("[data-test=kpi-cost]")).to_have_text("37.80 USD", use_inner_text=True)
    expect(page.page.locator("[data-test=kpi-failed]")).to_have_text("2", use_inner_text=True)
    expect(page.page.locator("[data-test=kpi-wasted]")).to_have_text("4.20 USD", use_inner_text=True)
    expect(page.page.locator("[data-test=scope]")).to_have_text(
        re.compile(r"^bundle demo · 2 jobs"), use_inner_text=True
    )
    expect(page.page.locator("[data-test=daily-chart] canvas")).to_be_visible()
    expect(page.page.locator("[data-test=burn-cost] canvas")).to_be_visible()
    expect(page.page.locator("[data-test=daily-table] tbody tr")).to_have_count(4)
    jobs = page.page.locator("[data-test=top-jobs] tbody tr[data-job]")
    expect(jobs).to_have_count(2)
    expect(jobs.first).to_contain_text("load_orders", use_inner_text=True)
    expect(jobs.first).to_contain_text("23.80 USD", use_inner_text=True)
    expect(page.page.locator("[data-test=wasted] tbody tr")).to_have_count(2)
    expect(page.page.locator("[data-run='900']")).to_contain_text("900", use_inner_text=True)
    alert = page.page.locator("[data-test=budget-alert]").inner_text()
    assert "over the budget of 30" in alert
    assert page.page.locator("[data-test=budget] [data-budget-state]").first.inner_text().endswith("over budget")
    expect(page.page.locator("[data-test=statements]")).to_have_text("4", use_inner_text=True)
    expect(page.page.locator("[data-test=warehouse-dbus]")).to_have_text("2.5 DBU", use_inner_text=True)
    expect(page.page.locator("[data-test=source]")).to_have_text(
        "Databricks billing system tables", use_inner_text=True
    )
    expect(page.page.locator("[data-test=cli]")).to_contain_text("/api/2.0/sql/statements", use_inner_text=True)
    page.shot("portal-costs")
    assert page.console == []


def test_the_window_and_the_read_again_button_ask_the_warehouse_again(page: Page, costs_served: Portal) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=kpis]")
    # the shell's summary read already filled the cache for the default window: the screen reuses it
    expect(page.page.locator("[data-test=cache]")).to_have_text(re.compile(r"^Cached "), use_inner_text=True)
    before = len(costs_served.sql.calls)
    assert before == 4
    page.page.click("[data-test=window] [data-value='7']")
    expect(page.page.locator("[data-test=daily-table] tbody tr")).to_have_count(2)
    assert len(costs_served.sql.calls) == before + 4
    page.page.click("[data-test=read-again]")
    expect(page.page.locator("[data-test=statements]")).to_have_text("12")
    expect(page.page.locator("[data-test=cache]")).to_have_text(re.compile(r"^Read just now"), use_inner_text=True)
    assert page.console == []


def test_the_chart_takes_the_other_theme_without_reading_again(page: Page, costs_served: Portal) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=daily-chart] canvas")
    canvas = page.page.locator("[data-test=daily-chart] canvas")
    before, calls = canvas.screenshot(), len(costs_served.sql.calls)
    page.page.click("[data-test=theme]")
    expect(page.page.locator("html")).to_have_attribute("data-theme", re.compile("dark|light"))
    page.page.wait_for_function(
        "() => { const c = window.echarts.getInstanceByDom(document.querySelector('[data-test=daily-chart]'));"
        " return c.getOption().xAxis[0].axisLabel.color"
        " === getComputedStyle(document.documentElement).getPropertyValue('--muted').trim(); }"
    )
    assert canvas.screenshot() != before
    assert len(costs_served.sql.calls) == calls
    assert page.console == []


@pytest.mark.parametrize("capped", [False, True])
def test_a_capped_list_of_failed_runs_never_reads_as_a_jobs_whole_cost(
    page: Page, costs_served: Portal, *, capped: bool
) -> None:
    costs_served.sql.failed = [{**FAILED[0], "run_id": str(900 + n)} for n in range(51 if capped else 1)]
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=top-jobs]")
    cells = page.page.locator("[data-test=top-jobs] tbody td:last-child")
    expect(cells).to_have_text(["at least 210.00 USD", "not known"] if capped else ["4.20 USD", "—"])
    total = page.page.locator("[data-test=kpi-wasted]")
    expect(total).to_have_text("at least 210.00 USD" if capped else "4.20 USD", use_inner_text=True)
    assert page.console == []


@pytest.mark.parametrize("partial", ["", "cut list", "unpriced", "second currency"])
def test_the_shares_appear_only_when_both_sides_are_complete(page: Page, costs_served: Portal, partial: str) -> None:
    if partial == "cut list":
        costs_served.sql.failed = [{**FAILED[0], "run_id": str(900 + n)} for n in range(51)]
    elif partial == "unpriced":
        costs_served.sql.daily = [*DAILY, {**DAILY[2], "currency": None, "cost": "0", "unpriced_dbus": "3"}]
    elif partial == "second currency":
        costs_served.sql.daily = [*DAILY, {**DAILY[2], "currency": "EUR", "cost": "1"}]
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=top-jobs]")
    share = page.page.locator("[data-test=top-jobs] thead th", has_text="Share")
    expect(share).to_have_count(0 if partial else 1)
    expect(page.page.locator("[data-test=kpis]")).to_contain_text("Spent by failed runs", ignore_case=True)
    of_the_cost = page.page.locator("[data-test=kpis]", has_text="% of the cost")
    expect(of_the_cost).to_have_count(0 if partial else 1)
    assert page.console == []


def test_money_that_has_no_price_is_never_a_zero(page: Page, costs_served: Portal) -> None:
    other = {**DAILY[2], "job_id": "22"}
    costs_served.sql.daily = [DAILY[0], {**other, "currency": None, "cost": "0", "unpriced_dbus": "20"}]
    costs_served.sql.failed = [{**FAILED[0], "currency": None, "cost": "0"}]
    page.sign_in("#/costs")
    cost = page.page.locator("[data-test=top-jobs] tbody td:nth-child(3)")
    expect(cost).to_have_text(["7.00 USD", "no list price"])
    expect(page.page.locator("[data-test=kpi-wasted]")).to_have_text("6.0 DBU", use_inner_text=True)
    expect(page.page.locator("[data-test=kpis]")).to_contain_text("no list price")
    expect(page.page.locator("[data-test=kpis]")).not_to_contain_text("0.00")
    page.shot("costs-unpriced")
    costs_served.sql.daily = [DAILY[0], {**other, "currency": "EUR", "cost": "2"}]
    page.page.click("[data-test=read-again]")
    expect(cost).to_have_text(["7.00 USD", "priced in EUR"])
    assert page.console == []


def test_a_money_budget_without_any_usage_does_not_speak_of_a_price(page: Page, costs_served: Portal) -> None:
    costs_served.sql.daily, costs_served.sql.failed = [], []
    page.sign_in("#/costs")
    row = page.page.locator("[data-limit=cost]")
    expect(row).to_contain_text("no usage billed")
    expect(row).not_to_contain_text("no list price")
    assert page.console == []


def _jobs(count: int) -> object:
    def listed(_self: object, **_kwargs: object) -> list[SimpleNamespace]:
        path = "/Workspace/x/.bundle/demo/dev/state/metadata.json"
        meta = SimpleNamespace(metadata_file_path=path)
        return [
            SimpleNamespace(job_id=11 + 11 * n, settings=SimpleNamespace(name=f"job_{n}", deployment=meta))
            for n in range(count)
        ]

    return listed


@pytest.mark.parametrize("budget", ["max_monthly_cost = 10000\nmax_monthly_dbus = 10000"])
@pytest.mark.parametrize("count", [50, 51])
def test_a_capped_job_list_is_said_at_each_figure(page: Page, monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    monkeypatch.setattr(Jobs, "list", _jobs(count))
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=budget-table]")
    screen = page.page.locator("[data-test=costs]")
    states = page.page.locator("[data-test=budget] [data-budget-state]")
    if count == 50:
        expect(screen).not_to_contain_text("at least")
        expect(states).to_have_text([re.compile("within budget$")] * 3)
        page.expect_nav_states({"costs": "ok"})
    else:
        for kpi, text in (
            ("dbus", "at least 54.0"), ("cost", "at least 37.80 USD"),
            ("failed", "at least 2"), ("wasted", "at least 4.20 USD"),
        ):  # fmt: skip
            expect(page.page.locator(f"[data-test=kpi-{kpi}]")).to_have_text(text, use_inner_text=True)
        expect(page.page.locator("[data-test=scope]")).to_contain_text("more than 50 jobs, 50 read")
        for test in ("jobs-capped", "chart-floor", "budget-floor"):
            expect(page.page.locator(f"[data-test={test}]")).to_contain_text("at least")
        expect(page.page.locator(".card-head", has_text="Top consumers")).to_contain_text("among the 50 read")
        expect(page.page.locator(".card-head", has_text="Failed runs")).to_contain_text("of the 50 jobs read")
        expect(page.page.locator("[data-limit=cost]")).to_contain_text("at least")
        expect(states).to_have_text([re.compile("not known$")] * 3)
        expect(screen).not_to_contain_text("within budget")
        page.expect_nav_states({"costs": "unknown"})
    assert page.console == []


def test_a_failed_run_that_was_not_billed_is_not_a_dash(page: Page, costs_served: Portal) -> None:
    costs_served.sql.failed = [FAILED[1]]
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=top-jobs]")
    expect(page.page.locator("[data-test=top-jobs] tbody td:last-child")).to_have_text(["—", "not billed"])
    assert page.console == []


def test_a_failed_run_in_another_currency_is_not_read_as_zero(page: Page, costs_served: Portal) -> None:
    costs_served.sql.failed = [{**FAILED[0], "currency": "EUR"}]
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=wasted]")
    expect(page.page.locator("[data-test=wasted] tbody td:last-child")).to_have_text(["priced in EUR"])
    expect(page.page.locator("[data-test=top-jobs] tbody td:last-child")).to_have_text(["priced in EUR", "—"])
    assert page.console == []


def test_the_top_table_says_how_many_of_the_jobs_it_holds(page: Page, costs_served: Portal) -> None:
    costs_served.sql.daily = [{**DAILY[1], "job_id": str(100 + n)} for n in range(21)]
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=top-jobs]")
    expect(page.page.locator("[data-test=top-jobs] tbody tr")).to_have_count(20)
    expect(page.page.locator(".card-head", has_text="Top consumers")).to_contain_text("20 of 21 jobs with usage")
    assert page.console == []


@pytest.mark.parametrize("budget", [""])
def test_without_a_budget_the_screen_says_how_to_declare_one(page: Page) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=budget]")
    expect(page.page.locator("[data-test=no-budget]")).to_contain_text("max_monthly_cost", use_inner_text=True)
    expect(page.page.locator("[data-test=budget-alert]")).to_have_count(0)
    page.expect_nav_states({"costs": "ok"})
    assert page.console == []


CHART = "[data-test=daily-chart]"
AXIS = """() => {
  const option = window.echarts.getInstanceByDom(document.querySelector("[data-test=daily-chart]")).getOption();
  return option.xAxis[0].data.map((day, i) => [day, option.series[0].data[i]]);
}"""


def _day(day: str, job: str = "11", currency: str | None = "USD") -> dict[str, object]:
    priced = currency is not None
    return {
        "day": day, "job_id": job, "currency": currency, "dbus": "2", "cost": "3" if priced else "0",
        "unpriced_dbus": "0" if priced else "2",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("used", "idle"),
    [(["2026-11-11"], 29), (["2026-12-10"], 29), (["2026-11-11", "2026-11-30", "2026-12-01", "2026-12-10"], 26)],
    ids=["first-day", "last-day", "across-a-month"],
)
def test_the_chart_holds_every_day_of_the_window_and_leaves_the_idle_ones_empty(
    page: Page, costs_served: Portal, used: list[str], idle: int
) -> None:
    costs_served.sql.daily = [_day(day) for day in used]
    page.sign_in("#/costs")
    page.page.wait_for_selector(f"{CHART} canvas")
    axis = page.page.evaluate(AXIS)
    window = [(date(2026, 11, 11) + timedelta(days=n)).isoformat()[5:] for n in range(30)]
    assert [day for day, _ in axis] == window
    assert {day: value for day, value in axis if value is not None} == {day[5:]: 3 for day in used}
    expect(page.page.locator(CHART)).to_have_attribute(
        "aria-label", f"Spend per day, 2026-11-11 to 2026-12-10; {idle} days had no usage billed."
    )
    page.page.locator("[data-test=costs] details summary").first.click()
    expect(page.page.locator("[data-test=daily-table] tbody tr")).to_have_count(len(used))
    assert page.console == []


@pytest.mark.parametrize("zone", ["America/New_York", "Pacific/Auckland"])
def test_a_clock_change_neither_drops_nor_repeats_a_day(page: Page, zone: str) -> None:
    session = page.page.context.new_cdp_session(page.page)
    session.send("Emulation.setTimezoneOverride", {"timezoneId": zone})
    page.sign_in("#/costs")
    page.page.wait_for_selector(f"{CHART} canvas")
    page.page.click("[data-test=window] >> text=92 days")  # reaches back over the September to November changes
    expect(page.page.locator(CHART)).to_have_attribute("aria-label", re.compile("2026-09-10 to 2026-12-10"))
    page.page.wait_for_selector(f"{CHART} canvas")  # the chart is built after its words are on the page
    days = [day for day, _ in page.page.evaluate(AXIS)]
    assert days == [(date(2026, 9, 10) + timedelta(days=n)).isoformat()[5:] for n in range(92)]
    assert page.console == []


def test_a_window_with_no_usage_draws_no_chart(page: Page, costs_served: Portal) -> None:
    costs_served.sql.daily = []
    costs_served.sql.failed = []
    page.sign_in("#/costs")
    expect(page.page.locator("[data-test=no-daily]")).to_contain_text("No usage in this window")
    expect(page.page.locator(CHART)).to_have_count(0)
    expect(page.page.locator("[data-test=top-jobs]")).to_have_count(0)
    assert page.console == []


def test_a_day_with_no_price_is_told_from_a_day_with_no_usage(page: Page, costs_served: Portal) -> None:
    costs_served.sql.daily = [_day("2026-12-09"), _day("2026-12-10", "22", None)]
    page.sign_in("#/costs")
    words = "Days with usage and no price in USD, drawn without a bar: 1."
    expect(page.page.locator(CHART)).to_have_attribute("aria-label", re.compile(re.escape(words)))
    expect(page.page.locator("[data-test=chart-floor]")).to_contain_text(words)
    assert page.console == []


@pytest.mark.parametrize(
    ("priced", "unpriced", "headings", "order"),
    [
        (
            4,
            23,
            ["Priced in USD, costliest first", "No price in USD, most DBU first · 13 more jobs not shown"],
            "14 of 27 jobs with usage, costliest first, then those with no price",
        ),
        (
            24,
            21,
            [
                "Priced in USD, costliest first · 4 more jobs not shown",
                "No price in USD, most DBU first · 11 more jobs not shown",
            ],
            "30 of 45 jobs with usage, costliest first, then those with no price",
        ),
        (0, 11, ["No list price, most DBU first · 1 more job not shown"], "10 of 11 jobs with usage, most DBU first"),
        (24, 0, [], "20 of 24 jobs with usage, costliest first"),
    ],
)
def test_the_top_table_keeps_the_priced_jobs_and_says_what_each_part_leaves_out(  # noqa: PLR0913, PLR0917
    page: Page, costs_served: Portal, priced: int, unpriced: int, headings: list[str], order: str
) -> None:
    costs_served.sql.daily = [_day("2026-12-09", str(100 + n)) for n in range(priced)] + [
        _day("2026-12-09", str(500 + n), None) for n in range(unpriced)
    ]
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=top-jobs]")
    rows = page.page.locator("[data-test=top-jobs] tbody tr[data-job]")
    expect(rows).to_have_count(min(priced, 20) + min(unpriced, 10))
    expect(rows.filter(has_text="no list price")).to_have_count(min(unpriced, 10))
    expect(page.page.locator("[data-test=top-jobs] tr.group th")).to_have_text(headings)
    expect(page.page.locator(".card-head", has_text="Top consumers")).to_contain_text(order)
    assert page.console == []


#: What the shell does when its timer fires: the same event a tab that becomes visible sends.
PERIODIC = "() => document.dispatchEvent(new Event('visibilitychange'))"


def test_a_press_reads_the_billing_tables_once_and_the_refreshes_after_it_do_not(
    page: Page, costs_served: Portal
) -> None:
    page.sign_in("#/costs")
    note = page.page.locator("[data-test=cache]")
    for visit in range(2):
        page.page.wait_for_selector("[data-test=top-jobs]")
        before = len(costs_served.sql.calls)
        with page.page.expect_response(lambda r: "/costs/overview" in r.url):
            page.page.click("[data-test=read-again]")
        expect(note).to_contain_text("Read just now")
        pressed = len(costs_served.sql.calls)
        assert pressed - before == 4, visit  # one overview: usage, failed runs, names and the warehouse
        for _ in range(3):
            with page.page.expect_response(lambda r: "/costs/overview" in r.url):
                page.page.evaluate(PERIODIC)
        expect(note).to_contain_text("Cached")
        assert len(costs_served.sql.calls) == pressed, visit
        page.page.evaluate("() => { location.hash = '#/nowhere'; }")
        expect(page.page.locator("[data-test=read-again]")).to_have_count(0)
        page.page.evaluate("() => { location.hash = '#/costs'; }")


def test_the_tile_and_the_table_word_another_currency_the_same_way(page: Page, costs_served: Portal) -> None:
    costs_served.sql.failed = [{**FAILED[0], "currency": "EUR", "cost": "3"}]
    page.sign_in("#/costs")
    expect(page.page.locator("[data-test=wasted] tbody td:last-child")).to_have_text(["priced in EUR"])
    tile = page.page.locator("[data-test=kpis] .kpi", has=page.page.locator("[data-test=kpi-wasted]"))
    expect(tile).to_contain_text("6.0 DBU")
    expect(tile).to_contain_text("priced in EUR")
    expect(tile).not_to_contain_text("no list price")
    assert page.console == []


def _no_price(row: dict[str, object]) -> dict[str, object]:
    return {**row, "currency": None, "cost": "0", "unpriced_dbus": row["dbus"]}


def test_every_money_cell_says_what_it_leaves_out(page: Page, costs_served: Portal) -> None:
    eur = {**DAILY[2], "currency": "EUR", "cost": "3"}
    costs_served.sql.daily = [DAILY[0], _no_price(DAILY[1]), DAILY[2], eur, _no_price(DAILY[3])]
    costs_served.sql.failed = [FAILED[0], {**FAILED[0], "currency": "EUR", "cost": "1", "dbus": "1"}]
    costs_served.sql.warehouse = [
        {"currency": "USD", "dbus": "2", "cost": "10", "unpriced_dbus": "0"},
        {"currency": "BRL", "dbus": "5", "cost": "50", "unpriced_dbus": "0"},
        {"currency": None, "dbus": "3", "cost": None, "unpriced_dbus": "3"},
    ]
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=top-jobs]")
    page.page.click("[data-test=costs] details summary >> nth=0")
    expect(page.page.locator("[data-test=daily-table] tbody td:last-child")).to_have_text(
        ["at least 7.00 USD", "at least 14.00 USD", "no list price"]
    )
    jobs = page.page.locator("[data-test=top-jobs] tbody tr[data-job]")
    expect(jobs.first.locator("td").nth(2)).to_have_text("at least 21.00 USD", use_inner_text=True)
    expect(jobs.first.locator("td").last).to_have_text("at least 4.20 USD", use_inner_text=True)
    expect(jobs.last.locator("td").nth(2)).to_have_text("no list price")
    expect(page.page.locator("[data-test=wasted] tbody tr")).to_have_count(1)
    expect(page.page.locator("[data-test=wasted] tbody td:last-child")).to_have_text(
        ["at least 4.20 USD"], use_inner_text=True
    )
    spent = page.page.locator("[data-limit=cost] td.num")
    expect(spent.nth(1)).to_have_text("at least 21.0", use_inner_text=True)
    reads = page.page.locator("[data-test=reads]")
    expect(reads).to_contain_text("at least 50.00 BRL; also 10.00 USD", use_inner_text=True)
    expect(reads).to_contain_text("3.0 DBU have no list price")
    expect(reads).not_to_contain_text("60.00")
    page.shot("costs-mixed")
    assert page.console == []


def test_a_refresh_that_fails_says_the_figures_are_old(page: Page) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=kpis]")
    page.page.route("**/api/panels/costs/overview*", lambda route: route.fulfill(status=500, body="{}"))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("may be out of date")
    expect(page.page.locator("[data-test=cache]")).to_have_count(0)
    expect(page.page.locator("[data-test=kpi-cost]")).to_have_text("37.80 USD", use_inner_text=True)


#: A table with a button per row, its second row's button focused, then redrawn with a new row above.
REDRAW = """async (grouped) => {
  const { html, render, Table } = await import("/static/js/kit.js");
  const host = document.body.appendChild(document.createElement("div"));
  const draw = (ids) => render(html`<${Table} rows=${ids} rowKey=${(id) => id} onPick=${() => {}}
    group=${grouped ? (id) => (id === "c" ? "Second part" : "First part") : undefined}
    columns=${[{ key: "id", label: "Id", render: (id) => id }]} />`, host);
  draw(["a", "b", "c"]);
  const button = [...host.querySelectorAll("button")].find((b) => b.textContent === "b");
  button.focus();
  draw(["new", "a", "b", "c"]);
  await new Promise((done) => requestAnimationFrame(done));
  return {
    focused: document.activeElement === button ? "the same node" : document.activeElement.tagName,
    rows: [...host.querySelectorAll("tbody tr")].map((row) => row.textContent),
  };
}"""


@pytest.mark.parametrize("grouped", [False, True])
def test_a_row_put_on_top_keeps_the_focus_on_the_same_button(page: Page, *, grouped: bool) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=top-jobs]")
    found = page.page.evaluate(REDRAW, grouped)
    assert found["focused"] == "the same node"
    rows = ["First part", "new", "a", "b", "Second part", "c"] if grouped else ["new", "a", "b", "c"]
    assert found["rows"] == rows
    assert page.console == []
