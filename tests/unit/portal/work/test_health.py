"""The verdict on an epic over a real store branch, without the launcher: what is blocked shows, dates are not read."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.work.gitstore import DEFINITION_SECTIONS, GitStoreSource

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def _over(store: GitStoreSource) -> Portfolio:
    return Portfolio(store, today=lambda: date(2026, 1, 15))


TASKS = "## Tasks\n\n### 1. Beds\n- [x] S1 Sow — spec: #2\n- [ ] S2 Water — spec: #3\n- [ ] S3 Prune — spec: #4\n"
FILLED = "\n".join(f"## {h}\n\ntext\n" for h in DEFINITION_SECTIONS if h != "Tasks")


def _doc(title: str, body: str = "## Problem\n\nx\n", extra: str = "") -> str:
    return f"---\ntitle: {title}\ndate: 2026-01-01\n{extra}---\n\n# {title}\n\n{body}"


GARDEN = {
    "specs/1.md": _doc("Kitchen garden", f"## Problem\n\nx\n\n{TASKS}", "workItemType: epic\n"),
    "specs/3.md": _doc("Water", f"{FILLED}\n## Tasks\n\n- [x] 1.1 Dig\n- [!] 1.2 Lay the hose\n",
                       "approved: {date: 2026-01-02, by: human}\n"),
    "specs/4.md": _doc("Prune"),
    "specs/archive/2.md": _doc("Sow", extra="outcome: done\n"),
}  # fmt: skip


def test_without_the_launcher_blocked_specs_show_and_the_dates_are_said_unread(
    make_store: Callable[[dict[str, str]], Path], tmp_path: Path
) -> None:
    ctx = PortalContext(tmp_path, None)  # type: ignore[arg-type]
    unread = "dates are not read without the launcher"
    panel = _over(GitStoreSource(make_store(GARDEN)))
    data = panel.portfolio(ctx, {})
    assert (data["figures"]["blocked"], data["dates_unread"]) == (1, unread)
    assert data["rows"][0]["health"]["reason"] == "1 of 3 specs blocked"
    gantt = panel.gantt(ctx, {})
    assert (gantt["bars"], gantt["reason"], gantt["dates_unread"]) == ([], unread, unread)
    summary = panel.summary(ctx)
    assert (summary.state, summary.text) == ("attention", f"1 epics · at least 1 spec at risk · {unread}")


def test_without_the_launcher_an_epic_with_nothing_blocked_is_neither_on_track_nor_undated(
    make_store: Callable[[dict[str, str]], Path], tmp_path: Path
) -> None:
    ctx = PortalContext(tmp_path, None)  # type: ignore[arg-type]
    calm = {**GARDEN, "specs/3.md": _doc("Water")}
    panel = _over(GitStoreSource(make_store(calm)))
    verdict = panel.portfolio(ctx, {})["rows"][0]["health"]
    assert (verdict["key"], verdict["reason"]) == ("unread", "dates are not read without the launcher")
    summary = panel.summary(ctx)
    assert (summary.state, summary.text) == ("unknown", "1 epics · dates are not read without the launcher")
