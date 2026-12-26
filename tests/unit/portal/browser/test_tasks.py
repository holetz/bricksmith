"""The tasks screens in Chromium, offline over a fake work source: board, rank, capture, spec, epic, decide."""

from __future__ import annotations

import re
import socket
import threading
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work.approval import text_version
from bricksmith.portal.work.models import Epic, EpicMember, Progress, SpecDetail
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_tasks import Dated, FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page


class Changing(Dated):
    """The dated specs, with the sections ``lost`` unread until a test clears them."""

    lost: tuple[str, ...] = ()

    def spec(self, spec_id: str) -> SpecDetail:
        found = super().spec(spec_id)
        bodies = {h: b for h, b in found.bodies.items() if h not in self.lost}
        return replace(found, bodies=bodies, unread=dict.fromkeys(self.lost, "launcher exceeded 30s"))


class Point:
    name = "tasks"

    def __init__(self, panel: Tasks) -> None:
        self.panel = panel

    def load(self) -> Tasks:
        return self.panel


class TasksHarness(Harness):
    """The portal with only the tasks panel, over an in-memory work source."""

    def __init__(self, root: Path, *, read_only: bool = False, work: Changing | None = None) -> None:
        self.work = work or Changing()
        project = root / "demo-project"
        project.mkdir()
        registry = Registry.load(builtins=(), plugins=[Point(Tasks(self.work, today=lambda: date(2025, 3, 3)))])  # type: ignore[arg-type]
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


PORTAL_FIXTURE = "tasks_portal"  # the portal the shared ``page`` fixture signs in to
pytestmark = pytest.mark.usefixtures(PORTAL_FIXTURE)


