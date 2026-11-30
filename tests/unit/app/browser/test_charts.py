"""The rich charts of the Series tab in a real browser, offline: what each draws and how an interaction acts."""
# ruff: noqa: PT018 - dense assertions over a chart's drawn state

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from playwright.sync_api import expect

if TYPE_CHECKING:
    from tests.unit.app.browser.conftest import Session
    from tests.unit.app.browser.harness import Harness

CHART = "[data-test=chart]"
OPTION = "(sel) => echarts.getInstanceByDom(document.querySelector(sel)).getOption()"
INSTANCE = "const c = echarts.getInstanceByDom(document.querySelector(sel));"


def _run(session: Session, body: str, selector: str = CHART) -> Any:  # noqa: ANN401 - whatever the script returns
    """Run ``body`` in the page with ``c`` the ECharts instance of ``selector``."""
    return session.page.evaluate(f"(sel) => {{ {INSTANCE} {body} }}", selector)


def _open(session: Session, harness: Harness, tab: str = "series", entity: str = "stability/orders") -> None:
    session.page.goto(f"{harness.url}/#/{entity}/{tab}")
    expect(session.page.locator(f"[data-test=panel-{tab}]")).to_be_visible()
    if tab == "series" and entity == "stability/orders":
        session.page.locator("[data-test=filter-metric]").select_option("psi")
        session.page.wait_for_function(
            f"echarts.getInstanceByDom(document.querySelector('{CHART}')).getOption().yAxis[0].name === 'Psi'"
        )


def _option(session: Session, selector: str = CHART) -> dict[str, Any]:
    session.page.wait_for_selector(f"{selector} canvas")
    return session.page.evaluate(OPTION, selector)


def _series_named(option: dict[str, Any], name: str) -> dict[str, Any]:
    return next(s for s in option["series"] if s["name"] == name)


def _inside(session: Session, selector: str, finder: str) -> dict[str, float]:
    """The pixel inside the chart of a drawn item: ``finder`` is JavaScript from the instance to ``[x, y]``."""
    x, y = session.page.evaluate(
        f"(sel) => {{ const c = echarts.getInstanceByDom(document.querySelector(sel)); return ({finder})(c); }}",
        selector,
    )
    return {"x": x, "y": y}


def test_the_series_chart_draws_axes_limits_band_and_a_red_point(session: Session, harness: Harness) -> None:
    _open(session, harness)
    option = _option(session)
    assert option["xAxis"][0]["name"] == "Period" and option["yAxis"][0]["name"] == "Psi"
    assert len(option["xAxis"][0]["data"]) == 12
    names = {s["name"] for s in option["series"]}
    assert {"Psi", "Green limit", "Red limit", "Trend band"} <= names
    assert _series_named(option, "Green limit")["lineStyle"]["type"] == "dashed"
    assert _series_named(option, "Trend band")["areaStyle"]
    value = _series_named(option, "Psi")
    colours = [d["itemStyle"]["color"] for d in value["data"]]
    red = session.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--red').trim()")
    assert colours[-1] == red and colours.count(red) == 1  # the one red point is red
    assert value["markPoint"]["data"][0]["name"] == "accepted"  # the mark is a labelled pin
    assert len(option["dataZoom"]) == 2  # inside and slider
    assert option["legend"][0]["data"][0] == "Psi"
    label = session.page.locator(CHART).get_attribute("aria-label") or ""
    assert "amount psi" in label
    session.shot("series-light")
    assert session.console == []


def test_hovering_a_point_shows_its_period_value_limits_light_and_mark(session: Session, harness: Harness) -> None:
    _open(session, harness)
    where = _inside(session, CHART, "(c) => c.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, ['2026-01', 0.31])")
    session.page.locator(CHART).scroll_into_view_if_needed()
    box = session.page.locator(CHART).bounding_box()
    assert box is not None
    session.page.mouse.move(box["x"] + where["x"] - 20, box["y"] + where["y"])
    session.page.mouse.move(box["x"] + where["x"], box["y"] + where["y"], steps=4)
    tip = session.page.locator(f"{CHART} div").filter(has_text="Red limit").last
    expect(tip).to_contain_text("2026-01")
    expect(tip).to_contain_text("0.31")
    expect(tip).to_contain_text("Red limit: 0.25")
    expect(tip).to_contain_text("Light: red")


def test_zoom_changes_the_visible_range(session: Session, harness: Harness) -> None:
    _open(session, harness)
    before = _option(session)["dataZoom"][0]
    assert before["start"] == 0 and before["end"] == 100
    _run(session, "c.dispatchAction({ type: 'dataZoom', start: 50, end: 100 });")
    after = _option(session)["dataZoom"][0]
    assert after["start"] == 50 and after["end"] == 100
    session.shot("series-zoomed")


def test_the_legend_toggles_the_limits(session: Session, harness: Harness) -> None:
    _open(session, harness)
    _run(session, "c.dispatchAction({ type: 'legendToggleSelect', name: 'Red limit' });")
    shown = _run(session, "return c.getModel().getComponent('legend').isSelected('Red limit');")
    assert shown is False
