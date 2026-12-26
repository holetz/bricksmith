"""The Genie screen in Chromium over a fake Genie API: the spaces table, then one space's messages and a triage."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.genie.triage import TriageStore, make_row
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.fixtures.portal_browser import fail_until_asked
from tests.unit.portal.browser.harness import TOKEN, Harness, Point
from tests.unit.portal.test_portal_genie import FakeApi, FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Route

    from tests.fixtures.portal_browser import Page


class GenieHarness(Harness):
    """The portal with only the Genie panel, over fakes and a triage log in the test's directory."""

    def __init__(self, root: Path) -> None:
        project = root / "demo-project"
        project.mkdir()
        self.work = FakeWork()
        self.root = root
        panel = Genie(api=FakeApi(), work=self.work)
        registry = Registry.load(builtins=(), plugins=[Point(panel)])
        self.hold_port()
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        tables = {"genie": {"triage_path": str(root / "triage.jsonl")}}
        config = PortalConfig(profile="bricksmith-free", refresh_seconds=600, tables=tables)
        self.app = create_portal(registry, project=project, config=config, allowed_hosts=hosts, session=self.session)


PORTAL_FIXTURE = "genie_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def genie_portal(tmp_path: Path) -> Iterator[GenieHarness]:
    started = GenieHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_the_spaces_table_leads_to_the_conversations_of_the_chosen_space(page: Page) -> None:
    page.sign_in("#/genie")
    page.page.wait_for_selector("[data-test=space][data-id=s1]")
    expect(page.page.locator("[data-test=detail]")).to_contain_text("c.s.orders", use_inner_text=True)
    page.shot("genie-spaces")
    page.page.click("[data-test=open-conversations]")
    page.page.wait_for_selector("[data-test=message]")
    assert page.page.url.endswith("#/genie/conversations")
    assert not page.console


def test_a_message_waits_until_it_is_triaged(page: Page, genie_portal: GenieHarness) -> None:
    page.sign_in("#/genie/conversations")
    rows = page.page.locator("[data-test=message]")
    expect(rows).to_have_count(2)  # the failed one and the one with negative feedback
    filters = page.page.locator("[data-test=filter] button")
    expect(filters).to_contain_text(["To triage · 2", "Failed · 1", "Negative feedback · 1"], use_inner_text=True)
    expect(page.page.locator("[data-test=failed]")).to_contain_text("boom", use_inner_text=True)
    page.shot("genie-conversations")
    page.page.select_option("[data-test=triage-class]", "join")
    page.page.select_option("[data-test=triage-decision]", "fix")
    page.page.click("[data-test=triage-save]")
    expect(page.page.locator("[data-test=triage-notice]")).to_contain_text("spec #321", use_inner_text=True)
    expect(rows).to_have_count(1)
    expect(page.page.locator("[data-test=triaged]")).to_contain_text("join → fix", use_inner_text=True)
    assert genie_portal.work.captured[0][0] == "Genie fix: margin?"
    assert not page.console


@pytest.mark.parametrize("path", ["classes", "panels"])
def test_a_refused_read_the_form_needs_is_shown_with_a_way_to_try_again(page: Page, path: str) -> None:
    page.sign_in("#/genie")
    page.page.wait_for_selector("[data-test=open-conversations]")
    pattern = "**/api/panels/genie/classes" if path == "classes" else "**/api/panels"
    page.page.route(pattern, lambda route: route.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=open-conversations]")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("[data-test=error]")).to_contain_text("source down", use_inner_text=True)
    page.page.unroute(pattern)
    detail.locator("[data-test=error] button").click()
    expect(detail.locator("[data-test=triage-form]")).to_be_visible()


def test_a_failed_read_after_a_triage_says_the_list_is_out_of_date(page: Page) -> None:
    page.sign_in("#/genie/conversations")
    page.page.wait_for_selector("[data-test=triage-form]")
    pattern = "**/api/panels/genie/messages?*"
    page.page.route(pattern, lambda route: route.fulfill(status=503, json={"error": "source down"}))
    page.page.select_option("[data-test=triage-class]", "join")
    page.page.click("[data-test=triage-save]")
    expect(page.page.locator("[data-test=stale]")).to_contain_text("saved", use_inner_text=True)
    page.page.unroute(pattern)
    page.page.click("[data-test=stale-retry]")
    expect(page.page.locator("[data-test=stale]")).to_have_count(0)
    expect(page.page.locator("[data-test=message]")).to_have_count(1)


