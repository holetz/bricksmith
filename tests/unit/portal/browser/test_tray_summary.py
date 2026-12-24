"""The desktop app's compact summary window: what it says for each state the tray can be in.

The page is local to the app and talks to the Rust shell through ``invoke``; here a stub answers that call.
"""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures.portal_browser import new_context

if TYPE_CHECKING:
    from collections.abc import Iterator

DESKTOP = Path(__file__).resolve().parents[4] / "desktop"
PAGE = DESKTOP / "ui" / "summary.html"
ICONS = DESKTOP / "src-tauri" / "icons"

# the source distribution leaves the desktop shell out
pytestmark = pytest.mark.skipif(not PAGE.is_file(), reason="the desktop shell is not in this tree")


def _row(panel: str, state: str, waiting: int = 0, **more: object) -> dict[str, object]:
    return {"id": panel, "title": panel.title(), "state": state, "waiting": waiting, "text": "", "reason": "", **more}


def _snapshot(tray: dict[str, object], label: str, title: str | None, *panels: dict[str, object]) -> dict[str, object]:
    return {
        "state": tray, "label": label, "title": title, "summary": {"panels": panels}, "error": None, "at": 1,
        "muted": False, "project": "orchard", "version": "0",
    }  # fmt: skip


@pytest.fixture
def window(browser: Any) -> Iterator[Any]:  # noqa: ANN401 - a function that opens the page on a snapshot
    """Open the page on one snapshot of the tray."""
    context = new_context(browser, viewport={"width": 380, "height": 520})

    def show(snapshot: dict[str, object]) -> Any:  # noqa: ANN401 - Playwright's page
        page = context.new_page()
        page.add_init_script(f"window.__TAURI__ = {{core: {{invoke: async () => ({json.dumps(snapshot)})}}}};")
        page.goto(PAGE.as_uri())
        page.wait_for_function("document.getElementById('state-label').textContent !== ''")
        return page

    yield show
    context.close()


def _color(page: Any, selector: str) -> str:  # noqa: ANN401 - Playwright's page
    return page.locator(selector).first.evaluate("(e) => getComputedStyle(e).backgroundColor")


def test_a_state_that_is_not_known_never_looks_like_all_clear(window: Any) -> None:  # noqa: ANN401
    row = _row("orders", "unknown", unread=True, reason="timed out")
    page = window(
        _snapshot({"tray": "unknown"}, "not known: 1 panel could not be read", None, _row("stock", "ok"), row)
    )
    assert page.locator("#state-label").inner_text() == "not known: 1 panel could not be read"
    assert page.locator("#state-badge").inner_text() == "?"
    known, unknown = page.locator("#panels li").all()
    assert unknown.locator(".badge").inner_text() == "?"
    assert "Orders — not known" in unknown.inner_text()
    assert "timed out" in unknown.inner_text()
    assert known.locator(".badge").inner_text() != "?"
    assert _color(page, "#state-badge") != _color(page, "#panels .s-ok")
    assert _color(page, "#panels .s-unknown") != _color(page, "#panels .s-ok")


def test_a_count_read_in_part_is_a_floor_in_the_window(window: Any) -> None:  # noqa: ANN401
    rows = (_row("orders", "critical", 3, partial=True), _row("stock", "attention", 2))
    label = "critical: at least 5 items waiting; 1 panel read in part"
    page = window(_snapshot({"tray": "critical", "count": 5}, label, "5+", *rows))
    assert page.locator("#state-badge").inner_text() == "5+"
    assert page.locator("#panels .badge").all_inner_texts() == ["3+", "2"]


DASH = "\u2013"
UNSET = _row("costs", "unknown", unset=True, reason="no SQL warehouse: set [portal] warehouse")
THREE_CASES = [
    ({"tray": "clear"}, "all clear", (_row("stock", "ok"), UNSET), ["ok", "not set up"]),
    (
        {"tray": "unknown"},
        "not known: 1 panel could not be read",
        (_row("orders", "unknown", unread=True, reason="timed out"), UNSET),
        ["not known", "not set up"],
    ),
    ({"tray": "unset"}, "nothing is set up", (UNSET,), ["not set up"]),
]


@pytest.mark.parametrize(("tray", "label", "rows", "words"), THREE_CASES)
def test_a_panel_that_is_not_set_up_is_listed_as_such_in_neutral(
    window: Any,  # noqa: ANN401
    tray: dict[str, object],
    label: str,
    rows: tuple[dict[str, object], ...],
    words: list[str],
) -> None:
    page = window(_snapshot(tray, label, None, *rows))
    assert page.locator("#state-label").inner_text() == label
    titles = page.locator("#panels li button > span:nth-child(2)").all_inner_texts()
    assert [title.split(" — ")[1] for title in titles] == words
    last = page.locator("#panels li").last
    assert "set [portal] warehouse" in last.inner_text()
    assert last.locator(".badge").inner_text() == DASH
    neutral = _color(page, "#panels li:last-child .badge")
    looks = page.evaluate("""() => ['ok', 'unknown', 'attention', 'critical', 'running'].map((state) => {
        const badge = document.body.appendChild(document.createElement('span'));
        badge.className = 'badge s-' + state;
        const color = getComputedStyle(badge).backgroundColor;
        badge.remove();
        return color;
    })""")
    assert neutral not in looks
    if tray == {"tray": "unset"}:
        assert page.locator("#state-badge").inner_text() == DASH
        assert _color(page, "#state-badge") == neutral


def test_the_committed_icons_are_what_the_script_draws() -> None:
    drawn = runpy.run_path(str(ICONS / "make_icons.py"))
    shapes = drawn["TRAY"]
    images = {name: drawn["png"](64, shape) for name, shape in shapes.items()}
    assert {"unknown", "unset"} <= set(images)
    assert len(set(images.values())) == len(images)
    for name, image in images.items():
        assert (ICONS / f"tray-{name}.png").read_bytes() == image, name
