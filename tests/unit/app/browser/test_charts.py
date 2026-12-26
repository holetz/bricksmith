"""The rich charts of the Series tab in a real browser, offline: what each draws and how an interaction acts."""
# ruff: noqa: PT018 - dense assertions over a chart's drawn state

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

if TYPE_CHECKING:
    from collections.abc import Callable

    from tests.fixtures.app_browser import Session
    from tests.unit.app.browser.harness import Harness

CHART = "[data-test=chart]"
OPTION = "(sel) => echarts.getInstanceByDom(document.querySelector(sel)).getOption()"
INSTANCE_OF = "echarts.getInstanceByDom(document.querySelector(sel))"
INSTANCE = "const c = echarts.getInstanceByDom(document.querySelector(sel));"


def _run(session: Session, body: str, selector: str = CHART) -> Any:  # noqa: ANN401 - whatever the script returns
    """Run ``body`` in the page with ``c`` the ECharts instance of ``selector``."""
    return session.page.evaluate(f"(sel) => {{ {INSTANCE} {body} }}", selector)


def _wait(session: Session, condition: str, selector: str = CHART) -> None:
    """Wait until ``condition`` holds over the chart's option (``series``, ``yAxis``...)."""
    session.page.wait_for_function(
        # a view just switched to has its element before its chart, and a chart its option later: keep waiting for both
        f"(sel) => {{ const c = document.querySelector(sel) && {INSTANCE_OF}, option = c && c.getOption();"
        f" return !!option && option.{condition}; }}",
        arg=selector,
    )


def _unfold(session: Session, name: str) -> Any:  # noqa: ANN401 - a locator
    """Open the list of a multi-select filter and return the filter."""
    box = session.page.locator(f"[data-test=filter-{name}]")
    box.locator("summary").click()
    return box


def _pick(session: Session, name: str, value: str, off: str = "") -> None:
    """Tick ``value`` in a multi-select filter, then untick ``off``."""
    box = _unfold(session, name)
    box.get_by_label(value, exact=True).check()
    if off:
        box.get_by_label(off, exact=True).uncheck()
    session.page.keyboard.press("Escape")


def _open(session: Session, harness: Harness, tab: str = "series", entity: str = "stability/orders") -> None:
    session.open(f"{harness.url}/#/{entity}/{tab}")
    expect(session.page.locator(f"[data-test=panel-{tab}]")).to_be_visible()
    if tab == "series" and entity == "stability/orders":
        _pick(session, "metric", "psi", off="median")
        _wait(session, "yAxis[0].name === 'Psi'")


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
    band = session.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--band').trim()")
    assert _series_named(option, "Trend band")["itemStyle"]["color"] == band  # the legend swatch matches the band
    assert value["markPoint"]["data"][0]["symbolSize"][0] >= 7 * len("accepted")  # the pin fits its label
    assert option["dataZoom"][1]["showDataShadow"]  # the range slider previews the series
    assert option["legend"][0]["data"][0] == "Psi"
    label = session.page.locator(CHART).get_attribute("aria-label") or ""
    assert "amount Psi" in label
    session.shot("series-light")
    assert session.console == []


def test_hovering_a_point_shows_its_period_value_limits_light_and_mark(session: Session, harness: Harness) -> None:
    _open(session, harness)
    where = _inside(session, CHART, "(c) => c.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, ['2026-01', 0.31])")
    session.page.locator(CHART).evaluate("(e) => e.scrollIntoView({ block: 'center' })")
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


def test_several_segments_draw_one_line_each(session: Session, harness: Harness) -> None:
    _open(session, harness)
    _pick(session, "segment", "web", off="(overall)")
    _pick(session, "segment", "store")
    _wait(session, "series.map((s) => s.name).sort().join() === 'store,web'")  # the picks before drew two lines too
    option = _option(session)
    assert sorted(s["name"] for s in option["series"]) == ["store", "web"]  # no band and no limits for a comparison
    assert sorted(option["legend"][0]["data"]) == ["store", "web"]
    assert all(len(s["data"]) == 12 for s in option["series"])
    session.shot("series-segments")


