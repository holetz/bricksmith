"""The portal's frame and shared components in Chromium: layout limits, navigation groups, notices and the kit.

One fake panel draws every component of ``js/kit.js`` (see ``docs/how-to/portal-screens.md``) in the shape of a real
screen, so a component's behaviour, contrast and look are proven here and not in each screen that uses it.
"""

# ruff: noqa: ARG002, E501 - the fakes keep the panel signatures; the embedded JavaScript keeps its own lines

from __future__ import annotations

import re
import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Action, InboxItem, Link, Panel, PortalContext, Summary
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import TOKEN, Harness, Point, Warehouse

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "framed"
LONG_PROJECT = "a-project-with-a-thirty-letters"
LONG_TITLE = (
    "A title that goes on for one hundred and twenty characters so the page has to wrap it instead of growing wider ok"
)
SCREEN = """
import { html, useState, PageHead, KpiRow, Kpi, Table, FilterBar, SearchField, Select, Segmented, Chips, Tag, DecisionStrip,
  Tabs, Split, Card, Facts, CodeBlock, Progress, SegBar, StateBadge, Empty, ErrorState, Offline, Loading } from "/static/js/kit.js";
export const ownsHead = true;
const ROWS = [
  { id: "daily", name: "Daily load", group: "sales", state: "running", took: "41 min", next: "tomorrow 04:30", done: 5, total: 9 },
  { id: "close", name: "Monthly close", group: "finance", state: "ok", took: "3 h 12 min", next: "manual", done: 9, total: 9 },
  { id: "export", name: "Partner export", group: "sales", state: "critical", took: "22 min", next: "tomorrow 05:00", done: 2, total: 6 },
  { id: "scores", name: "Weekly scores", group: "models", state: "ok", took: "18 min", next: "Monday 07:15", done: 4, total: 4 },
];
const TONE = { running: "attention", ok: "ok", critical: "critical" };
export default function Kit({ panel, view }) {
  const [group, setGroup] = useState("");
  const [picked, setPicked] = useState("daily");
  const [text, setText] = useState("");
  const [tab, setTab] = useState("list");
  const rows = ROWS.filter((r) => (!group || r.group === group) && r.name.toLowerCase().includes(text.toLowerCase()));
  const row = ROWS.find((r) => r.id === picked);
  const columns = [
    { key: "name", label: "Job", render: (r) => html`${r.name}<span class="sub">${r.group}</span>` },
    { key: "state", label: "Last run", render: (r) => html`<${Tag} tone=${TONE[r.state]}>${r.state}<//>` },
    { key: "done", label: "Tasks", render: (r) => html`<${Progress} done=${r.done} total=${r.total} label=${r.name} />` },
    { key: "took", label: "Duration", num: true }, { key: "next", label: "Next" }];
  if (view === "states") return html`<${PageHead} panel=${panel} view=${view} lead="Every message names the problem and the remedy." />
    <div class="kpi-row" data-sample><${Loading} /><${Empty} done title="The queue is clear" text="Every dataset is on time." /><${Offline} retry=${() => {}} /></div>
    <div class="kpi-row">${[403, 409, 503].map((status) => html`<${ErrorState} error=${{ status, message: "The write was refused." }} retry=${() => {}} />`)}</div>`;
  return html`<${PageHead} panel=${panel} lead=${panel.source} crumbs=${[{ text: "Bundle", href: "#/kit" }]} title=${panel.title}
      badges=${html`<${Tag} tone="accent" kind>Bundle<//><${Tag} tone="attention">needs review<//>`}
      actions=${html`<button type="button" class="btn">Compare</button><button type="button" class="btn primary">Run a job</button>`} />
    <${DecisionStrip} title="Release the held run?" text="Two checks passed and one is stale." data-test="decision"
      actions=${html`<button type="button" class="btn primary">Release</button><button type="button" class="btn">Discard</button>`} />
    <${KpiRow}><${Kpi} label="Covered" value="6 of 12" tone="ok" source="ledger" /><${Kpi} label="Gaps" value="6" tone="attention" />
      <${Kpi} label="Without a deadline" value="4" text="declare one in the project file" /><${Kpi} label="Retention" value="365 d" tone="critical" unit="of 5 years" href="#/kit/states" /><//>
    <${Tabs} label="Views" tabs=${[{ id: "list", text: "List", count: 4 }, { id: "plan", text: "Plan" }]} current=${tab} onPick=${setTab} data-test="kit-tabs" />
    <${FilterBar} end=${html`<${Segmented} label="Scope" options=${[["", "All"], ["gap", "With a gap", 2]]} value="" onPick=${() => {}} />`}>
      <${SearchField} label="Search jobs" value=${text} onInput=${setText} data-test="kit-search" />
      <${Select} label="Owner" value="" all="Anyone" options=${[["a", "Team A"]]} onPick=${() => {}} /><//>
    <${Chips} label="Group" value=${group} onPick=${setGroup} data-test="kit-chips"
      options=${[["", "All", 4], ["sales", "sales"], ["finance", "finance"], ["models", "models"]]} />
    <${Split} label="Job" detail=${html`<${Card}><div><span class="note">${row.group}</span><h2>${row.name}</h2></div>
        <${Facts} tiles items=${[["Schedule", row.next], ["Took", row.took, { "data-test": "took" }]]} />
        <${SegBar} parts=${[["ok", 6, "succeeded"], ["critical", 2, "failed"]]} />
        <${CodeBlock} text=${"databricks bundle run " + row.id} copy />
        <button type="button" class="btn strong">Run now</button><//>`}>
      <${Card} flush><${Table} columns=${columns} rows=${rows} rowKey=${(r) => r.id} selected=${picked} onPick=${setPicked}
        caption="Jobs" foot="Source: the bundle." empty="No job matches." rowProps=${(r) => ({ "data-row": r.id })} data-test="kit-table" /><//><//>`;
}
"""


