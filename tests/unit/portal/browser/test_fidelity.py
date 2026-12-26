"""Every route of every built-in panel, in both themes at 980 px and 1440 px, under long names: layout and contrast."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.fidelity import (
    CHARTED,
    CHARTS,
    COVERED,
    CUT,
    GAPS,
    INK,
    LAYOUT,
    PROJECT,
    ROUTES,
    SPACED,
    TITLE,
    WIDTH,
    Everything,
    LongStability,
    address,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

WIDTHS = (980, 1440)
#: The panels whose screens name something of the project; the others (settings, states, about) name nothing long.
NAMED = [p for p in ROUTES if p not in {"settings", "states", "about"}]


@pytest.fixture(scope="module")
def filled_portal(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Everything]:
    """One portal for the module: the checks only read."""
    with pytest.MonkeyPatch.context() as patch:
        started = Everything(tmp_path_factory.mktemp("everything"), patch)
        started.start()
        yield started
        started.stop()


@pytest.fixture(scope="module", params=["light", "dark"])
def walker(request: pytest.FixtureRequest, browser: Any, filled_portal: Everything) -> Iterator[Page]:  # noqa: ANN401
    """One signed-in page per theme, moved from route to route as a person does."""
    context = new_context(browser)
    page = Page(context, filled_portal, filled_portal.shots)
    page.page.clock.set_fixed_time(filled_portal.today)  # midnight may pass before a test reads the run of that day
    page.sign_in()
    page.page.evaluate("(t) => localStorage.setItem('portal-theme', t)", request.param)
    page.page.reload()
    page.ready()
    expect(page.page.locator("html")).to_have_attribute("data-theme", request.param)
    yield page
    context.close()


def open_route(walker: Page, panel: str, view: str) -> None:
    """Follow the address and wait for the new screen's own data."""
    walker.page.evaluate("(hash) => { location.hash = hash; }", address(panel, view))
    expect(walker.page.locator("[data-test=screen]")).to_have_attribute("data-panel", panel)
    walker.ready()
    expect(walker.page.locator("[data-test=screen] h1")).to_be_visible()
    expect(walker.page.locator(".mon .skeleton")).to_have_count(0)
    for chart in CHARTED.get((panel, view), ()):
        expect(walker.page.locator(f"[data-test={chart}] canvas").first).to_be_visible()


def test_the_status_rows_of_the_fixture_count_the_alerts_of_its_queue() -> None:
    fake = LongStability()
    assert sum(r["open_alerts"] for r in fake.status()) == len(fake.alerts()) == 4


def test_home_has_every_block_of_the_kept_answers(walker: Page) -> None:
    open_route(walker, "home", "")
    for block in ("next", "events", "health", "next-notes"):
        expect(walker.page.locator(f"[data-test={block}]")).to_be_visible()
    expect(walker.page.locator("[data-test=health] tbody tr")).to_have_count(3)


CASES = [(panel, view) for panel, views in ROUTES.items() for view in views]


@pytest.mark.parametrize(("panel", "view"), CASES, ids=[address(*c)[2:42] for c in CASES])
def test_a_route_keeps_the_layout_and_every_text_reads(walker: Page, panel: str, view: str) -> None:
    found = {}
    for width in WIDTHS:
        walker.page.set_viewport_size({"width": width, "height": 860})
        open_route(walker, "help" if panel != "help" else "states", "")
        open_route(walker, panel, view)
        found[width] = [
            *walker.page.evaluate(LAYOUT), *walker.page.evaluate(INK), *violations(walker.page),
            *walker.page.evaluate(CHARTS, CHARTED.get((panel, view), ())),
        ]  # fmt: skip
        if panel == "settings" and width == WIDTHS[-1]:  # one group at a time is shown, so each is opened
            groups = walker.page.locator("[data-test=settings] [data-pick]")
            expect(groups).to_have_count(6)
            for group in groups.all():
                group.click()
                expect(walker.page.locator(f"[data-group={group.get_attribute('data-pick')}]")).to_be_visible()
                found[width] += [*walker.page.evaluate(INK), *violations(walker.page)]
    assert found == {width: [] for width in WIDTHS}
    assert walker.console == []


