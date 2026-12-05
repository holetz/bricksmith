"""The tasks screens in Chromium, offline over a fake work source: board, rank, capture, spec, epic, decide."""

from __future__ import annotations

import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_tasks import FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.unit.portal.browser.conftest import Page


class Point:
    name = "tasks"

    def __init__(self, panel: Tasks) -> None:
        self.panel = panel

    def load(self) -> Tasks:
        return self.panel


class TasksHarness(Harness):
    """The portal with only the tasks panel, over an in-memory work source."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        self.work = FakeWork()
        project = root / "demo-project"
        project.mkdir()
        registry = Registry.load(builtins=(), plugins=[Point(Tasks(self.work))])  # type: ignore[arg-type]
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            registry, project=project, config=PortalConfig(refresh_seconds=600), allowed_hosts=hosts,
            session=self.session, read_only=read_only,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


@pytest.fixture
def portal(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[TasksHarness]:
    """The tasks portal; ``@pytest.mark.parametrize("portal", [True], indirect=True)`` makes it read-only."""
    started = TasksHarness(tmp_path, read_only=getattr(request, "param", False)).start()
    yield started  # type: ignore[misc]
    started.stop()


def _work(page: Page) -> FakeWork:
    portal: Any = page.portal
    return portal.work


def _cards(page: Page, stage: str) -> list[str]:
    column = page.page.locator(f"[data-test=column][data-stage={stage}]")
    return [c.get_attribute("data-id") or "" for c in column.locator("[data-test=card]").all()]


def test_the_board_shows_stage_columns_cards_markers_and_its_command(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card]")
    stages = [c.get_attribute("data-stage") for c in page.page.locator("[data-test=column]").all()]
    assert stages == ["captured", "ready", "approved", "executing", "blocked", "reviewing"]
    assert _cards(page, "ready") == ["12", "13"]
    card = page.page.locator("[data-test=card][data-id='11']")
    assert "high" in card.inner_text()
    assert "@ana" in card.inner_text()
    assert card.locator("[data-test=claimed]").inner_text() == "◆ claimed by host-a"
    blocked = page.page.locator("[data-test=card][data-id='14'] [data-test=blocked]")
    assert blocked.inner_text() == "■ blocked"
    assert page.page.locator("[data-test=view-cli]").inner_text() == "cq specs rank --json"
    assert page.page.locator("[data-test=source]").inner_text() == "quenching spec store"
    page.shot("tasks-board")
    assert page.console == []


def test_the_board_filters_by_epic_tag_and_text(page: Page) -> None:
    page.sign_in("#/tasks/board")
    page.page.wait_for_selector("[data-test=card]")
    page.page.select_option("[data-test=filter-epic]", "10")
    page.page.wait_for_selector("[data-test=shown]:has-text('3 of 6')")
    assert "on S1" in page.page.locator("[data-test=card][data-id='13'] [data-test=blocked]").inner_text()
    page.page.select_option("[data-test=filter-epic]", "")
    page.page.wait_for_selector("[data-test=shown]:has-text('6 of 6')")
    page.page.select_option("[data-test=filter-tag]", "ui")
    page.page.wait_for_selector("[data-test=shown]:has-text('1 of 6')")
    page.page.select_option("[data-test=filter-tag]", "")
    page.page.wait_for_selector("[data-test=shown]:has-text('6 of 6')")
    page.page.fill("[data-test=filter-text]", "view")
    page.page.press("[data-test=filter-text]", "Enter")
    page.page.wait_for_selector("[data-test=shown]:has-text('2 of 6')")
    assert _cards(page, "ready") == ["12", "13"]
    assert page.console == []


def test_a_drag_asks_then_changes_rank_only(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card][data-id='13']")
    page.page.drag_and_drop("[data-test=card][data-id='13']", "[data-test=card][data-id='12']")
    dialog = page.page.wait_for_selector("[data-test=confirm]")
    assert "Move #13 before #12" in dialog.inner_text()
    assert "rank only" in dialog.inner_text()
    page.page.click("[data-test=confirm-yes]")
    page.page.wait_for_selector("[data-test=notice]:has-text('#13 moved before #12')")
    page.page.wait_for_function("document.querySelector('[data-stage=ready] [data-test=card]').dataset.id === '13'")
    assert _cards(page, "ready") == ["13", "12"]
    assert _work(page).calls == [("rank", ("13", "12", None))]
    assert page.console == []


def test_a_keyboard_move_on_a_stale_board_shows_the_conflict_and_reloads(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card][data-id='12']")
    work = _work(page)
    work.rank("13", before="12")  # another agent moved the board after it was loaded
    work.calls.clear()
    page.page.click("[data-test=card][data-id='12'] [data-test=move-down]")
    page.page.wait_for_selector("[data-test=confirm]")
    page.page.click("[data-test=confirm-yes]")
    conflict = page.page.wait_for_selector("[data-test=conflict]")
    assert "board changed since you loaded it" in conflict.inner_text()
    page.page.wait_for_function("document.querySelector('[data-stage=ready] [data-test=card]').dataset.id === '13'")
    assert work.calls == []
    page.page.click("[data-test=card][data-id='13'] [data-test=move-down]")
    page.page.click("[data-test=confirm-no]")
    assert page.page.locator("[data-test=confirm]").count() == 0
    assert work.calls == []
    assert [m for m in page.console if "409" not in m] == []


def test_the_capture_dialog_writes_a_new_spec(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.click("[data-test=capture-open]")
    page.page.fill("[data-test=capture-title]", "Show costs per job")
    page.page.fill("[data-test=capture-problem]", "Nobody sees what a job costs.")
    page.page.click("[data-test=capture-save]")
    page.page.wait_for_selector("[data-test=notice]:has-text('Created #17')")
    page.page.wait_for_selector("[data-test=card][data-id='17']")
    assert _work(page).calls == [("capture", ("Show costs per job", "Nobody sees what a job costs."))]
    assert page.console == []


def test_the_spec_view_renders_safe_markdown_tasks_discoveries_links_and_actions(page: Page) -> None:
    page.sign_in("#/tasks/spec%3A12")
    page.page.wait_for_selector("[data-test=spec-title]")
    assert page.page.locator("[data-test=spec-title]").inner_text() == "#12 Spec view"
    problem = page.page.locator("[data-heading=Problem] [data-test=markdown]")
    assert problem.locator("strong").inner_text() == "board"
    assert problem.locator("li").all_inner_texts() == ["first point", "second point"]
    assert "<script>window.__owned = 1</script>" in problem.inner_text()
    assert problem.locator("script, img").count() == 0
    assert page.page.evaluate("window.__owned") is None
    design = page.page.locator("[data-heading=Design]")
    assert design.locator("a").evaluate_all("els => els.map(e => e.getAttribute('href'))") == [
        "https://example.invalid/guide",
        "#shape",
        "docs/a.md",
    ]
    assert "[bad](javascript:alert(1))" in design.inner_text()
    assert "[back](" in design.inner_text()
    assert "[ctl](" in design.inner_text()
    assert "[slash](" in design.inner_text()
    assert page.page.locator("[data-heading=Risks]").inner_text().endswith("Not written yet.")
    assert page.page.locator("[data-test=tasks-list] h3").inner_text() == "Tasks (1/2)"
    assert page.page.locator("[data-test=discoveries] li").all_inner_texts() == ["found a flaky read"]
    assert page.page.locator("[data-test=decisions] li").all_inner_texts() == [
        "keep rank-only drags — the epic says so"
    ]
    assert page.page.locator("[data-test=branch]").inner_text() == "plan/12-x"
    assert page.page.locator("[data-test=pr-link]").get_attribute("href") == "https://example.invalid/pull/7"
    assert page.page.locator("[data-test=view-cli]").inner_text() == "cq specs show 12 --json"
    page.shot("tasks-spec")
    page.page.click("[data-test=approve]")
    page.page.click("[data-test=confirm-yes]")
    page.page.wait_for_selector("[data-test=notice]:has-text('#12 approved')")
    page.page.fill("[data-test=note-text]", "Checked with the team.")
    page.page.click("[data-test=note-save]")
    page.page.wait_for_selector("[data-test=notice]:has-text('Note added to #12')")
    assert _work(page).calls == [("approve", "12"), ("note", ("12", "Checked with the team."))]
    assert page.console == []


def test_the_epic_view_draws_waves_edges_and_labels_the_blocked_member(page: Page) -> None:
    page.sign_in("#/tasks/epics")
    page.page.click("[data-epic='10']")
    page.page.wait_for_selector("[data-test=epic-graph]")
    assert page.page.locator("[data-test=progress]").inner_text().startswith("0/3 done · 1 blocked · 1 ready")
    edges = [e.get_attribute("data-edge") for e in page.page.locator("[data-test=epic-graph] .edge").all()]
    assert edges == ["S1->S3", "S2->S3"]
    assert [t.strip() for t in page.page.locator(".wave-title").all_text_contents()] == ["1. Screens", "2. Polish"]
    blocked = page.page.locator("[data-test=epic-graph] [data-member=S3]")
    assert "blocked" in (blocked.get_attribute("class") or "")
    assert "■ blocked" in (blocked.text_content() or "")
    assert page.page.locator("tr[data-member=S3] [data-test=member-state]").inner_text() == "■ blocked (waits on S1)"
    assert page.page.locator("[data-test=view-cli]").inner_text() == "cq specs status 10 --json"
    page.shot("tasks-epic")
    page.page.click("[data-test=epic-graph] [data-member=S1]")
    page.page.wait_for_selector("[data-test=spec-title]:has-text('#11 Board screen')")
    assert page.console == []


def test_the_decide_view_approves_and_notes(page: Page) -> None:
    page.sign_in("#/tasks/decide")
    page.page.wait_for_selector(".decide-item")
    kinds = [i.get_attribute("data-kind") for i in page.page.locator(".decide-item").all()]
    assert kinds == ["approval", "decision"]
    assert page.page.locator(".decide-item[data-spec='14'] [data-test=decide-approve]").count() == 0
    page.page.click(".decide-item[data-spec='12'] [data-test=decide-approve]")
    page.page.click("[data-test=confirm-yes]")
    page.page.wait_for_selector("[data-test=notice]:has-text('#12 approved')")
    page.page.click(".decide-item[data-spec='14'] [data-test=decide-note]")
    page.page.fill(".decide-item[data-spec='14'] [data-test=note-text]", "Unblock by splitting it.")
    page.page.click(".decide-item[data-spec='14'] [data-test=note-save]")
    page.page.wait_for_selector("[data-test=notice]:has-text('Note added to #14')")
    assert _work(page).calls == [("approve", "12"), ("note", ("14", "Unblock by splitting it."))]
    page.shot("tasks-decide")
    assert page.console == []


@pytest.mark.parametrize("portal", [True], indirect=True)
def test_read_only_hides_every_write_control(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card]")
    assert page.page.locator("[data-test=read-only]").count() == 1
    for control in ("capture-open", "move-up", "move-down"):
        assert page.page.locator(f"[data-test={control}]").count() == 0, control
    assert page.page.locator("[data-test=card][draggable=true]").count() == 0
    page.page.goto(f"{page.portal.url}/#/tasks/spec%3A12")
    page.page.wait_for_selector("[data-test=spec-title]")
    assert page.page.locator("[data-test=approve], [data-test=note-form]").count() == 0
    page.page.goto(f"{page.portal.url}/#/tasks/decide")
    page.page.wait_for_selector(".decide-item")
    assert page.page.locator("[data-test=decide-approve], [data-test=decide-note]").count() == 0
    assert _work(page).calls == []
    assert page.console == []
