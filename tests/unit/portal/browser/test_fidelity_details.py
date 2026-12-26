"""What the whole portal keeps while it is used: the focus when data arrives, and the colours a legend promises."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.fixtures.browser_session import UNDRAWN, wait_for_charts
from tests.fixtures.portal_browser import EXPECT_TIMEOUT_MS, Page, new_context
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.fidelity import (
    CHARTS,
    INK,
    LOST,
    REMEMBER,
    ROUTES,
    STATES,
    Everything,
    State,
    address,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Route

CASES = [(panel, view) for panel, views in ROUTES.items() for view in views]
NAMES = [address(*case)[2:42] for case in CASES]
#: Two frames, each with the work a component starts once it is drawn (it asks for its data, it draws its chart): the
#: page queues that work from a frame as this does, and earlier.
DRAWN = """async () => {
  for (let n = 0; n < 2; n += 1) await new Promise((done) => requestAnimationFrame(() => setTimeout(done)));
}"""
#: Keeps the reads the screen asked for and has no answer to, from the moment it asks: a request that has not left the
#: page yet is one of them.
ASKED = """(() => {
  const ask = window.fetch.bind(window);
  window.asked = new Map();
  window.fetch = async (path, init) => {
    const mine = Symbol(path);
    window.asked.set(mine, `no answer to ${path}`);
    try {
      const reply = await ask(path, init);
      await reply.clone().text();
      return reply;
    } finally {
      window.asked.delete(mine);
    }
  };
})()"""
#: What the page still waits for, before and after it draws: an answer, a block that loads, a chart that is not drawn.
#: Empty once the screen shows its data.
WAITS = (
    f"async () => {{ const drawn = {DRAWN}, undrawn = {UNDRAWN};"
    """
  const now = () => [
    ...window.asked.values(),
    ...[...document.querySelectorAll("[data-test=screen] .skeleton, [data-test=screen] [role=status]")]
      .filter((e) => !e.closest("[data-sample]") && (e.matches(".skeleton") || e.textContent.trim() === "Loading…"))
      .map(() => "a block that loads"),
    ...undrawn("[data-test=screen]"),
  ];
  const before = now();
  await drawn();
  return [...before, ...now()];
}"""
)


@pytest.fixture(scope="module")
def busy_portal(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Everything]:
    """One portal for the module: the checks only read."""
    with pytest.MonkeyPatch.context() as patch:
        started = Everything(tmp_path_factory.mktemp("details"), patch)
        started.start()
        yield started
        started.stop()


@pytest.fixture(scope="module")
def visitor(browser: Any, busy_portal: Everything) -> Iterator[Page]:  # noqa: ANN401
    """One signed-in page, moved from route to route as a person does."""
    context = new_context(browser, viewport={"width": 1440, "height": 900})
    context.add_init_script(ASKED)
    page = Page(context, busy_portal, busy_portal.shots)
    page.sign_in()
    yield page
    context.close()


def go(visitor: Page, panel: str, view: str) -> None:
    """Follow the address until the screen shows its data."""
    visitor.page.evaluate("(hash) => { location.hash = hash; }", address(panel, view))
    expect(visitor.page.locator("[data-test=screen]")).to_have_attribute("data-panel", panel)
    settled(visitor)


def settled(visitor: Page) -> None:
    """Wait until every read has its answer, nothing loads and every chart is drawn."""
    visitor.page.evaluate(DRAWN)  # an address or a press changed just now: what it asks for is asked
    visitor.ready()
    deadline = time.monotonic() + EXPECT_TIMEOUT_MS / 1000
    while waits := visitor.page.evaluate(WAITS):
        assert time.monotonic() < deadline, waits


@pytest.mark.parametrize(("panel", "view"), CASES, ids=NAMES)
def test_arriving_data_takes_no_control_away(visitor: Page, panel: str, view: str) -> None:
    page = visitor.page
    go(visitor, "about" if panel != "about" else "help", "")
    held: list[Route] = []
    page.route("**/api/**", held.append)
    try:
        page.evaluate("() => { window.kept = new Map(); }")
        page.evaluate("(hash) => { location.hash = hash; }", address(panel, view))
        expect(page.locator("[data-test=screen]")).to_have_attribute("data-panel", panel)
        expect(page.locator("main")).to_be_focused()
        deadline = time.monotonic() + EXPECT_TIMEOUT_MS / 1000
        shown = 0
        # One answer at a time, so a control drawn by the first read is there when the second lands. It ends when the
        # page waits for nothing, and stays that way for a while: what moves the focus late is still seen.
        while shown < 5:
            waits = page.evaluate(WAITS)
            page.evaluate(REMEMBER)
            shown = 0 if waits or held else shown + 1
            if held:
                route = held.pop(0)
                with page.expect_event("requestfinished", lambda r, mine=route.request: r == mine):
                    route.continue_()
                deadline = time.monotonic() + EXPECT_TIMEOUT_MS / 1000
            assert time.monotonic() < deadline, waits
        assert page.evaluate(LOST) == []
        # the capture view is a dialog, and a dialog takes the focus when it opens
        expect(page.locator("[role=dialog] input" if view == "new" else "main").first).to_be_focused()
    finally:
        page.unroute("**/api/**")  # lets go what a check that failed left held: the next test uses this page
        settled(visitor)


@pytest.mark.parametrize(("panel", "view"), CASES, ids=NAMES)
def test_a_refresh_keeps_every_control_and_the_focus(visitor: Page, panel: str, view: str) -> None:
    page = visitor.page
    go(visitor, panel, view)
    page.evaluate("() => { window.kept = new Map(); }")
    assert page.evaluate(REMEMBER) > 10
    page.evaluate(
        "() => { const all = [...window.kept.keys()].filter((e) => e.closest('.screen'));"
        " window.last = all[all.length - 1] || document.querySelector('main'); window.last.focus(); }"
    )
    focused = "() => document.activeElement === window.last"
    assert page.evaluate(focused)
    with page.expect_response("**/api/panels"):
        page.evaluate("() => document.querySelector('[data-test=refresh]').click()")
    settled(visitor)
    assert page.evaluate(LOST) == []
    assert page.evaluate(focused)
    assert visitor.console == []


THEMES = pytest.mark.parametrize("theme", ["light", "dark"])

#: The colour of each legend entry by its word: a swatch, a dot or a small bar, whatever the legend draws.
LEGEND = """
(legend) => Object.fromEntries([...legend.querySelectorAll(":scope > span")].flatMap((entry) => {
  const mark = entry.querySelector(".swatch, .dot, rect");
  if (!mark) return [];
  const style = getComputedStyle(mark);
  const word = entry.textContent.replace(/^Specs /, "").trim().toLowerCase();
  return [[word, mark.tagName === "rect" ? style.fill : style.backgroundColor]];
}))
"""
#: The colour in the middle of a run's bar on the chart's canvas, by the state of its task.
DRAWN_BARS = """
(host) => {
  const chart = window.echarts.getInstanceByDom(host), canvas = host.querySelector("canvas");
  // read from a copy: reading the chart's own canvas makes the browser log a warning about its speed
  const copy = Object.assign(document.createElement("canvas"), { width: canvas.width, height: canvas.height });
  const scale = canvas.width / host.clientWidth, context = copy.getContext("2d", { willReadFrequently: true });
  context.drawImage(canvas, 0, 0);
  return Object.fromEntries(chart.getOption().series[1].data.map(([row, from, to, , state]) => {
    const [x, y] = chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [(from + to) / 2, row]);
    const [r, g, b] = context.getImageData(Math.round(x * scale), Math.round(y * scale), 1, 1).data;
    return [state, `rgb(${r}, ${g}, ${b})`];
  }));
}
"""
#: The line of a series that is drawn in another colour than the mark its legend takes. Both are read as the chart
#: resolved them, so a series that sets one of the two, or none, is compared by the palette colour it got for the other.
LINES = """
() => [...document.querySelectorAll(".screen [_echarts_instance_]")].flatMap((host) => {
  const chart = window.echarts.getInstanceByDom(host), option = chart.getOption();
  const named = new Set((option.legend || []).flatMap((l) => l.data.map((d) => d.name || d)));
  const lines = option.series.some((s) => s.type === "line");
  if (lines && !named.size) return [`no legend names the lines of ${host.dataset.test}`];
  const missing = [...named].filter((name) => !option.series.some((s) => s.name === name));
  const apart = chart.getModel().getSeries().filter((s) => named.has(s.name) && s.subType === "line").filter((s) => {
    const data = s.getData(), mark = data.getVisual("style")[data.getVisual("drawType")];
    if (!mark) return true;
    return s.get(["lineStyle", "opacity"]) !== 0 && (s.get(["lineStyle", "color"]) || mark) !== mark;
  });
  return missing.concat(apart.map((s) => s.name));
})
"""


def dress(visitor: Page, theme: str) -> None:
    """Change the theme the way the shell does, and wait until the charts are drawn in it."""
    visitor.page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
    settled(visitor)


@THEMES
def test_portfolio_bars_take_the_colours_of_their_legend(visitor: Page, theme: str) -> None:
    page = visitor.page
    go(visitor, "portfolio", "")
    dress(visitor, theme)
    if page.locator(".pf-caret[aria-expanded=false]:enabled").count():
        page.locator(".pf-caret[aria-expanded=false]:enabled").click()
    legend = page.locator(".pf-legend").evaluate(LEGEND)
    assert set(legend) == {"done", "in progress", "not started", "blocked"}
    assert len(set(legend.values())) == 4
    bars = page.locator(".portfolio .segbar").evaluate_all(
        "(all) => all.map((b) => [b.getAttribute('aria-label'), [...b.children].map((r) => getComputedStyle(r).fill)])"
    )
    assert len(bars) == 3  # the epic and its two waves
    for label, fills in bars:
        words = [part.split(" ", 1)[1] for part in label.split(", ")]
        assert fills == [legend[word] for word in words], label


@THEMES
def test_gantt_bars_and_row_marks_take_the_colours_of_their_legend(visitor: Page, theme: str) -> None:
    page = visitor.page
    go(visitor, "portfolio", "gantt")
    dress(visitor, theme)
    legend = page.locator(".pf-legend").evaluate(LEGEND)
    rows = page.locator(".gantt-name:has(.swatch)").evaluate_all(
        "(all) => all.map((r) => [r.querySelector('.note').textContent.split(' · ')[0].toLowerCase(),"
        " getComputedStyle(r.querySelector('.swatch')).backgroundColor])"
    )
    assert {word for word, _ in rows} == {"in progress", "not started", "blocked"}
    assert all(colour == legend[word] for word, colour in rows), (rows, legend)
    for state, word in (("building", "in progress"), ("open", "not started")):
        fill = page.locator(f".gantt .state-{state} .bar-shape").first.evaluate("(e) => getComputedStyle(e).fill")
        assert fill == legend[word], state


@THEMES
def test_refresh_bars_and_run_bars_take_the_colours_of_their_legend(visitor: Page, theme: str) -> None:
    page = visitor.page
    go(visitor, "bi", "models")
    dress(visitor, theme)
    legend = page.locator("[data-test=legend]").evaluate(LEGEND)
    bars = page.locator("svg.bars rect").evaluate_all(
        "(all) => all.map((r) => [r.querySelector('title').textContent.split(',')[0], getComputedStyle(r).fill])"
    )
    assert {word for word, _ in bars} == {"completed", "failed"}
    assert all(colour == legend[word] for word, colour in bars), (bars, legend)
    for run, states in (("r2", {"succeeded", "failed"}), ("r3", {"succeeded", "running"})):
        go(visitor, "runs", run)
        expect(page.locator("[data-test=run-id]")).to_have_text(run)
        dress(visitor, theme)
        legend = page.locator("[data-test=timeline-legend]").evaluate(LEGEND)
        assert set(legend) == {"planned duration, from the actual start", *states}
        drawn = page.locator("[data-test=timeline]").evaluate(DRAWN_BARS)
        assert drawn == {state: legend[state] for state in states}
    go(visitor, "runs", "w1")
    dress(visitor, theme)
    legend = page.locator("[data-test=timeline-legend]").evaluate(LEGEND)
    lanes = page.locator("[data-lane-task]").evaluate_all(
        "(all) => all.map((r) => [r.dataset.state, getComputedStyle(r).fill])"
    )
    assert lanes
    assert {state for state, _ in lanes} == set(legend)
    assert [colour for _, colour in lanes] == [legend[state] for state, _ in lanes]
    assert visitor.console == []


@THEMES
def test_monitoring_lights_take_the_colours_of_their_legend(visitor: Page, theme: str) -> None:
    page = visitor.page
    go(visitor, "stability", "")
    dress(visitor, theme)
    legend = page.locator(".mon .card-foot:has(.key)").evaluate(LEGEND)
    assert set(legend) == {"critical", "attention", "up to date"}
    assert len(set(legend.values())) == 3
    dots = page.locator("[data-test=catalog] .dot").evaluate_all(
        "(all) => all.map((d) => [d.title.toLowerCase(), getComputedStyle(d).backgroundColor])"
    )
    assert {word for word, _ in dots} == set(legend)
    assert all(colour == legend[word] for word, colour in dots), (dots, legend)
    words, seen = {"red": "critical", "yellow": "attention", "green": "up to date"}, set()
    for column in ("amount", "country"):  # one ends in a critical period, the other in one that asks for attention
        page.locator("[data-test=inspect] .reading button", has_text=column).click()
        expect(page.locator("[data-test=inspect] h3")).to_have_text(column)
        bars = page.locator("[data-test=inspect] .figure rect").evaluate_all(
            "(all) => all.map((r) => [r.getAttribute('class'), getComputedStyle(r).fill])"
        )
        assert bars
        assert all(colour == legend[words[light]] for light, colour in bars), (bars, legend)
        seen |= {light for light, _ in bars}
        go(visitor, "help", "")
        go(visitor, "stability", "")
        dress(visitor, theme)
    assert seen == set(words)


@THEMES
@pytest.mark.parametrize(
    ("panel", "view"), [("stability", "orders~series"), ("model-monitoring", "churn~series"), ("costs", "")]
)
def test_a_chart_line_takes_the_colour_of_its_legend(visitor: Page, panel: str, view: str, theme: str) -> None:
    go(visitor, panel, view)
    dress(visitor, theme)
    wait_for_charts(visitor.page, ".screen")
    assert visitor.page.evaluate(LINES) == []


def open_state(visitor: Page, state: State) -> None:
    """Open the route, press and fill what leads to the state, and wait for what it has to show."""
    page = visitor.page
    # no wait for a quiet network, as `go` does: what the state shows is what is waited for
    for panel, view in (("about", ""), (state.panel, state.view)):
        page.evaluate("(hash) => { location.hash = hash; }", address(panel, view))
        expect(page.locator("[data-test=screen]")).to_have_attribute("data-panel", panel)
    visitor.ready()
    for selector in state.press:
        page.locator(selector).first.click()
    if state.fill:
        form = page.locator("[data-test=settings-form]")
        for name, value in state.fill:
            field = form.locator(f"[name={name}], [data-field={name}]").first
            if field.evaluate("(e) => e.tagName") == "SELECT":
                field.select_option(value)
            else:
                field.fill(value)
        page.locator(state.then).click()
    expect(page.locator(state.shows).first).to_be_visible()
    expect(page.locator(".mon .skeleton")).to_have_count(0)
    page.evaluate(DRAWN)


@pytest.mark.parametrize("state", STATES.values(), ids=list(STATES))
def test_a_state_no_route_opens_reads(visitor: Page, state: State) -> None:
    open_state(visitor, state)
    found = {}
    for theme in ("light", "dark"):
        dress(visitor, theme)
        if state.panel in {"stability", "model-monitoring"}:
            expect(visitor.page.locator(".mon")).to_have_attribute("data-theme", theme)
            visitor.page.evaluate(DRAWN)
        page = visitor.page
        found[theme] = [*page.evaluate(INK), *violations(page), *page.evaluate(CHARTS, state.charts)]
    dress(visitor, "light")
    close = visitor.page.locator("[data-test=assistant-close]")
    if close.is_visible():
        close.click()
    visitor.page.keyboard.press("Escape")
    assert found == {"light": [], "dark": []}