@pytest.mark.parametrize(("panel", "view"), CASES, ids=[address(*c)[2:42] for c in CASES])
def test_a_route_opens_at_its_top(walker: Page, panel: str, view: str) -> None:
    open_route(walker, "help" if panel != "help" else "states", "")
    # A screen that loads gets short and loses its scroll by itself, so for this check no screen may get short.
    walker.page.evaluate(
        "() => { const s = new CSSStyleSheet(); s.replaceSync('.screen { min-height: 3000px; }');"
        " document.adoptedStyleSheets = [s]; document.querySelector('.content').scrollTop = 400; }"
    )
    top = "() => document.querySelector('.content').scrollTop"
    try:
        assert walker.page.evaluate(top) == 400
        open_route(walker, panel, view)
        assert (walker.page.evaluate(top), walker.page.evaluate("() => scrollY")) == (0, 0)
    finally:
        walker.page.evaluate("() => { document.adoptedStyleSheets = []; }")


@pytest.mark.parametrize(("panel", "view"), CASES, ids=[address(*c)[2:42] for c in CASES])
def test_a_screen_fills_the_shell_and_the_assistant_covers_no_control(walker: Page, panel: str, view: str) -> None:
    found = {}
    for width in WIDTHS:
        walker.page.set_viewport_size({"width": width, "height": 860})
        open_route(walker, panel, view)
        required = SPACED.get((panel, view), ())
        found[width] = [item for check in (WIDTH, GAPS, CUT, COVERED) for item in walker.page.evaluate(check, required)]
    assert found == {width: [] for width in WIDTHS}


def test_every_builtin_panel_has_data_and_every_entry_a_route(walker: Page, filled_portal: Everything) -> None:
    assert len(PROJECT) == 30
    assert {p.id for p in filled_portal.registry.panels} == set(ROUTES)
    for panel in filled_portal.registry.panels:
        assert {link.view for link in panel.links} <= {*ROUTES[panel.id], ""}, panel.id
    panels = walker.page.request.get(f"{filled_portal.url}/api/panels").json()["panels"]
    assert {p["id"]: p["summary"]["reason"] for p in panels if p["summary"]["reason"]} == {}


@pytest.mark.parametrize("panel", NAMED)
def test_the_screens_show_names_of_the_promised_length(walker: Page, panel: str) -> None:
    open_route(walker, panel, "")
    longest = walker.page.evaluate(
        "() => Math.max(...[...document.querySelectorAll('.screen *')].flatMap((e) => [...e.childNodes])"
        ".filter((n) => n.nodeType === 3).map((n) => n.nodeValue.trim().length))"
    )
    assert longest >= TITLE - 1, panel


@pytest.mark.parametrize("block", ["palette", "account-menu"])
def test_a_block_of_the_top_bar_keeps_the_layout_and_reads(walker: Page, block: str) -> None:
    found = {}
    for width in WIDTHS:
        walker.page.set_viewport_size({"width": width, "height": 860})
        open_route(walker, "help", "")
        opener = "open-palette" if block == "palette" else "account"
        walker.page.locator(f"[data-test={opener}]").click()
        opened = walker.page.locator(f"[data-test={block}]")
        if block == "palette":
            expect(walker.page.locator("[data-test=palette-pending]")).to_have_count(0)
            opened.locator("input").fill("seed")  # the long names of every kind
            expect(opened.locator("[role=group][data-kind=datasets] li").first).to_be_visible()
        expect(opened).to_be_visible()
        box = opened.bounding_box()
        assert box is not None
        assert box["x"] >= 0
        assert box["x"] + box["width"] <= width
        assert opened.evaluate("(e) => e.scrollWidth <= e.clientWidth")  # a long name takes no room sideways
        found[width] = [*walker.page.evaluate(LAYOUT), *walker.page.evaluate(INK), *violations(walker.page)]
        walker.page.keyboard.press("Escape")
        expect(opened).to_have_count(0)
    assert found == {width: [] for width in WIDTHS}
    assert walker.console == []