def _two_conversations(route: Route) -> None:
    rows = [{"id": "c1", "title": "Q1", "created": "1"}, {"id": "c2", "title": "Q2", "created": "2"}]
    route.fulfill(json={"conversations": rows, "more": False})


def test_counts_over_part_of_the_conversations_say_so_and_none_read_means_no_count(page: Page) -> None:
    page.sign_in("#/genie")
    page.page.wait_for_selector("[data-test=open-conversations]")
    page.page.route("**/api/panels/genie/conversations?*", _two_conversations)
    refusal = {"status": 503, "json": {"error": "source down"}}
    page.page.route("**/api/panels/genie/messages?*conversation=c2", lambda route: route.fulfill(**refusal))
    page.page.click("[data-test=open-conversations]")
    filters = page.page.locator("[data-test=filter] button")
    expect(filters).to_have_text(
        ["To triage · at least 2", "Failed · at least 1", "Negative feedback · at least 1", "Triaged",
         "All messages · at least 3"], use_inner_text=True,
    )  # fmt: skip
    page.page.route("**/api/panels/genie/messages?*", lambda route: route.fulfill(**refusal))
    page.page.goto(f"{page.portal.url}/#/genie")
    page.page.click("[data-test=open-conversations]")
    expect(page.page.locator("[data-test=unread]")).to_contain_text("None of the 2", use_inner_text=True)
    expect(page.page.locator("[data-test=filter]")).to_have_count(0)


def test_a_listing_with_more_pages_reads_as_a_floor(page: Page) -> None:
    space = {"id": "s1", "title": "Sales", "description": "", "sources": ["c.s.orders"]}
    page.page.route("**/api/panels/genie/spaces", lambda r: r.fulfill(json={"spaces": [space], "more": True}))
    page.sign_in("#/genie")
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("Genie spaces\nat least 1", use_inner_text=True)
    expect(figures).to_contain_text("Source tables of these spaces\nat least 1", use_inner_text=True)
    page.page.goto(f"{page.portal.url}/#/genie/conversations")
    expect(page.page.locator("[data-test=genie]")).to_contain_text(
        "The workspace has more spaces than the list offers.", use_inner_text=True
    )


@pytest.mark.parametrize("path", ["conversations", "messages"])
def test_a_next_page_of_conversations_or_messages_reads_as_a_floor(page: Page, path: str) -> None:
    def answer(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "more": True})

    page.sign_in("#/genie")
    page.page.wait_for_selector("[data-test=open-conversations]")
    page.page.route(f"**/api/panels/genie/{path}?*", answer)
    page.page.click("[data-test=open-conversations]")
    expect(page.page.locator("[data-test=filter] button[data-value=all]")).to_contain_text(
        "at least", use_inner_text=True
    )


def test_a_space_that_lists_no_source_makes_the_total_a_floor(page: Page) -> None:
    spaces = [
        {"id": "s1", "title": "Sales", "description": "", "sources": ["c.s.orders"]},
        {"id": "s2", "title": "Unread", "description": "", "sources": []},
    ]
    page.page.route("**/api/panels/genie/spaces", lambda r: r.fulfill(json={"spaces": spaces, "more": False}))
    page.sign_in("#/genie")
    expect(page.page.locator("[data-test=figures]")).to_contain_text(
        "Source tables of these spaces\nat least 1", use_inner_text=True
    )
    row = page.page.locator("[data-test=space][data-id=s2]")
    expect(row).to_contain_text("—", use_inner_text=True)
    row.locator(".row-pick").click()
    expect(page.page.locator("[data-test=detail]")).to_contain_text("Sources\n—", use_inner_text=True)