class Kit(Panel):
    """The panel that draws every shared component."""

    id, title, section, order, source, icon = "kit", LONG_TITLE, "engineering", 10, "a fake bundle", "jobs"
    links = (Link("new", "New job", "plus", create=True), Link("", "Jobs", "jobs"), Link("states", "States", "pulse"))

    def __init__(self, screen: Path) -> None:
        """Point at the screen module the harness wrote."""
        self.screen = screen

    def summary(self, ctx: PortalContext) -> Summary:
        """Three items wait."""
        return Summary("attention", 3, "three runs wait", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """One of them, with where it opens."""
        return [InboxItem("kit", "r1", "Release the held run", href="#/kit/states", kind="held-run")]

    def writes(self) -> dict[str, Action]:
        """No write runs here."""
        return {}


class Framed(Harness):
    """The kit panel beside one that is unavailable, under a long project name."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        """Write the screen, build the app and bind a free port."""
        screen = root / "kit.js"
        screen.write_text(SCREEN, encoding="utf-8")
        project = root / LONG_PROJECT
        project.mkdir()
        registry = Registry.load(
            builtins=("bricksmith.portal.panels.home", "bricksmith.portal.panels.help"),
            plugins=[Point(Kit(screen)), Point(Warehouse())],
        )
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            registry, project=project, config=PortalConfig(profile="free", warehouse="wh-small", refresh_seconds=600),
            allowed_hosts=hosts, session=self.session, read_only=read_only,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


@pytest.fixture
def framed(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The framed portal on a machine with the profile ``free``; ``read_only`` by indirect parametrization."""
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))
    started = Framed(tmp_path, read_only=getattr(request, "param", False)).start()
    yield started
    started.stop()


@pytest.mark.parametrize("width", [980, 1440])
def test_no_route_widens_the_page_or_scrolls_it(page: Page, width: int) -> None:
    page.page.set_viewport_size({"width": width, "height": 700})
    page.sign_in("#/kit")
    for route, title in (
        ("#/kit/states", "States"),
        ("#/help", "Help"),
        ("#/warehouse", "Warehouse usage"),
        ("#/kit", "Jobs"),
    ):
        page.page.evaluate("document.querySelector('.content').scrollTop = 400")
        page.page.goto(f"{page.portal.url}/{route}")
        screen = page.page.locator("[data-test=screen]")
        expect(screen).to_have_attribute("data-panel", route.split("/")[1])
        page.ready()
        # this route's own announcement: the effect that writes it has put the content back to its top
        expect(page.page.locator("[data-test=announce]")).to_have_text(f"Opened {title}")
        assert page.page.evaluate("document.querySelector('.content').scrollTop") == 0
        assert page.page.evaluate("document.querySelector('.top').offsetHeight") == 48
        assert page.page.evaluate("document.querySelector('.side').offsetWidth") == 212
        assert page.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.page.evaluate(
            "document.querySelector('.content').scrollWidth <= document.querySelector('.content').clientWidth"
        )
        assert page.page.evaluate("scrollY") == 0
        assert page.page.evaluate("document.documentElement.scrollHeight <= innerHeight")
    assert page.console == []


def test_groups_fold_remember_it_and_keep_the_current_one_open(page: Page) -> None:
    page.sign_in("#/help")
    group = page.page.locator(".nav-group[data-section=engineering]")
    expect(group.locator("a[data-panel=kit]")).to_have_count(2)
    expect(group.locator("a[data-panel=kit][data-view=''] .count")).to_have_text("3")
    expect(group.locator("a[data-view=states] .count")).to_have_count(0)
    group.locator("button").click()
    expect(group.locator("a")).to_have_count(0)
    expect(group.locator("button .count")).to_have_text("3")  # what waits stays visible on a folded group
    page.page.reload()
    page.ready()
    expect(group.locator("button")).to_have_attribute("aria-expanded", "false")
    page.page.goto(f"{page.portal.url}/#/kit/states")
    expect(group.locator("a[aria-current=page]")).to_have_attribute("data-view", "states")
    expect(page.page.locator("h1")).to_have_text("States")


