"""The monitoring screens in Chromium, offline: the real portal over the app's fake operations of both monitors."""
# ruff: noqa: PT018 - dense assertions over a page's visible state, and fakes that ignore their arguments

from __future__ import annotations

import json
import re
import socket
import threading
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.app.access import Access
from bricksmith.portal import monitoring
from bricksmith.portal.brand import BrandConfig, derive
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.app.browser.harness import FakeModel, FakeSettings, FakeStability, Harness, Probe
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import serve

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


TOKEN = "c" * 40
TABLES = {"monitoring": {"scope": "main.mon", "settings_table": "main.mon.settings"}}
PSI = "orders|amount|psi|2026-01"


class Monitoring:
    """The portal with the two monitoring panels, served on a free port over the fake operations."""

    def __init__(
        self, root: Path, monkeypatch: pytest.MonkeyPatch, *, read_only: bool = False, accent: str | None = None
    ) -> None:
        """Put the fakes behind both monitors and build the app."""
        self.stability, self.model, self.settings = FakeStability(Probe(0.0)), FakeModel(Probe(0.0)), FakeSettings()
        ops = {"stability": self.stability, "model": self.model}
        monkeypatch.setattr(monitoring, "build_ops", lambda *_a: ops)
        monkeypatch.setattr(monitoring, "build_settings", lambda *_a: self.settings)
        project = root / "demo-project"
        project.mkdir()
        registry = Registry.load(enabled=["stability", "model-monitoring"])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        config = PortalConfig(
            profile="free", warehouse="wh1", refresh_seconds=30, tables=TABLES, brand=BrandConfig(accent=accent)
        )
        self.app = create_portal(
            registry, project=project, config=config, allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session,
            access=Access(local_author="ana@example.com"), read_only=read_only,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def link(self) -> str:
        """Return a fresh one-use link."""
        return link(self.session, "127.0.0.1", self.port)

    def start(self) -> Monitoring:
        """Serve in a thread and wait until the server accepts connections."""
        serve(self.server, self._thread)
        return self

    def stop(self) -> None:
        """Stop serving."""
        self.server.should_exit = True
        self._thread.join(timeout=10)


@pytest.fixture
def monitored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Monitoring]:
    """The portal over the fake monitors."""
    started = Monitoring(tmp_path, monkeypatch).start()
    yield started
    started.stop()


PORTAL_FIXTURE = "monitoring_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def monitoring_portal(monitored: Monitoring) -> Monitoring:
    """Alias the monitoring portal as the ``portal`` the shared ``page`` fixture signs in to."""
    return monitored


def test_both_panels_are_in_the_navigation_with_their_state_words(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator(".nav-group h2")).to_have_text(["engineering", "mlops"], ignore_case=True)
    page.expect_nav_states({"stability": "critical", "model-monitoring": "critical"})
    expect(page.page.locator("[data-panel=stability] .count")).to_have_text(
        "1", use_inner_text=True
    )  # the one red alert
    assert page.console == []


def test_the_stability_overview_opens_a_dataset_with_source_and_cli(page: Page) -> None:
    page.sign_in("#/stability")
    page.page.wait_for_selector("[data-test=status-card]")
    cards = page.page.locator("[data-test=status-card]")
    expect(cards).to_have_count(2)
    expect(page.page.locator("[data-test=source]")).to_have_text("stability monitoring tables", use_inner_text=True)
    expect(page.page.locator("[data-test=cli]")).to_have_text(
        re.compile(r"^bricksmith app --monitor stability"), use_inner_text=True
    )
    page.shot("portal-stability-overview")
    cards.filter(has_text="orders").click()
    page.page.locator("[data-test=open-detail]").click()
    expect(page.page.locator("[data-test=detail-title]")).to_have_text("orders")
    assert page.page.url.endswith("#/stability/orders~series")
    expect(page.page.locator("[data-test=chart] canvas")).to_be_visible()
    page.shot("portal-stability-detail")
    page.page.locator("[data-test=back]").click()
    page.page.wait_for_selector("[data-test=status-card]")
    assert page.console == []


def test_the_app_styles_stay_inside_the_screen_and_the_shell_keeps_its_own(page: Page) -> None:
    page.sign_in("#/stability")
    page.page.wait_for_selector("[data-test=status-card]")
    shell = page.page.evaluate("getComputedStyle(document.querySelector('.content')).backgroundColor")
    root = page.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--series-1')")
    assert root.strip() == ""  # the app's tokens never reach the page's root
    assert page.page.evaluate("getComputedStyle(document.querySelector('.mon')).getPropertyValue('--series-1')").strip()
    page.page.locator("[data-test=theme]").click()
    expect(page.page.locator("[data-monitoring-root]")).to_have_attribute("data-theme", "dark")
    assert page.page.evaluate("getComputedStyle(document.querySelector('.content')).backgroundColor") != shell
    page.shot("portal-stability-dark")
    assert page.console == []