def test_several_metrics_of_one_column_are_compared_with_a_search_to_narrow_the_options(
    session: Session, harness: Harness
) -> None:
    _open(session, harness)
    _pick(session, "metric", "median")
    _wait(session, "series.length === 2")
    assert sorted(s["name"] for s in _option(session)["series"]) == ["Median", "Psi"]
    box = _unfold(session, "segment")
    box.get_by_role("searchbox").fill("we")
    expect(box.get_by_label("web", exact=True)).to_be_visible()
    expect(box.get_by_label("store", exact=True)).to_have_count(0)
    box.get_by_role("searchbox").fill("zzz")
    expect(box).to_contain_text("No match.")


def test_a_model_draws_one_line_per_version(session: Session, harness: Harness) -> None:
    _open(session, harness, entity="model/churn")
    box = _unfold(session, "version")
    expect(box.get_by_label("v3", exact=True)).to_be_checked()  # the latest version is the default
    assert _option(session)["yAxis"][0]["name"] == "Auc"
    box.get_by_label("v2", exact=True).check()
    _wait(session, "series.length === 2")
    assert sorted(s["name"] for s in _option(session)["series"]) == ["v2", "v3"]
    assert session.console == []


@pytest.mark.parametrize(
    ("entity", "missing", "axis", "ticked"),
    [
        # median sorts first but has no point for amount; psi has none for the overall segment either
        (
            "stability/orders",
            lambda r: r["column"] == "amount" and (r["metric"] == "median" or r["segment"] == ""),
            "Psi",
            {"metric": "psi", "segment": "store"},
        ),
        # the latest version has no point of the first metric
        (
            "model/churn",
            lambda r: r["metric"] == "auc" and r["model_version"] == "3",
            "Auc",
            {"metric": "auc", "version": "v2"},
        ),
    ],
)
def test_the_series_tab_opens_on_a_series_that_has_points(  # noqa: PLR0913, PLR0917 - two fixtures and the case
    session: Session,
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    entity: str,
    missing: Callable[[dict[str, Any]], bool],
    axis: str,
    ticked: dict[str, str],
) -> None:
    ops = harness.stability if entity.startswith("stability") else harness.model
    served = ops.series
    monkeypatch.setattr(ops, "series", lambda name, **f: [r for r in served(name, **f) if not missing(r)])
    session.open(f"{harness.url}/#/{entity}/series")
    expect(session.page.locator("[data-test=panel-series]")).to_be_visible()
    assert _option(session)["yAxis"][0]["name"] == axis
    for name, value in ticked.items():
        expect(session.page.locator(f"[data-test=filter-{name}]").get_by_label(value, exact=True)).to_be_checked()
    assert session.console == []


HEAT = "[data-test=heatmap]"


def _click_chart(session: Session, selector: str, finder: str) -> None:
    """Click a drawn item of the chart at ``selector`` (``finder`` gives its pixel inside the chart)."""
    where = _inside(session, selector, finder)
    session.page.locator(selector).evaluate("(e) => e.scrollIntoView({ block: 'center' })")
    box = session.page.locator(selector).bounding_box()
    assert box is not None
    session.page.mouse.move(box["x"] + where["x"] - 15, box["y"] + where["y"])
    session.page.mouse.click(box["x"] + where["x"], box["y"] + where["y"])


def test_the_heatmap_has_one_cell_per_column_and_period_and_a_click_opens_that_series(
    session: Session, harness: Harness
) -> None:
    _open(session, harness)
    session.page.locator("[data-test=view-heatmap]").click()
    option = _option(session, HEAT)
    cells = option["series"][0]["data"]
    assert len(cells) == 2 * 12 and option["yAxis"][0]["data"] == ["amount", "country"]
    assert sorted({c["value"][2] for c in cells}) == [1, 2, 3]  # green, yellow and red cells
    assert [c["value"] for c in cells if c["value"][2] == 3] == [[11, 0, 3]]  # the one red cell: amount, 2026-01
    session.shot("heatmap-light")
    _click_chart(session, HEAT, "(c) => c.convertToPixel({ seriesIndex: 0 }, ['2026-01', 'amount'])")
    expect(session.page.locator("[data-test=view-series]")).to_have_attribute("aria-pressed", "true")
    expect(session.page.locator("[data-test=filter-metric]").get_by_label("psi", exact=True)).to_be_checked()
    _wait(session, "yAxis[0].name === 'Psi'")
    assert _option(session)["series"][-1]["data"][-1]["value"] == 0.31  # the series of the clicked cell
    assert session.console == []