@pytest.fixture
def tasks_portal(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[TasksHarness]:
    """The tasks portal; ``@pytest.mark.parametrize("portal", [True], indirect=True)`` makes it read-only."""
    started = TasksHarness(tmp_path, read_only=getattr(request, "param", False)).start()
    yield started  # type: ignore[misc]
    started.stop()


def _work(page: Page) -> FakeWork:
    portal: Any = page.portal
    return portal.work


def _cards(page: Page, stage: str) -> list[str]:
    column = page.page.locator(f"[data-test=column][data-stage='{stage}']")
    return [c.get_attribute("data-id") or "" for c in column.locator("[data-test=card]").all()]


def test_the_board_shows_stage_columns_cards_markers_and_its_command(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card]")
    stages = [c.get_attribute("data-stage") for c in page.page.locator("[data-test=column]").all()]
    assert stages == ["captured", "ready", "approved", "executing", "blocked", "reviewing"]
    assert _cards(page, "ready") == ["12", "13"]
    card = page.page.locator("[data-test=card][data-id='11']")
    expect(card).to_contain_text("high", use_inner_text=True)
    expect(card).to_contain_text("Epic · Portal epic", use_inner_text=True)
    expect(card).to_contain_text("ana · host-a", use_inner_text=True)
    expect(card.locator("[data-test=claimed]")).to_have_text("Agent active", use_inner_text=True)
    stuck = page.page.locator("[data-test=card][data-id='14']")
    expect(stuck.locator("[data-test=blocked]")).to_have_text("Blocked", use_inner_text=True)
    waits = page.page.locator("[data-test=card]:has([data-test=waits])")
    assert [c.get_attribute("data-id") for c in waits.all()] == ["12", "14"]
    expect(page.page.locator("[data-test=cli]")).to_have_text("cq specs rank --json", use_inner_text=True)
    expect(page.page.locator("[data-test=source]")).to_have_text("quenching spec store", use_inner_text=True)
    page.shot("tasks-board")
    assert page.console == []


def test_the_board_filters_by_epic_tag_and_text(page: Page) -> None:
    page.sign_in("#/tasks/board")
    page.page.wait_for_selector("[data-test=card]")
    page.page.select_option("[data-test=filter-epic]", "10")
    page.page.wait_for_selector("[data-test=shown]:has-text('3 of 6')")
    expect(page.page.locator("[data-test=card][data-id='13'] [data-test=waiting-on]")).to_have_text(
        "waits on S1", use_inner_text=True
    )
    page.page.select_option("[data-test=filter-epic]", "")
    page.page.wait_for_selector("[data-test=shown]:has-text('6 of 6')")
    page.page.select_option("[data-test=filter-tag]", "ui")
    page.page.wait_for_selector("[data-test=shown]:has-text('1 of 6')")
    page.page.select_option("[data-test=filter-tag]", "")
    page.page.wait_for_selector("[data-test=shown]:has-text('6 of 6')")
    page.page.fill("[data-test=filter-text]", "view")
    page.page.wait_for_selector("[data-test=shown]:has-text('2 of 6')")
    assert _cards(page, "ready") == ["12", "13"]
    page.page.fill("[data-test=filter-text]", "")
    page.page.select_option("[data-test=filter-person]", "ana")
    page.page.wait_for_selector("[data-test=shown]:has-text('1 of 6')")
    assert page.console == []


def test_the_board_groups_the_same_cards_by_another_word(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.click("[data-test=filters] [data-value=complexity]")
    page.page.wait_for_selector("[data-test=column][data-stage=medium]")
    heads = page.page.locator("[data-test=column] h2").all_inner_texts()
    assert heads == ["Medium", "High", "Not set"]
    assert _cards(page, "none") == ["13", "14", "16", "15"]  # rank order, the unranked last
    page.page.click("[data-test=filters] [data-value=epic]")
    page.page.wait_for_selector("[data-test=column][data-stage='10']")
    assert page.page.locator("[data-test=column] h2").all_inner_texts() == ["Portal epic", "No epic"]
    assert _cards(page, "10") == ["11", "12", "13"]
    assert page.console == []


def test_the_bar_at_the_foot_counts_and_filters_the_board(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card]")
    bar = page.page.locator("[data-test=board-foot]")
    assert bar.locator("button").all_inner_texts() == [
        "2 decisions wait for you",
        "1 active agent",
        "1 blocked",
        "1 executing",
    ]
    bar.locator("[data-count=waits]").click()
    expect(page.page.locator("[data-test=filter-note]")).to_contain_text("2 cards", use_inner_text=True)
    assert [c.get_attribute("data-id") for c in page.page.locator("[data-test=card]").all()] == ["12", "14"]
    page.page.click("[data-test=filter-note] button")
    expect(page.page.locator("[data-test=card]")).to_have_count(6)
    bar.locator("a", has_text="Decision queue").click()
    page.page.wait_for_selector(".decide-item")
    assert page.console == []


@pytest.mark.parametrize("width", [700, 980, 1440])
def test_the_bar_at_the_foot_ends_before_the_assistant_button(page: Page, width: int) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=board-foot]")
    page.page.set_viewport_size({"width": width, "height": 860})
    bar = page.page.locator("[data-test=board-foot]").bounding_box()
    button = page.page.locator(".assistant-fab").bounding_box()
    assert bar["y"] < button["y"] + button["height"], "the bar and the button share the foot of the page"
    assert bar["x"] + bar["width"] + 8 <= button["x"]
    assert page.console == []


def test_a_drag_asks_then_changes_rank_only(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card][data-id='13']")
    page.page.drag_and_drop("[data-test=card][data-id='13']", "[data-test=card][data-id='12']")
    dialog = page.page.locator("[data-test=confirm]")
    expect(dialog).to_contain_text("Move #13 before #12", use_inner_text=True)
    expect(dialog).to_contain_text("rank only", use_inner_text=True)
    page.page.click("[data-test=confirm-yes]")
    page.page.wait_for_selector("[data-test=notice]:has-text('#13 moved before #12')")
    expect(page.page.locator("[data-stage=ready] [data-test=card]").first).to_have_attribute("data-id", "13")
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
    conflict = page.page.locator("[data-test=conflict]")
    expect(conflict).to_contain_text("board changed since you loaded it", use_inner_text=True)
    expect(page.page.locator("[data-stage=ready] [data-test=card]").first).to_have_attribute("data-id", "13")
    assert work.calls == []
    page.page.click("[data-test=card][data-id='13'] [data-test=move-down]")
    page.page.click("[data-test=confirm-no]")
    expect(page.page.locator("[data-test=confirm]")).to_have_count(0)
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
    expect(page.page.locator("[data-test=spec-title]")).to_have_text("Spec view", use_inner_text=True)
    problem = page.page.locator("[data-heading=Problem] [data-test=markdown]")
    expect(problem.locator("strong")).to_have_text("board", use_inner_text=True)
    assert problem.locator("li").all_inner_texts() == ["first point", "second point"]
    expect(problem).to_contain_text("<script>window.__owned = 1</script>", use_inner_text=True)
    expect(problem.locator("script, img")).to_have_count(0)
    assert page.page.evaluate("window.__owned") is None
    design = page.page.locator("[data-heading=Design]")
    assert design.locator("a").evaluate_all("els => els.map(e => e.getAttribute('href'))") == [
        "https://example.invalid/guide",
        "#shape",
        "docs/a.md",
    ]
    expect(design).to_contain_text("[bad](javascript:alert(1))", use_inner_text=True)
    expect(design).to_contain_text("[back](", use_inner_text=True)
    expect(design).to_contain_text("[ctl](", use_inner_text=True)
    expect(design).to_contain_text("[slash](", use_inner_text=True)
    assert page.page.locator("[data-heading=Risks]").inner_text().endswith("Not written yet.")
    expect(page.page.locator("[data-test=place]")).to_have_text("Priority 2 of 5", use_inner_text=True)
    expect(page.page.locator("[data-test=stage-track] [aria-current=step]")).to_have_text(re.compile(r"^Ready\s*now$"))
    page.shot("tasks-spec")
    page.page.click("[role=tab][data-view=tasks]")
    expect(page.page.locator("[data-test=tasks-list] h2")).to_have_text("Tasks (1/2)", use_inner_text=True)
    assert page.page.locator("[data-test=tasks-list] li .tag").all_inner_texts() == ["Done", "To do"]
    page.page.click("[role=tab][data-view=records]")
    expect(page.page.locator("[role=tabpanel] table")).to_contain_text("approved", use_inner_text=True)
    expect(page.page.locator("[data-test=records]")).to_contain_text('"by": "human"')
    page.page.click("[role=tab][data-view=decisions]")
    assert page.page.locator("[data-test=discoveries] li").all_inner_texts() == ["found a flaky read"]
    assert page.page.locator("[data-test=decisions] li").all_inner_texts() == [
        "keep rank-only drags — the epic says so"
    ]
    expect(page.page.locator("[data-test=branch]")).to_have_text("plan/12-x", use_inner_text=True)
    expect(page.page.locator("[data-test=pr-link]")).to_have_attribute("href", "https://example.invalid/pull/7")
    expect(page.page.locator("[data-test=view-cli]")).to_have_text("cq specs show 12 --json", use_inner_text=True)
    page.page.click("[data-test=approve]")
    page.page.click("[data-test=confirm-yes]")
    page.page.wait_for_selector("[data-test=notice]:has-text('#12 approved')")
    expect(page.page.locator("[data-test=decision-strip]")).to_have_count(0)  # nothing waits any more
    page.page.fill("[data-test=note-text]", "Checked with the team.")
    page.page.click("[data-test=note-save]")
    page.page.wait_for_selector("[data-test=notice]:has-text('Note added to #12')")
    assert _work(page).calls == [("approve", "12"), ("note", ("12", "Checked with the team."))]
    assert _work(page).approved_text == text_version(_work(page).spec("12"))
    assert page.console == []


def test_the_epic_view_draws_waves_edges_and_labels_the_blocked_member(page: Page) -> None:
    page.sign_in("#/tasks/epics")
    page.page.click("[data-epic='10']")
    page.page.wait_for_selector("[data-test=epic-graph]")
    figures = page.page.locator("[data-test=progress]")
    expect(figures).to_contain_text("0 of 3", use_inner_text=True)
    expect(figures).to_contain_text("1 blocked · 1 ready to start", use_inner_text=True)
    expect(page.page.locator("[data-test=epic-waits]")).to_contain_text("1 decision", use_inner_text=True)
    edges = [e.get_attribute("data-edge") for e in page.page.locator("[data-test=epic-graph] .edge").all()]
    assert edges == ["S1->S3", "S2->S3"]
    assert [t.strip() for t in page.page.locator(".wave-title").all_text_contents()] == ["1. Screens", "2. Polish"]
    blocked = page.page.locator("[data-test=epic-graph] [data-member=S3]")
    assert "blocked" in (blocked.get_attribute("class") or "")
    assert "■ blocked" in (blocked.text_content() or "")
    expect(page.page.locator("tr[data-member=S3] [data-test=member-state]")).to_have_text(
        "Blocked", use_inner_text=True
    )
    expect(page.page.locator("tr[data-member=S3] [data-test=member-waits]")).to_have_text(
        "waits on S1", use_inner_text=True
    )
    expect(page.page.locator("[data-test=view-cli]")).to_have_text("cq specs status 10 --json", use_inner_text=True)
    detail = page.page.locator("[data-test=member-detail]")
    expect(detail).to_contain_text("ready and not approved", use_inner_text=True)  # what waits for a person comes first
    page.shot("tasks-epic")
    page.page.click("tr[data-member=S3] button")
    expect(detail.locator("h2")).to_have_text("Epic view", use_inner_text=True)
    assert detail.locator(".linked li code").all_inner_texts() == ["S1", "S2"]
    page.page.click("[data-wave='2'] .wave button")
    expect(page.page.locator("tr[data-member=S3]")).to_have_count(0)
    page.page.click("[data-test=epic-graph] [data-member=S1]")
    page.page.wait_for_selector("[data-test=spec-title]:has-text('Board screen')")
    assert page.console == []


def _planting_epic(work: FakeWork, waves: tuple[tuple[str, ...], ...], after: dict[str, tuple[str, ...]]) -> None:
    """Make epic 10 one with these member titles per wave and these ``after`` edges (labels S1, S2… by order)."""
    titles = [(group, title) for group, wave in enumerate(waves, 1) for title in wave]
    members = tuple(
        EpicMember(f"S{i}", title, spec=str(20 + i), group=group, status="open", stage="ready",
                   after=after.get(f"S{i}", ()))
        for i, (group, title) in enumerate(titles, 1)
    )  # fmt: skip
    epic = Epic(
        summary=work.rows[0], groups=tuple(f"Season {n}" for n in range(1, len(waves) + 1)), members=members,
        progress=Progress(done=0, total=len(members), blocked=0, ready=len(members)),
    )  # fmt: skip
    work.epic = lambda _spec_id: epic  # type: ignore[method-assign]


THREE_WAVES = (
    ("Order the seed catalogue for the walled garden", "Test the soil of every raised bed", "Mend the cold frames"),
    ("Sow the early brassicas under glass", "Prune the espaliered pear trees along the south wall"),
    ("Plant out the seedlings after the last frost", "Label the rows"),
)
# S1->S2 and S1->S3 stay inside a wave; S2->S6, S3->S7 and S1->S7 skip one.
THREE_AFTER = {
    "S2": ("S1",), "S3": ("S1",), "S4": ("S1",), "S5": ("S3",), "S6": ("S2", "S4"), "S7": ("S3", "S1", "S5"),
}  # fmt: skip

# Every point sampled along an edge is outside the inside of every node; text stays in its node.
GEOMETRY = """() => {
  const svg = document.querySelector('[data-test=epic-graph]');
  const nodes = [...svg.querySelectorAll('.node')].map((g) => ({ label: g.dataset.member, g,
    box: g.querySelector('rect').getBBox() }));
  const hits = [], ends = {}, starts = {}, drawn = [], outside = [];
  const view = svg.viewBox.baseVal;
  for (const path of svg.querySelectorAll('[data-edge]')) {
    const [from, to] = path.dataset.edge.split('->');
    const length = path.getTotalLength();
    const points = [];
    drawn.push({ edge: path.dataset.edge, from, points });
    for (let at = 0; at <= length; at += 1) {
      const p = path.getPointAtLength(at);
      points.push(p);
      if (p.x < 0 || p.y < 0 || p.x > view.width || p.y > view.height) outside.push(path.dataset.edge);
      for (const n of nodes) {
        const b = n.box;
        if (p.x > b.x + 1 && p.x < b.x + b.width - 1 && p.y > b.y + 1 && p.y < b.y + b.height - 1)
          hits.push(`${path.dataset.edge} crosses ${n.label}`);
      }
    }
    const last = path.getPointAtLength(length), first = path.getPointAtLength(0);
    (ends[to] ||= []).push([Math.round(last.x), Math.round(last.y)]);
    (starts[from] ||= []).push([Math.round(first.x), Math.round(first.y)]);
  }
  // A run is shared when edges of two specs stay on one another for more than a crossing would.
  const merged = [];
  const cells = drawn.map((d) => new Set(d.points.map((p) => `${Math.round(p.x)},${Math.round(p.y)}`)));
  const near = (set, p) => [-1, 0, 1].some((i) => [-1, 0, 1].some((j) =>
    set.has(`${Math.round(p.x) + i},${Math.round(p.y) + j}`)));
  drawn.forEach((one, i) => drawn.forEach((other, j) => {
    if (j <= i || one.from === other.from) return;
    let along = 0;
    for (const p of one.points) {
      along = near(cells[j], p) ? along + 1 : 0;
      if (along > 6) { merged.push(`${one.edge} runs on ${other.edge}`); break; }
    }
  }));
  const shared = Object.keys(ends).filter((label) => ends[label].some((e) =>
    (starts[label] || []).some((s) => Math.hypot(s[0] - e[0], s[1] - e[1]) < 8)));
  const spills = nodes.filter((n) => [...n.g.querySelectorAll('text')].some((t) =>
    t.getBBox().x + t.getBBox().width > n.box.x + n.box.width - 4)).map((n) => n.label);
  const scroll = svg.parentElement;
  return { hits: [...new Set(hits)], outside: [...new Set(outside)], merged, shared, spills,
    graph: svg.getBoundingClientRect().width,
    room: scroll.clientWidth, over: scroll.scrollWidth - scroll.clientWidth,
    page: document.querySelector('.content').scrollWidth - document.querySelector('.content').clientWidth };
}"""


def _graph(page: Page, width: int, *, over: bool) -> dict[str, Any]:
    """The graph's geometry at ``width``, once it has followed the card to scrolling or to fitting."""
    page.page.set_viewport_size({"width": width, "height": 900})
    expect(page.page.locator("[data-test=graph-cue]")).to_have_count(int(over))
    page.page.wait_for_function(
        """(over) => { const s = document.querySelector('[data-test=epic-graph]').parentElement;
        return (s.scrollWidth > s.clientWidth) === over; }""",
        arg=over,
    )
    return page.page.evaluate(GEOMETRY)


def test_three_waves_fit_the_card_and_no_edge_crosses_a_node(page: Page) -> None:
    _planting_epic(_work(page), THREE_WAVES, THREE_AFTER)
    page.sign_in("#/tasks/epic%3A10")
    page.page.wait_for_selector("[data-test=epic-graph]")
    for width in (1440, 980):
        found = _graph(page, width, over=False)
        assert (found["hits"], found["shared"], found["spills"], found["page"]) == ([], [], [], 0), width
        assert found["graph"] <= found["room"], width
        assert (found["outside"], found["merged"]) == ([], []), width
    expect(page.page.locator("[data-test=graph-scroll]")).not_to_have_attribute("tabindex", "0")
    page.shot("tasks-epic-graph")
    assert page.console == []


def test_more_waves_than_fit_scroll_inside_the_card_and_say_so(page: Page) -> None:
    waves = tuple(
        (f"Lift and store the dahlias of border {n}", f"Divide the irises of border {n}") for n in range(1, 8)
    )
    _planting_epic(_work(page), waves, {"S3": ("S1",), "S13": ("S2",), "S14": ("S13",), "S1": ("S11",)})
    page.sign_in("#/tasks/epic%3A10")
    page.page.wait_for_selector("[data-test=epic-graph]")
    found = _graph(page, 980, over=True)
    assert (found["hits"], found["shared"], found["spills"], found["page"]) == ([], [], [], 0)
    assert (found["outside"], found["merged"]) == ([], [])
    expect(page.page.locator("[data-test=graph-cue]")).to_have_text(
        "Scroll sideways to see all 7 waves →", use_inner_text=True
    )
    area = page.page.get_by_role("region", name="Dependency graph, scrolls sideways")
    area.focus()
    expect(area).to_be_focused()
    page.page.keyboard.press("ArrowRight")
    page.page.wait_for_function("() => document.querySelector('[data-test=graph-scroll]').scrollLeft > 0")
    assert violations(page.page) == []
    area.evaluate("(el) => { el.scrollLeft = 0; el.blur(); }")
    page.shot("tasks-epic-graph-wide")
    assert page.console == []


def test_an_edge_back_from_the_last_wave_stays_inside_the_picture(page: Page) -> None:
    _planting_epic(_work(page), THREE_WAVES, {"S1": ("S6", "S7"), "S4": ("S7",)})
    page.sign_in("#/tasks/epic%3A10")
    page.page.wait_for_selector("[data-test=epic-graph]")
    for width in (1440, 980):
        found = _graph(page, width, over=False)
        assert (found["outside"], found["hits"], found["merged"]) == ([], [], []), width
    assert page.console == []


def test_edges_of_different_specs_never_share_a_run(page: Page) -> None:
    waves = (
        tuple(f"Turn compost heap {n}" for n in range(1, 8)),
        ("Net the soft fruit", "Stake the runner beans"),
        tuple(f"Mulch the long border {n}" for n in range(1, 8)),
    )
    # Six specs of the first wave skip to the last one through the same gap between rows; others stay or step.
    skips = tuple(f"S{i}" for i in range(1, 7))
    after = {
        "S16": skips, "S15": skips[:4], "S7": ("S1", "S2", "S3", "S4"), "S6": ("S5",),
        "S8": skips[1:5], "S9": skips[:5], "S2": ("S10", "S11"),
    }  # fmt: skip
    _planting_epic(_work(page), waves, after)
    page.sign_in("#/tasks/epic%3A10")
    page.page.wait_for_selector("[data-test=epic-graph]")
    for width in (1440, 980):
        page.page.set_viewport_size({"width": width, "height": 900})
        page.page.wait_for_function(
            """() => { const g = document.querySelector('[data-test=epic-graph]');
            return g.parentElement.clientWidth > 0; }"""
        )
        found = page.page.evaluate(GEOMETRY)
        assert (found["merged"], found["outside"], found["hits"], found["shared"], found["page"]) == (
            [], [], [], [], 0,
        ), width  # fmt: skip
    page.shot("tasks-epic-graph-dense")
    assert page.console == []


def test_the_decide_view_opens_the_text_to_approve_and_notes(page: Page) -> None:
    page.sign_in("#/tasks/decide")
    page.page.wait_for_selector(".decide-item")
    kinds = [i.get_attribute("data-kind") for i in page.page.locator(".decide-item").all()]
    assert kinds == ["approval", "decision"]
    expect(page.page.locator(".decide-item[data-spec='14'] [data-test=decide-approve]")).to_have_count(0)
    page.page.click(".decide-item[data-spec='12'] [data-test=decide-approve]")
    page.page.wait_for_selector("[data-test=spec-title]:has-text('Spec view')")
    expect(page.page.locator("[data-test=approve]")).to_have_count(1)
    page.page.go_back()
    page.page.wait_for_selector(".decide-item")
    page.page.click(".decide-item[data-spec='14'] [data-test=decide-note]")
    page.page.fill(".decide-item[data-spec='14'] [data-test=note-text]", "Unblock by splitting it.")
    page.page.click(".decide-item[data-spec='14'] [data-test=note-save]")
    page.page.wait_for_selector("[data-test=notice]:has-text('Note added to #14')")
    assert _work(page).calls == [("note", ("14", "Unblock by splitting it."))]
    page.shot("tasks-decide")
    assert page.console == []


@pytest.mark.parametrize("tasks_portal", [True], indirect=True)
def test_read_only_hides_every_write_control(page: Page) -> None:
    page.sign_in("#/tasks")
    page.page.wait_for_selector("[data-test=card]")
    expect(page.page.locator("[data-test=read-only]")).to_have_count(1)
    for control in ("capture-open", "move-up", "move-down"):
        assert page.page.locator(f"[data-test={control}]").count() == 0, control
    expect(page.page.locator("[data-test=card][draggable=true]")).to_have_count(0)
    page.page.goto(f"{page.portal.url}/#/tasks/spec%3A12")
    page.page.wait_for_selector("[data-test=spec-title]")
    expect(page.page.locator("[data-test=approve], [data-test=note-form]")).to_have_count(0)
    page.page.goto(f"{page.portal.url}/#/tasks/decide")
    page.page.wait_for_selector(".decide-item")
    expect(page.page.locator("[data-test=decide-approve], [data-test=decide-note]")).to_have_count(0)
    assert _work(page).calls == []
    assert page.console == []


VIEWS = ("board", "spec%3A12", "spec%3A14", "epics", "epic%3A10", "decide")


@pytest.mark.parametrize("view", VIEWS)
def test_every_view_passes_the_check_and_keeps_the_page_width(page: Page, view: str) -> None:
    long = "Keep the board readable when a title is as long as the store accepts, with no break in sight " * 2
    work = _work(page)
    work.rows = [replace(row, title=long.strip()) if row.id in {"10", "12"} else row for row in work.rows]
    page.sign_in(f"#/tasks/{view}")
    for theme in ("light", "dark"):
        page.page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
        assert violations(page.page) == [], theme
    for width in (980, 1440):
        page.page.set_viewport_size({"width": width, "height": 860})
        over = page.page.evaluate(
            "['html', '.content'].map((s) => document.querySelector(s)).map((e) => e.scrollWidth - e.clientWidth)"
        )
        assert over == [0, 0], width
    assert page.console == []


@pytest.mark.parametrize(
    ("view", "read", "there"),
    [
        ("board", "board", "[data-test=card]"),
        ("spec%3A12", "spec", "[data-test=spec-title]"),
        ("epics", "epics", "[data-epic='10']"),
        ("epic%3A10", "epic", "[data-test=epic-waits]"),
        ("decide", "decide", ".decide-item"),
    ],
)
def test_a_refresh_that_fails_says_that_the_view_is_old(page: Page, view: str, read: str, there: str) -> None:
    page.sign_in(f"#/tasks/{view}")
    expect(page.page.locator(there).first).to_be_visible()
    expect(page.page.locator("[data-test=behind]")).to_have_count(0)
    url = re.compile(rf"/api/panels/tasks/{read}(\?|$)")
    page.page.route(url, lambda r: r.fulfill(status=503, body='{"error": "no answer"}'))
    page.page.click("[data-test=refresh]")
    behind = page.page.locator("[data-test=behind]")
    expect(behind).to_contain_text("may be out of date. no answer")
    expect(page.page.locator(there).first).to_be_visible()  # what was read stays
    page.shot(f"tasks-{read}-old")
    page.page.unroute(url)
    behind.locator("button").click()
    expect(behind).to_have_count(0)


def test_an_empty_queue_that_is_old_does_not_say_that_nothing_waits(page: Page) -> None:
    work: Any = _work(page)
    work.waiting = list
    page.sign_in("#/tasks/decide")
    main = page.page.locator("main")
    expect(main).to_contain_text("Nothing waits for a decision.")
    page.page.route("**/api/panels/tasks/decide", lambda r: r.fulfill(status=503, body='{"error": "no answer"}'))
    page.page.click("[data-test=refresh]")
    expect(main).to_contain_text("Nothing waited for a decision at the last read that answered.")
    expect(main).not_to_contain_text("Nothing waits for a decision.")


def test_a_section_that_could_not_be_read_says_so_in_its_place_and_is_read_again(page: Page) -> None:
    work: Any = _work(page)
    work.lost = ("Problem", "Discoveries")
    page.sign_in("#/tasks/spec%3A12")
    problem = page.page.locator("[data-heading=Problem]")
    expect(problem).to_contain_text("This section could not be read. launcher exceeded 30s")
    expect(problem).not_to_contain_text("Not written yet.")
    expect(page.page.locator("[data-heading=Design] [data-test=markdown]")).to_be_visible()  # the rest stays
    expect(page.page.locator(".spec-figures dd")).to_have_text(["1/2", re.compile(r"^\d+$"), "—", "—", "1"])
    page.shot("tasks-spec-unread")
    for theme in ("light", "dark"):
        page.page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
        assert violations(page.page) == [], theme
    page.page.click("[role=tab][data-view=decisions]")
    expect(page.page.locator("[data-test=decisions]")).to_contain_text("could not be read")
    assert "None" not in page.page.locator("[role=tabpanel]").inner_text()
    work.lost = ()
    page.page.click("[data-test=decisions] button")
    expect(page.page.locator("[data-test=discoveries] li")).to_have_text(["found a flaky read"])
    page.page.click("[role=tab][data-view=overview]")
    expect(problem.locator("[data-test=markdown]")).to_be_visible()
    assert page.console == []


def test_the_epic_view_says_the_verdict_and_what_it_could_not_read(page: Page) -> None:
    work: Any = _work(page)
    page.sign_in("#/tasks/epic%3A10")
    health = page.page.locator("[data-test=epic-health]")
    expect(health).to_have_attribute("data-health", "blocked")
    expect(page.page.locator("main")).to_contain_text("1 of 3 specs blocked; the target 2025-02-28 has passed")
    calm = replace(work.epic("10"), members=tuple(replace(m, waiting_on=()) for m in work.epic("10").members))
    work.epic = lambda _id: calm
    work.broken, work.lost = True, ("Problem",)
    page.page.reload()
    expect(health).to_have_attribute("data-health", "unread")
    expect(page.page.locator("main")).to_contain_text("dates could not be read")
    expect(page.page.locator("[data-test=not-read]")).to_contain_text("The goal of this epic could not be read.")
    expect(page.page.locator("[data-test=epic-view]")).to_be_visible()
    page.shot("tasks-epic-unread")


def test_the_epic_view_keeps_a_dropped_spec_out_of_the_counts(page: Page) -> None:
    work = _work(page)
    _planting_epic(work, (("Mend the cold frames", "Label the rows", "Sow under glass"),), {})
    found = work.epic("10")
    gone = replace(found.members[0], status="dropped", stage="archive")
    hidden = replace(found.members[1], status="unverified", stage="archive")
    epic = replace(found, members=(gone, hidden, found.members[2]))
    work.epic = lambda _spec_id: epic  # type: ignore[method-assign]
    page.sign_in("#/tasks/epics")
    page.page.click("[data-epic='10']")
    page.page.wait_for_selector("[data-test=epic-graph]")
    done = page.page.locator("[data-test=progress] .kpi", has_text="Specs done")
    expect(done.locator(".kpi-value")).to_have_text("—")  # the one not read may be done
    expect(done).to_contain_text("1 spec not read")
    expect(page.page.locator("tr[data-member=S1] [data-test=member-state]")).to_have_text("Dropped")
    expect(page.page.locator("tr[data-member=S2] [data-test=member-state]")).to_have_text("Not read")
    expect(page.page.locator("[data-wave='1']").first).to_contain_text("1 dropped", use_inner_text=True)
    page.shot("tasks-epic-dropped")
    assert page.console == []


def test_a_card_says_its_age_and_how_far_it_got(page: Page) -> None:
    page.sign_in("#/tasks")
    card = page.page.locator("[data-test=card][data-id='11']")
    expect(card.locator("[data-test=age]")).to_have_text("3 d", use_inner_text=True)
    expect(card.locator("[data-test=task-progress]")).to_have_text("1/2", use_inner_text=True)
    expect(card.locator("progress")).to_have_attribute("aria-label", "1 of 2 tasks done")
    expect(page.page.locator("[data-test=card][data-id='14'] [data-test=age]")).to_have_text("today")
    fresh = page.page.locator("[data-test=card][data-id='15']")
    expect(fresh.locator("[data-test=age]")).to_have_text("age —")
    expect(fresh.locator("[data-test=task-progress], [data-test=tasks-not-read]")).to_have_count(0)
    page.shot("tasks-board-progress")
    assert page.console == []


def test_tasks_not_read_are_never_nothing_blocked(page: Page) -> None:
    work = _work(page)
    reason = "work-timeout: launcher exceeded 30s"
    work.rows = [
        replace(row, checked=None, total=None, blocked=None, tasks_unread=reason, stage=row.stage)
        if row.phase == "plans"
        else row
        for row in work.rows
    ]
    work.waiting = list  # type: ignore[method-assign]
    page.sign_in("#/tasks")
    expect(page.page.locator("[data-test=tasks-unread]")).to_contain_text("Which of them are blocked is not known")
    expect(page.page.locator("[data-test=card][data-id='11'] [data-test=tasks-not-read]")).to_be_visible()
    bar = page.page.locator("[data-test=board-foot]")
    expect(bar.locator("[data-count=waits]")).to_have_text("decisions wait for you: not known")
    expect(bar.locator("[data-count=blocked]")).to_have_text("at least 1 blocked")  # the stage alone says one
    page.shot("tasks-board-unread")
    page.page.goto(f"{page.portal.url}/#/tasks/decide")
    expect(page.page.locator("[data-test=tasks-unread]")).to_be_visible()
    expect(page.page.locator(".screen")).to_contain_text("No spec that was read waits for a decision.")
    expect(page.page.locator(".screen")).not_to_contain_text("Nothing waits for a decision")
    page.shot("tasks-queue-unread")
    assert page.console == []


def test_the_spec_lists_its_commits_beside_the_tasks(page: Page) -> None:
    page.sign_in("#/tasks/spec%3A12")
    expect(page.page.locator("[data-test=commit]").first).to_have_text("0123456")
    expect(page.page.locator("[data-test=commits-figure] dd").first).to_have_text("1")
    expect(page.page.locator("a[data-test=commit]")).to_have_count(0)  # no origin: no link
    page.shot("tasks-spec-commits")
    assert page.console == []


def test_commits_that_were_not_read_show_a_dash_and_why(page: Page) -> None:
    work = _work(page)
    real = work.spec
    work.spec = lambda i: replace(  # type: ignore[method-assign]
        real(i), commits_unread="the launcher does not send the commits of the tasks"
    )
    page.sign_in("#/tasks/spec%3A12")
    expect(page.page.locator("[data-test=commits-figure] dd").first).to_have_text("—")
    expect(page.page.locator("[data-test=not-read]").first).to_contain_text("does not send the commits")
    page.shot("tasks-spec-commits-unread")
    assert page.console == []


def test_the_epic_shows_progress_and_age_of_each_member(page: Page) -> None:
    page.sign_in("#/tasks/epic%3A10")
    first = page.page.locator("tr[data-member=S1]")
    expect(first.locator("[data-test=task-progress]")).to_have_text("1/2")
    expect(first.locator("[data-test=member-age]")).to_have_text("3 d")
    expect(page.page.locator("tr[data-member=S2] [data-test=member-age]")).to_have_text("—")
    page.shot("tasks-epic-progress")
    assert page.console == []


def test_an_epic_with_tasks_not_read_never_says_that_nothing_waits(page: Page) -> None:
    work = _work(page)
    real = work.epic

    def unread(ref: str) -> Any:  # noqa: ANN401 - the fake's epic
        found = real(ref)
        reason = "work-timeout: launcher exceeded 30s"
        return replace(found, members=tuple(replace(m, tasks_unread=reason, status="open") for m in found.members))

    work.epic = unread  # type: ignore[method-assign]
    work.waiting = list  # type: ignore[method-assign]
    page.sign_in("#/tasks/epic%3A10")
    waits = page.page.locator("[data-test=epic-waits]")
    expect(waits).to_contain_text("Not known")
    expect(waits).to_contain_text("3 specs not read")  # the one that waits on another is not left out
    expect(waits).not_to_contain_text("nothing waits")
    expect(waits).not_to_contain_text("0 decisions")
    page.shot("tasks-epic-waits-unread")
    assert page.console == []


@pytest.mark.parametrize(("unread", "unchecked"), [(True, False), (False, True), (True, True)])
def test_the_epic_counts_of_done_and_blocked_are_floors_when_a_spec_was_not_read(
    page: Page,
    unread: bool,  # noqa: FBT001
    unchecked: bool,  # noqa: FBT001
) -> None:
    work = _work(page)
    real = work.epic

    def partly(ref: str) -> Any:  # noqa: ANN401 - the fake's epic
        found = real(ref)
        first, second, third = found.members[:3]
        reason = "work-timeout: launcher exceeded 30s"
        members = (
            replace(first, group=1, status="done", stage="archive", waiting_on=()),
            replace(second, group=1, status="open", stage="blocked", waiting_on=()),
            replace(third, group=1, status="unverified", waiting_on=()) if unread else
            replace(third, group=1, status="open", stage="ready", waiting_on=()),
        )  # fmt: skip
        if unchecked:
            members = (*members, replace(third, label="S4", spec="99", group=1, status="open", stage="ready",
                                         waiting_on=(), after=(), tasks_unread=reason))  # fmt: skip
        return replace(found, members=members, progress=replace(found.progress, done=1))

    work.epic = partly  # type: ignore[method-assign]
    page.sign_in("#/tasks/epic%3A10")
    done = "at least 1" if unread else "1"
    total = 4 if unchecked else 3
    figures = page.page.locator("[data-test=progress]")
    expect(figures.locator(".kpi", has_text="Specs done").locator(".kpi-value")).to_have_text(f"{done} of {total}")
    expect(figures.locator(".kpi", has_text="Waves done")).to_contain_text("at least 1 blocked")
    wave = page.page.locator("tbody[data-wave='1'] tr.wave")
    expect(wave).to_contain_text(f"{done} of {total} specs", use_inner_text=True)
    expect(wave).to_contain_text("at least 1 blocked")
    expect(wave).not_to_contain_text("all done")
    expect(page.page.locator("[data-test=epic-health]")).to_contain_text("Blocked")
    expect(page.page.locator(".page-head, main").first).to_contain_text("at least 1 of")
    page.shot(f"tasks-epic-floor-{int(unread)}{int(unchecked)}")
    assert page.console == []


def test_an_empty_wave_says_no_specs_and_is_not_done(page: Page) -> None:
    work = _work(page)
    real = work.epic

    def empty(ref: str) -> Any:  # noqa: ANN401 - the fake's epic
        found = real(ref)
        return replace(found, groups=(*found.groups, "Later"))

    work.epic = empty  # type: ignore[method-assign]
    page.sign_in("#/tasks/epic%3A10")
    wave = page.page.locator("tbody[data-wave='3'] tr.wave")
    expect(wave).to_contain_text("no specs", use_inner_text=True)
    expect(wave).not_to_contain_text("all done")
    expect(wave).not_to_contain_text("0 of 0")
    expect(wave.locator(".segbar")).to_have_attribute("aria-label", "no specs")
    expect(page.page.locator("[data-test=progress]")).to_contain_text("0 of 3")
    page.shot("tasks-epic-empty-wave")
    assert page.console == []


@pytest.mark.parametrize("case", ["unread", "unchecked", "none-ready", "unmerged"])
def test_the_epic_says_what_it_does_not_know_of_the_other_counts(page: Page, case: str) -> None:
    work = _work(page)
    real = work.epic
    reason = "work-timeout: launcher exceeded 30s"

    def other(ref: str) -> Any:  # noqa: ANN401 - the fake's epic
        found = real(ref)
        first, second, third = found.members[:3]
        first = replace(first, group=1, status="open", stage="executing", waiting_on=())
        second = replace(second, group=1, status="open", stage="ready", waiting_on=())
        third = replace(third, group=1, status="open", stage="ready", waiting_on=(), after=())
        if case == "unread":
            second, third = replace(second, status="dropped"), replace(third, status="unverified")
        elif case == "unchecked":
            third = replace(third, tasks_unread=reason)
        elif case == "none-ready":
            first, second, third = (replace(m, tasks_unread=reason) for m in (first, second, third))
        else:
            third = replace(third, status="unmerged", stage="archive")
        return replace(found, members=(first, second, third), progress=replace(found.progress, ready=3))

    work.epic = other  # type: ignore[method-assign]
    page.sign_in("#/tasks/epic%3A10")
    wave = page.page.locator("tbody[data-wave='1'] tr.wave")
    waves = page.page.locator("[data-test=progress] .kpi", has_text="Waves done")
    words = {
        "unread": (["at least 1 building", "1 not read", "1 dropped"], "at least 1 ready to start"),
        "unchecked": (["1 building", "at least 1 not started", "tasks of 1 not read"], "at least 2 ready to start"),
        "none-ready": (["building: not known", "not started: not known"], "ready to start: not known"),
        "unmerged": (["1 building", "1 not started", "1 not merged"], "at least 2 ready to start"),
    }
    said, ready = words[case]
    for text in said:
        expect(wave).to_contain_text(text)
    expect(waves).to_contain_text(ready)
    label = wave.locator(".segbar")
    for text in said:
        if "tasks of" not in text and "dropped" not in text:
            expect(label).to_have_attribute("aria-label", re.compile(re.escape(text)))
    if case == "unmerged":
        expect(page.page.locator("[data-test=members] tr.member [data-test=member-state]").nth(2)).to_have_text(
            "Not merged"
        )
        expect(page.page.locator("[data-test=epic-graph]")).to_contain_text("not merged")
    page.shot(f"tasks-epic-counts-{case}")
    assert page.console == []