@pytest.mark.parametrize(
    ("view", "read", "empty", "text"),
    [
        ("#/genie", "spaces", {"spaces": [], "more": False}, "No Genie spaces in this workspace."),
        ("#/genie", "spaces", {"spaces": [], "more": True}, "the workspace has more"),
        ("#/genie/conversations", "conversations?*", {"conversations": [], "more": False}, "No conversations in"),
        ("#/genie/conversations", "conversations?*", {"conversations": [], "more": True}, "the space has more"),
    ],
)
def test_a_failed_or_empty_genie_read_shows_no_count(
    page: Page, view: str, read: str, empty: dict[str, object], text: str
) -> None:
    pattern = f"**/api/panels/genie/{read}"
    release = fail_until_asked(
        page.page,
        pattern,
        lambda r: r.fulfill(status=503, json={"error": "source down"}),
        then=lambda r: r.fulfill(json=empty),
    )
    page.sign_in(view)
    screen = page.page.locator("[data-test=genie]")
    expect(screen.locator("[data-test=error]")).to_contain_text("source down", use_inner_text=True)
    expect(screen.locator("[data-test=figures], [data-test=filter]")).to_have_count(0)
    release()
    screen.locator("[data-test=error] button").click()
    expect(screen).to_contain_text(text, use_inner_text=True)
    expect(screen.locator("[data-test=figures], [data-test=filter]")).to_have_count(0)