def test_the_foot_shows_the_connection_and_notices_open_the_inbox(page: Page) -> None:
    page.sign_in("#/kit")
    foot = page.page.locator("[data-test=connection]")
    expect(foot).to_contain_text("free")
    expect(foot).to_contain_text("wh-small")
    bell = page.page.locator("[data-test=notices]")
    expect(bell).to_have_attribute("aria-label", "Notices: 3 items waiting")
    bell.click()
    menu = page.page.locator("[data-test=notices-menu]")
    expect(menu).to_contain_text("Release the held run")
    assert violations(page.page) == []
    page.page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(bell).to_be_focused()
    bell.click()
    menu.get_by_text("Release the held run").click()
    expect(page.page).to_have_url(re.compile(r"#/kit/states$"))


def test_the_foot_never_shows_a_profile_this_machine_does_not_have(framed: Framed, page: Page, tmp_path: Path) -> None:
    assert framed.port
    (tmp_path / "databrickscfg").write_text("[another]\n", encoding="utf-8")
    page.sign_in("#/kit")
    foot = page.page.locator("[data-test=connection]")
    expect(foot).to_contain_text("wrong setting")
    expect(foot).not_to_contain_text("free")
    page.shot("foot-wrong-profile")
    (tmp_path / "databrickscfg").write_text("no section\n", encoding="utf-8")
    page.page.reload()
    page.ready()
    expect(foot).to_contain_text("not checked")


@pytest.mark.parametrize("framed", [False, True], indirect=True)
def test_a_create_link_is_offered_only_when_the_portal_writes(framed: Framed, page: Page) -> None:
    page.sign_in("#/kit")
    writes = not framed.app.state.portal.read_only
    expect(page.page.locator("[data-test=nav-new]")).to_have_count(1 if writes else 0)
    expect(page.page.locator("[data-test=connection]")).to_contain_text(
        re.compile("Connected" if writes else "read-only")
    )


def test_the_components_work_and_pass_the_check_in_both_themes(page: Page) -> None:
    page.sign_in("#/kit")
    rows = page.page.locator("[data-test=kit-table] tbody tr")
    expect(rows).to_have_count(4)
    page.page.click("[data-row=close] button")
    expect(page.page.locator("[data-test=took]")).to_have_text("3 h 12 min")
    expect(page.page.locator("[data-row=close]")).to_have_class("selected")
    page.page.click("[data-test=kit-chips] [data-value=sales]")
    expect(rows).to_have_count(2)
    page.page.fill("[data-test=kit-search]", "nothing")
    expect(rows).to_have_text("No job matches.")
    page.page.fill("[data-test=kit-search]", "")
    page.page.click("[data-test=kit-chips] [data-value='']")
    page.page.focus("[data-test=kit-tabs] [aria-selected=true]")
    page.page.keyboard.press("ArrowRight")
    expect(page.page.locator("[data-test=kit-tabs] [data-view=plan]")).to_have_attribute("aria-selected", "true")
    page.shot("kit")
    for route in ("#/kit", "#/kit/states"):
        page.page.goto(f"{page.portal.url}/{route}")
        page.page.wait_for_selector("[data-test=screen]")
        for _ in range(2):
            assert violations(page.page) == []
            page.page.click("[data-test=theme]")
    page.shot("kit-states")
    assert page.page.locator("[style]").count() == 0
    assert page.console == []


@pytest.mark.parametrize("size", [(1440, 360), (980, 360), (480, 420)])
def test_the_foot_stays_in_the_window_while_only_the_groups_scroll(page: Page, size: tuple[int, int]) -> None:
    width, height = size
    page.page.set_viewport_size({"width": width, "height": height})
    page.sign_in("#/kit")
    if width < 720:
        page.page.get_by_role("button", name="Navigation").click()
    groups = page.page.locator(".nav-scroll")
    foot = page.page.locator("[data-test=connection]")
    expect(foot).to_be_in_viewport(ratio=1)
    assert groups.evaluate("(e) => e.scrollHeight > e.clientHeight")  # the window is shorter than the navigation
    before = foot.bounding_box()
    groups.evaluate("(e) => { e.scrollTop = e.scrollHeight; }")
    assert groups.evaluate("(e) => e.scrollTop") > 0
    assert foot.bounding_box() == before
    assert page.page.evaluate("document.querySelector('.side').scrollTop") == 0
    expect(groups.locator("a").last).to_be_in_viewport()
    assert page.console == []


def test_the_navigation_folds_behind_a_button_on_a_narrow_window(page: Page) -> None:
    page.page.set_viewport_size({"width": 480, "height": 800})
    page.sign_in("#/kit")
    nav = page.page.locator("#portal-nav")
    expect(nav).to_be_hidden()
    page.page.get_by_role("button", name="Navigation").click()
    expect(nav).to_be_visible()
    nav.locator("a[data-view=states]").click()
    expect(nav).to_be_hidden()
    assert page.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