def test_an_alert_is_decided_in_the_portal_and_the_row_is_signed_by_the_portal_user(
    page: Page, monitored: Monitoring
) -> None:
    page.sign_in("#/stability/orders~alerts")
    page.page.wait_for_selector("[data-test=alerts-table]")
    row = page.page.locator(f'[data-test=alerts-table] tr[data-id="{PSI}"]')
    row.locator("input[type=checkbox]").check()
    bar = page.page.locator("[data-test=action-bar]")
    bar.locator("[name=action][value=analysis]").check()
    bar.locator("[name=reason]").fill("looking into it")
    with page.page.expect_response(lambda r: r.url.endswith("/stability/actions")) as answered:
        bar.get_by_role("button", name="Save decision").click()
    assert answered.value.ok
    [decision] = monitored.stability.decisions
    assert decision["alert_id"] == PSI and decision["action"] == "analysis" and decision["reason"] == "looking into it"
    assert decision["author"] == "ana@example.com"
    page.shot("portal-stability-decided")
    assert page.console == []


def test_the_model_monitoring_screen_lists_versions_and_opens_the_replay_tab(page: Page) -> None:
    page.sign_in("#/model-monitoring")
    page.page.wait_for_selector("[data-test=status-card]")
    expect(page.page.locator("[data-panel=model-monitoring][data-test=screen]")).to_have_count(1)
    page.page.locator("[data-test=status-card]").filter(has_text="v3").click()
    page.page.locator("[data-test=open-detail]").click()
    expect(page.page.locator("[data-test=detail-title]")).to_have_text("churn")
    page.page.get_by_role("tab", name="Replay").click()
    assert page.page.url.endswith("#/model-monitoring/churn~replay")
    page.shot("portal-model-replay")
    assert page.console == []


TABS = ("series", "alerts", "runs", "marks", "settings")
SCREENS = [
    ("stability", "[data-test=inspect] .reading"),
    *((f"stability/orders~{tab}", f"[data-test=panel-{tab}]") for tab in TABS),
    ("stability/~alerts", "[data-test=alerts-table] tr.pick"),
    ("model-monitoring", "[data-test=metrics]"),
    ("model-monitoring/~alerts", "[data-test=alerts-table] tr.pick"),
    ("model-monitoring/churn~replay", "[data-test=panel-replay]"),
]


def test_the_queue_of_every_dataset_is_decided_in_the_portal(page: Page, monitored: Monitoring) -> None:
    monitored.stability.add_alert("stock", "stock|age|psi|2026-01", severity="red", column="age", metric="psi")
    page.sign_in()
    page.page.goto(f"{page.portal.url}/#/stability")
    expect(page.page.locator("[data-test=response-time] .kpi-unit")).to_have_text("days, median of 12 alerts")
    expect(page.page.locator("[data-test=periods-behind] .kpi-value")).to_have_text("2")
    page.page.get_by_role("tab", name="Alerts (2)").click()
    expect(page.page).to_have_url(re.compile(r"#/stability/~alerts$"))
    expect(page.page.locator("[data-test=alerts-table] tr.pick")).to_have_count(3)
    page.page.locator("[data-test=select-all]").click()
    page.page.locator("[name=reason]").fill("known release")
    with page.page.expect_response(re.compile(r"/stability/actions$")):
        page.page.get_by_role("button", name="Save decision").click()
    expect(page.page.locator("[data-test=alerts-table] .badge", has_text="Pending")).to_have_count(3)
    signed = [(d["dataset"], d["author"]) for d in monitored.stability.decisions]
    assert sorted(signed) == [("orders", "ana@example.com")] * 2 + [("stock", "ana@example.com")]
    page.page.locator('tr[data-id="stock|age|psi|2026-01"]').click()
    page.page.get_by_role("button", name="See the runs").click()
    expect(page.page).to_have_url(re.compile(r"#/stability/stock~runs$"))
    assert page.console == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_every_monitoring_screen_is_accessible_and_never_widens_the_page(page: Page, theme: str) -> None:
    page.sign_in()
    page.page.evaluate("(t) => localStorage.setItem('portal-theme', t)", theme)
    page.page.reload()
    for path, ready in SCREENS:
        page.page.set_viewport_size({"width": 1440, "height": 900})
        page.page.goto(f"{page.portal.url}/#/{path}")
        page.page.wait_for_selector(ready)
        expect(page.page.locator("[data-monitoring-root]")).to_have_attribute("data-theme", theme)
        expect(page.page.locator(".mon .skeleton")).to_have_count(0)
        if path.endswith("alerts"):
            page.page.locator("[data-test=alerts-table] tr.pick").first.click()
        assert violations(page.page) == [], path
        for width in (1440, 980):
            page.page.set_viewport_size({"width": width, "height": 900})
            wide = page.page.evaluate(
                "() => { const e = document.querySelector('.content'); return e.scrollWidth - e.clientWidth; }"
            )
            assert wide <= 0, (path, width)
    assert page.console == []