def test_a_failed_triage_log_read_shows_no_triage_count(page: Page) -> None:
    page.page.route("**/api/panels/genie/triage", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.sign_in("#/genie")
    screen = page.page.locator("[data-test=genie]")
    expect(screen.locator("[data-test=error]")).to_contain_text("source down", use_inner_text=True)
    expect(screen.locator("[data-test=figures]")).to_have_count(0)


def test_a_saved_triage_shows_in_the_spaces_view_without_waiting_for_the_refresh(page: Page) -> None:
    page.sign_in("#/genie")
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("Messages triaged\n0", use_inner_text=True)
    page.page.click("[data-test=open-conversations]")
    page.page.select_option("[data-test=triage-class]", "join")
    page.page.select_option("[data-test=triage-decision]", "fix")
    page.page.click("[data-test=triage-save]")
    expect(page.page.locator("[data-test=triage-notice]")).to_contain_text("spec #321", use_inner_text=True)
    page.page.goto(f"{page.portal.url}/#/genie")
    expect(figures).to_contain_text("Messages triaged\n1", use_inner_text=True)
    expect(page.page.locator("[data-test=detail]")).to_contain_text("Captured as specs\n1", use_inner_text=True)


def test_the_nav_badge_is_the_backlog_of_the_log(page: Page, tmp_path: Path) -> None:
    row = {"at": "2026-12-01T00:00:00+00:00", "space": "s1", "conversation": "c1", "message": "m1", "class": "join",
           "decision": "backlog", "spec": ""}  # fmt: skip
    (tmp_path / "triage.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    page.sign_in("#/genie")
    expect(page.page.locator("nav a[data-panel=genie][data-view=''] .count")).to_have_text("1", use_inner_text=True)
    expect(page.page.locator("[data-test=figures]")).to_contain_text("Messages in the backlog\n1", use_inner_text=True)


@pytest.mark.parametrize(("more", "empty"), [(False, "No message matches"), (True, "No message read matches")])
def test_a_filter_that_matches_nothing_says_whether_everything_was_read(page: Page, *, more: bool, empty: str) -> None:
    def answer(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "more": more})

    page.page.route("**/api/panels/genie/conversations?*", answer)
    page.sign_in("#/genie/conversations")
    page.page.click("[data-test=filter] button[data-value=triaged]")
    screen = page.page.locator("[data-test=genie]")
    expect(screen).to_contain_text(f"{empty} this filter.", use_inner_text=True)
    expect(screen).to_contain_text("recent conversation", use_inner_text=True)
    expect(screen.get_by_text("The space has more conversations.")).to_have_count(int(more))


# -- lines of the triage log that cannot be read ------------------------------------------------------------


def _log(portal: GenieHarness, *decisions: str, damaged: int = 1) -> None:
    """Write one row per decision with the real writer, then ``damaged`` cut lines."""
    store = TriageStore(portal.root / "triage.jsonl")
    for number, decision in enumerate(decisions):
        ids = {"space": "s1", "conversation": "c1", "message": f"old{number}", "spec": ""}
        store.append(make_row(**ids, cls="join", decision=decision, note="", by="local"))
    store.path.parent.mkdir(parents=True, exist_ok=True)
    with store.path.open("ab") as handle:
        handle.write(b'{"space": "s1"\n' * damaged)


def test_a_partly_read_log_says_so_and_its_figures_are_floors(page: Page, genie_portal: GenieHarness) -> None:
    _log(genie_portal, "backlog")
    page.sign_in("#/genie")
    notice = page.page.locator("[data-test=log-unread]")
    expect(notice).to_contain_text("1 line of the triage log", use_inner_text=True)
    expect(notice).to_contain_text("[portal.genie] triage_path")
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("Messages triaged\nat least 1", use_inner_text=True)
    expect(figures).to_contain_text("Messages in the backlog\nat least 1", use_inner_text=True)
    expect(page.page.locator("[data-test=detail]")).to_contain_text("Captured as specs\n—", use_inner_text=True)
    page.page.click("[data-test=open-conversations]")
    expect(notice).to_be_visible()
    triaged = page.page.locator("[data-test=filter] button[data-value=triaged]")
    expect(triaged).to_have_text("Triaged", use_inner_text=True)
    triaged.click()
    expect(page.page.locator("[data-test=genie]")).to_contain_text("No message read matches this filter.")


@pytest.mark.parametrize(("damaged", "figure"), [(1, "—"), (0, "0")])
def test_a_log_with_no_readable_row_never_counts_zero_over_unread_lines(
    page: Page, genie_portal: GenieHarness, damaged: int, figure: str
) -> None:
    _log(genie_portal, damaged=damaged)
    page.sign_in("#/genie")
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text(f"Messages in the backlog\n{figure}", use_inner_text=True)
    expect(page.page.locator("[data-test=log-unread]")).to_have_count(damaged)


def test_a_failed_log_read_keeps_the_last_figures_and_their_notice(page: Page, genie_portal: GenieHarness) -> None:
    _log(genie_portal, "backlog")
    page.sign_in("#/genie")
    page.page.wait_for_selector("[data-test=log-unread]")
    refusal = {"status": 503, "json": {"error": "source down"}}
    page.page.route("**/api/panels/genie/triage", lambda r: r.fulfill(**refusal))
    page.page.get_by_title("Read again now", exact=False).click()
    expect(page.page.locator("[data-test=behind]")).to_contain_text("source down")
    expect(page.page.locator("[data-test=log-unread]")).to_be_visible()
    expect(page.page.locator("[data-test=figures]")).to_contain_text("at least 1", use_inner_text=True)


@pytest.mark.parametrize("state", ["loading", "failed", "no-fix", "read"])
def test_the_lead_promises_a_spec_only_once_fix_is_offered(page: Page, state: str) -> None:
    held: list[Route] = []

    def answer(route: Route) -> None:
        if state == "loading":
            held.append(route)
        elif state == "failed":
            route.fulfill(status=503, json={"error": "source down"})
        else:
            decisions = ["backlog", "discard"] if state == "no-fix" else ["fix", "backlog", "discard"]
            route.fulfill(json={"classes": {"join": "x"}, "decisions": decisions})

    page.page.route("**/api/panels/genie/classes", answer)
    page.sign_in("#/genie/conversations")
    lead = page.page.locator("[data-test=genie]")
    expect(page.page.locator("[data-test=message]").first).to_be_visible()
    if state in ("read", "no-fix"):
        expect(lead).to_contain_text("kept in the backlog or discarded.")
    else:
        expect(lead).not_to_contain_text("kept in the backlog")
    expect(lead.get_by_text("captured as a spec,", exact=False)).to_have_count(1 if state == "read" else 0)
    for route in held:
        route.abort()


@pytest.mark.parametrize("how", ["space", "read-again"])
def test_failed_classes_are_read_again(page: Page, how: str) -> None:
    spaces = [{"id": i, "title": t, "description": "", "sources": []} for i, t in (("s1", "Sales"), ("s2", "Stock"))]
    page.page.route("**/api/panels/genie/spaces", lambda r: r.fulfill(json={"spaces": spaces, "more": False}))
    pattern = "**/api/panels/genie/classes"
    page.page.route(pattern, lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.sign_in("#/genie/conversations")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("[data-test=error]")).to_contain_text("source down")
    page.page.unroute(pattern)
    if how == "space":
        page.page.select_option("[data-test=space-select]", "s2")
    else:
        page.page.get_by_title("Read again now", exact=False).click()
    expect(page.page.locator("[data-test=genie]")).to_contain_text("captured as a spec")