def test_the_heatmap_rows_can_be_the_segments_of_one_column(session: Session, harness: Harness) -> None:
    _open(session, harness)
    session.page.locator("[data-test=view-heatmap]").click()
    session.page.locator("[data-test=heatmap-rows]").select_option("segment")
    _wait(session, "yAxis[0].data.length === 3", HEAT)
    assert _option(session, HEAT)["yAxis"][0]["data"] == ["(overall)", "store", "web"]


def test_the_latest_period_is_summed_up_beside_the_chart_and_column_by_column_below(
    session: Session, harness: Harness
) -> None:
    page = session.page
    _open(session, harness)
    incident = page.locator("[data-test=incident]")
    expect(incident).to_contain_text("Period 2026-01")
    expect(incident).to_contain_text("1 alert")
    expect(incident).to_contain_text("Psi by segment")
    rows = page.locator("[data-test=columns-table] tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("amount")  # the worst column first
    expect(rows.first.locator(".value.red")).to_have_text("0.31")
    expect(rows.first).to_contain_text("open · critical")
    rows.filter(has_text="country").get_by_role("button").click()
    expect(page.locator("[data-test=filter-column]")).to_have_value("country")
    incident.get_by_role("button", name="Triage the period").click()
    expect(page.locator("[data-test=alerts-table] tbody tr")).to_have_count(1)


PERIODS = "[data-test=periods]"


def test_the_period_comparison_shows_two_periods_across_segments_with_the_difference(
    session: Session, harness: Harness
) -> None:
    _open(session, harness)
    session.page.locator("[data-test=view-periods]").click()
    option = _option(session, PERIODS)
    assert option["xAxis"][0]["data"] == ["(overall)", "store", "web"]
    assert [s["name"] for s in option["series"]] == ["2025-12", "2026-01"]  # the last two periods by default
    assert option["series"][1]["data"][0]["value"] == 0.31 and option["series"][0]["data"][0]["value"] == 0.1
    session.page.locator("[data-test=periods-first]").select_option("2025-05")
    _wait(session, "series[0].name === '2025-05'", PERIODS)
    session.shot("periods-light")
    where = _inside(session, PERIODS, "(c) => c.convertToPixel({ seriesIndex: 1 }, ['(overall)', 0.31])")
    session.page.locator(PERIODS).evaluate("(e) => e.scrollIntoView({ block: 'center' })")
    box = session.page.locator(PERIODS).bounding_box()
    assert box is not None
    session.page.mouse.move(box["x"] + where["x"] - 10, box["y"] + where["y"] + 40)
    session.page.mouse.move(box["x"] + where["x"], box["y"] + where["y"] + 40, steps=4)
    expect(session.page.locator(f"{PERIODS} div").filter(has_text="Difference").last).to_contain_text("Difference: +")
    assert session.console == []


def test_a_click_on_a_red_point_opens_the_alerts_of_that_series_and_period(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    _click_chart(session, CHART, "(c) => c.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, ['2026-01', 0.31])")
    expect(page.locator("[data-test=panel-alerts]")).to_be_visible()
    assert page.url.endswith("#/stability/orders/alerts")
    expect(page.locator("[data-test=alerts-scope]")).to_contain_text("amount · psi · 2026-01")
    rows = page.locator("[data-test=alerts-table] tbody tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_have_attribute("data-id", "orders|amount|psi|2026-01")
    page.get_by_role("button", name="Show all alerts").click()
    expect(rows).to_have_count(2)
    session.shot("alerts-after-click")


def test_a_point_without_an_alert_shows_an_empty_queue_for_its_period(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    _click_chart(session, CHART, "(c) => c.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, ['2025-07', 0.08])")
    expect(page.locator("[data-test=alerts-scope]")).to_contain_text("2025-07")
    expect(page.locator("[data-test=alerts-table]")).to_have_text("No open alert.")


def test_every_chart_exports_a_png_and_a_csv_of_its_data(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    with page.expect_download() as png:
        page.locator("[data-test=export-png]").click()
    assert png.value.suggested_filename == "series.png"
    with open(png.value.path(), "rb") as file:  # noqa: PTH123
        assert file.read(8) == b"\x89PNG\r\n\x1a\n"
    with page.expect_download() as csv:
        page.locator("[data-test=export-csv]").click()
    assert csv.value.suggested_filename == "series.csv"
    with open(csv.value.path(), encoding="utf-8") as file:  # noqa: PTH123
        lines = file.read().splitlines()
    assert lines[0].startswith("Series,Time period,Column,Metric,Segment,Value,Green limit,Red limit")
    assert len(lines) == 13 and lines[-1].startswith("Psi,2026-01,amount,psi,,0.31,0.1,0.25")
    page.locator("[data-test=view-heatmap]").click()
    with page.expect_download() as heat:
        page.locator("[data-test=export-csv]").click()
    assert heat.value.suggested_filename == "heatmap.csv"
    assert session.console == []


def test_each_chart_can_be_viewed_as_a_table_with_the_same_data(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    page.locator("[data-test=chart-table-toggle]").click()
    table = page.locator("[data-test=chart-table]")
    expect(table.locator("tbody tr")).to_have_count(12)
    expect(page.locator(CHART)).to_be_hidden()
    expect(table.locator("tbody tr").last).to_contain_text("0.31")
    page.locator("[data-test=chart-table-toggle]").click()
    expect(page.locator(f"{CHART} canvas")).to_be_visible()
    page.locator("[data-test=view-periods]").click()
    page.locator("[data-test=chart-table-toggle]").click()
    expect(page.locator("[data-test=chart-table] tbody tr")).to_have_count(3)
    assert session.console == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_every_chart_renders_in_both_themes_with_its_tokens_and_no_console_error(
    session: Session, harness: Harness, theme: str
) -> None:
    page = session.page
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    _open(session, harness)
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    token = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--red').trim()")
    colours = [d["itemStyle"]["color"] for d in _series_named(_option(session), "Psi")["data"]]
    assert token in colours  # the red point takes the theme's own red
    session.shot(f"series-{theme}")
    for view, selector in (("heatmap", HEAT), ("periods", PERIODS)):
        page.locator(f"[data-test=view-{view}]").click()
        _option(session, selector)
        session.shot(f"{view}-{theme}")
    page.locator("[data-test=chart-table-toggle]").click()
    session.shot(f"table-{theme}")
    page.get_by_role("tab", name="Alerts").click()
    session.shot(f"alerts-{theme}")
    assert session.console == []


def test_the_chart_redraws_when_the_theme_is_toggled(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    before = _series_named(_option(session), "Psi")["lineStyle"]["color"]
    page.locator("[data-test=theme]").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    _wait(session, f"series.find((s) => s.name === 'Psi').lineStyle.color !== '{before}'")


def test_a_click_on_a_comparison_bar_opens_the_series_of_that_segment(session: Session, harness: Harness) -> None:
    _open(session, harness)
    session.page.locator("[data-test=view-periods]").click()
    _option(session, PERIODS)
    _click_chart(
        session,
        PERIODS,
        "(c) => { const [x, y] = c.convertToPixel({ seriesIndex: 1 }, ['store', 0.05]); return [x + 12, y]; }",
    )
    expect(session.page.locator("[data-test=view-series]")).to_have_attribute("aria-pressed", "true")
    expect(session.page.locator("[data-test=filter-segment]").get_by_label("store", exact=True)).to_be_checked()
    assert session.console == []