LOOK = """(root) => ['.btn:not(.primary)', '.btn.primary', '.kpi', '.kpi-value', '.badge', '.page-head h1',
    '.segmented button'].map((s) => {
  const c = getComputedStyle(document.querySelector(root + ' ' + s));
  return [s, ...['color', 'backgroundColor', 'fontSize', 'fontWeight', 'padding', 'borderRadius', 'minHeight']
    .map((k) => c[k])].join(' | '); })"""


def test_a_control_looks_the_same_in_the_shell_and_in_the_standalone_page(page: Page) -> None:
    page.sign_in("#/stability")
    page.page.wait_for_selector("[data-test=inspect] .badge")
    shell = page.page.evaluate(LOOK, ".mon")
    alone = Harness(delay=0.0).start()
    try:
        page.page.goto(alone.url)
        page.page.wait_for_selector("[data-test=inspect] .badge")
        assert page.page.evaluate(LOOK, ".page") == shell
    finally:
        alone.stop()


def test_the_accent_a_project_declares_reaches_the_monitoring_screens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    browser: Any,  # noqa: ANN401
) -> None:
    accent = "#0f7b6c"
    started = Monitoring(tmp_path, monkeypatch, accent=accent).start()
    context = new_context(browser)
    page = Page(context, started, tmp_path)  # pyright: ignore[reportArgumentType] - it needs only a url and a link
    value_of = "(n) => getComputedStyle(document.querySelector('.mon')).getPropertyValue(n).trim()"
    try:
        page.sign_in("#/stability")
        button = page.page.locator("[data-test=open-detail]")
        expect(button).to_have_css("background-color", "rgb(15, 123, 108)")
        for theme, values in (("light", derive(accent)["root"]), ("dark", derive(accent)["dark"])):
            page.page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
            expect(page.page.locator(".mon")).to_have_attribute("data-theme", theme)
            assert {n: page.page.evaluate(value_of, n) for n in values} == values
            assert page.page.evaluate(value_of, "--accent") == values["--accent-ink"]  # what the charts draw with
            assert violations(page.page) == []
    finally:
        context.close()
        started.stop()


def test_read_only_refuses_the_decision_and_the_fake_sees_no_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    browser: Any,  # noqa: ANN401
) -> None:
    held = Monitoring(tmp_path, monkeypatch, read_only=True).start()
    context = browser.new_context()
    try:
        context.new_page().goto(held.link())
        body = {"name": "orders", "alert_id": PSI, "action": "analysis", "reason": "x"}
        reply = context.request.post(
            f"{held.url}/api/monitoring/stability/action", data=json.dumps(body),
            headers={"content-type": "application/json"},
        )  # fmt: skip
        assert reply.status == 403
        assert held.stability.decisions == []
    finally:
        context.close()
        held.stop()


#: What the shell does when its timer fires: the same event a tab that becomes visible sends.
PERIODIC = "() => document.dispatchEvent(new Event('visibilitychange'))"


@pytest.mark.parametrize(
    ("path", "ready", "kind"),
    [
        ("stability/orders~series", "[data-test=chart] canvas", "stability"),
        ("model-monitoring/churn~series", "[data-test=chart] canvas", "model"),
    ],
)
def test_read_again_reaches_the_monitoring_tables_once_and_the_refresh_does_not(
    page: Page, path: str, ready: str, kind: str
) -> None:
    source: Any = getattr(page.portal, kind)
    page.sign_in(f"#/{path}")
    expect(page.page.locator(ready).first).to_be_visible()
    page.page.wait_for_load_state("networkidle")
    answers: list[tuple[str, str | None, str | None]] = []
    page.page.on(
        "response",
        lambda r: (
            answers.append((r.url, r.request.headers.get("x-read-again"), r.headers.get("x-cache")))
            if "/api/monitoring/" in r.url and "/settings" not in r.url
            else None
        ),
    )

    def reads() -> int:
        return source.probe.reads.count("series")  # the summaries never read a series

    def turn(act: Any) -> list[tuple[str, str | None, str | None]]:  # noqa: ANN401 - what moves the page's tick
        answers.clear()
        with (
            page.page.expect_response("**/api/monitoring/overview"),
            page.page.expect_response(f"**/{kind}/series?*"),
            page.page.expect_response(f"**/{kind}/alerts?*"),
            page.page.expect_response(f"**/{kind}/actions?*"),
            page.page.expect_response(f"**/{kind}/runs?*"),
            page.page.expect_response("**/api/monitoring/stability/marks?*") if kind == "stability" else nullcontext(),
        ):
            act()
        return list(answers)  # every read of the page: none of this turn is left to be counted in the next

    first = reads()
    for _ in range(2):
        assert {(mark, how) for _, mark, how in turn(lambda: page.page.evaluate(PERIODIC))} == {(None, "hit")}
    assert reads() == first
    pressed = turn(lambda: page.page.click("[data-test=refresh]"))
    assert {how for _, _, how in pressed} == {"miss"}, pressed
    marks = {mark for _, mark, _ in pressed}
    assert len(marks) == 1
    assert None not in marks
    assert reads() == first + 1
    for _ in range(2):
        assert {(mark, how) for _, mark, how in turn(lambda: page.page.evaluate(PERIODIC))} == {(None, "hit")}
    assert reads() == first + 1
    assert page.console == []


def test_the_standalone_page_sends_no_press_and_keeps_its_refresh(page: Page) -> None:
    alone = Harness(delay=0.0).start()
    marks: list[str | None] = []
    page.page.on("request", lambda r: marks.append(r.headers.get("x-read-again")) if "/api/" in r.url else None)
    try:
        page.page.goto(alone.url)
        page.page.wait_for_selector("[data-test=status-card]")
        with page.page.expect_response("**/api/overview") as answered:
            page.page.get_by_role("button", name="Refresh").click()
        assert answered.value.ok
        assert set(marks) == {None}
    finally:
        alone.stop()


def test_an_address_names_a_domain_and_the_overview_lists_its_datasets(page: Page, monitored: Monitoring) -> None:
    odd = "Seeds & beds ~ 100%/year"  # what an address must not lose
    monitored.stability.judge(1, domain=odd)
    page.sign_in("#/stability/" + quote(f"~domain:{odd}", safe=""))
    rows, pick = page.page.locator("[data-test=status-card]"), page.page.locator("[data-test=overview-domain]")
    expect(rows).to_have_count(1)
    expect(pick).to_have_value(odd)
    page.page.evaluate("() => { location.hash = '#/stability'; }")
    expect(rows).to_have_count(2)  # the plain address has every dataset again
    page.page.evaluate("() => { location.hash = '#/stability/~domain%3Asales'; }")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("orders")
    pick.select_option("")  # a person may leave the filter
    expect(rows).to_have_count(2)
    page.page.evaluate("() => { location.hash = '#/stability/~domain%3Agone'; }")
    expect(page.page.locator("[data-test=overview]")).to_contain_text("No dataset is in this state.")
    expect(pick).to_have_value("gone")  # the filter that hides them is in sight
    assert page.console == []


def test_a_domain_with_spaces_around_it_is_one_domain_in_the_address_and_in_the_filter(
    page: Page, monitored: Monitoring
) -> None:
    monitored.stability.judge(0, domain=" Soil ")
    monitored.stability.judge(1, domain="Soil")
    page.sign_in("#/stability/" + quote("~domain:Soil", safe=""))
    rows, pick = page.page.locator("[data-test=status-card]"), page.page.locator("[data-test=overview-domain]")
    expect(pick).to_have_value("Soil")
    expect(rows).to_have_count(2)
    expect(pick.locator("option")).to_have_text(["All", "Soil"])
    page.page.evaluate("() => { location.hash = '#/stability/~domain%3A%20Soil%20'; }")
    expect(pick).to_have_value("Soil")
    expect(rows).to_have_count(2)


@pytest.mark.parametrize("older", [False, True], ids=["toWellFormed", "a browser without it"])
def test_a_name_with_half_a_character_stops_no_screen_of_the_portal(
    page: Page,
    monitored: Monitoring,
    older: bool,  # noqa: FBT001 - a case of the table
) -> None:
    if older:
        page.page.add_init_script("delete String.prototype.toWellFormed")
    name = "ord\ud800ers"
    monitored.stability.judge(0, dataset=name)
    monitored.stability.add_alert(name, "half", severity="red", message="half a name")
    page.sign_in()
    expect(page.page.locator("a[data-panel=stability]")).to_be_visible()
    page.page.keyboard.press("Control+k")
    page.page.keyboard.type("ers")
    expect(page.page.get_by_role("dialog")).to_contain_text("ers")
    page.page.keyboard.press("Escape")
    page.page.goto(f"{monitored.url}/#/stability")
    page.page.locator("[data-test=status-card]").filter(has_text="ers").first.click()
    page.page.locator("[data-test=open-detail]").click()
    expect(page.page.locator("[data-test=detail]")).to_be_visible()
    assert page.page.url.endswith("#/stability/ord%EF%BF%BDers~series")
    assert page.console == []
