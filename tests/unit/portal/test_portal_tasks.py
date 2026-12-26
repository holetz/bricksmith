"""The ``tasks`` panel over a fake work source: board, spec, epics, epic, decide, writes, summary and inbox."""
# ruff: noqa: EM101 - the fake source fails with fixed messages

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.cache import Key, ReadCache
from bricksmith.app.guards import Refused
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.panels.tasks import PANEL, Tasks
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work import (
    Epic,
    EpicMember,
    GitStoreSource,
    Progress,
    Schedule,
    ScheduleNode,
    SpecDetail,
    SpecSummary,
    Task,
    WaitingItem,
    WorkConflictError,
    WorkError,
    WriteResult,
)
from bricksmith.portal.work.refusals import APP_WRITES

if TYPE_CHECKING:
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "t" * 40
JSON = {"authorization": f"Bearer {TOKEN}", "content-type": "application/json"}
HOSTILE = '<script>window.__owned = 1</script>\n\n<img src=x onerror="window.__owned = 2">'


def _specs() -> list[SpecSummary]:
    return [
        SpecSummary("10", "Portal epic", stage="executing", is_epic=True, rank=1),
        SpecSummary("11", "Board screen", stage="executing", rank=2, complexity="high", assignee="ana",
                    tags=("portal", "ui"), epic="10", records=("spec:approved",), claim="host-a", age_days=3, checked=1,
                    total=2, blocked=0),
        SpecSummary("12", "Spec view", stage="ready", rank=3, complexity="medium", tags=("portal",), epic="10"),
        SpecSummary("13", "Epic view", stage="ready", rank=4, epic="10"),
        SpecSummary("14", "Stuck refactor", stage="blocked", rank=5, age_days=0, checked=1, total=3, blocked=1),
        SpecSummary("15", "Fresh idea", stage="captured", rank=None),
        SpecSummary("16", "Odd stage", stage="reviewing", rank=6),
        SpecSummary("9", "Shipped", phase="archive", stage="archive", rank=None),
    ]  # fmt: skip


class FakeWork:
    """An in-memory work source with the protocol's reads and writes."""

    def __init__(self) -> None:
        self.rows = _specs()
        self.calls: list[tuple[str, Any]] = []
        self.next_id = 17
        self.fail_with: Exception | None = None
        self.agent: bool | None = None
        self.approved_text: object = None

    def specs(self) -> list[SpecSummary]:
        return list(self.rows)

    def spec(self, spec_id: str) -> SpecDetail:
        row = next((s for s in self.rows if s.id == spec_id), None)
        if row is None:
            raise WorkError("sp-not-found", f"no spec {spec_id}")
        bodies = {
            "Problem": f"The **board** of `{row.title}`.\n\n- first point\n- second point\n\n{HOSTILE}",
            "Design": "### Shape\n\nSee [the guide](https://example.invalid/guide) and [bad](javascript:alert(1)) "
                      "and [ctl](\u0001javascript:alert(2)) and [back](\\\\evil.example/x) "
                      "and [slash](/\\evil.example/y) and [here](#shape) and [rel](docs/a.md).",
            "Discoveries": "- found a flaky read\n- decision: keep rank-only drags — the epic says so",
        }  # fmt: skip
        return SpecDetail(
            summary=row,
            sections={"Problem": "filled", "Design": "filled", "Risks": "absent", "Discoveries": "filled"},
            tasks=(
                Task(checked=True, text="1.1 first", commit="0123456789abcdef"),
                Task(checked=False, text="1.2 second"),
            ),
            ready=row.stage == "ready",
            missing=() if row.stage == "ready" else ("Risks",),
            approved="spec:approved" in row.records,
            bodies=bodies,
            record_values={
                "branch": {"base": "main", "work": f"plan/{row.id}-x"},
                "pr": {"number": "7", "url": "https://example.invalid/pull/7"},
                "approved": {"by": "human"},
            },
        )

    def epics(self) -> list[SpecSummary]:
        return [s for s in self.rows if s.is_epic]

    def epic(self, spec_id: str) -> Epic:
        if spec_id != "10":
            raise WorkError("work-not-epic", f"spec {spec_id} lists no members")
        members = (
            EpicMember("S1", "Board screen", spec="11", group=1, status="open", stage="executing", checked=1, total=2,
                       age_days=3),
            EpicMember("S2", "Spec view", spec="12", group=1, status="open", stage="ready"),
            EpicMember("S3", "Epic view", spec="13", group=2, status="open", stage="ready", after=("S1", "S2"),
                       waiting_on=("S1",)),
        )  # fmt: skip
        return Epic(
            summary=self.rows[0], groups=("Screens", "Polish"), members=members,
            progress=Progress(done=0, total=3, blocked=1, ready=1), critical_path=("S1", "S3"),
        )  # fmt: skip

    def schedule(self) -> Schedule:
        return Schedule()

    def waiting(self) -> list[WaitingItem]:
        return [WaitingItem("12", "approval", "ready and not approved"),
                WaitingItem("14", "decision", "blocked and needs a decision")]  # fmt: skip

    def tasks_of(self, spec_ids: list[str]) -> dict[str, dict[str, int] | None]:
        return dict.fromkeys(spec_ids)

    def activity(self) -> list[Any]:
        return []

    def _write(self, name: str, payload: Any) -> None:  # noqa: ANN401 - whatever the write took
        if self.fail_with is not None:
            raise self.fail_with
        self.calls.append((name, payload))

    def capture(self, title: str, problem: str) -> WriteResult:
        self._write("capture", (title, problem))
        spec_id = str(self.next_id)
        self.next_id += 1
        self.rows.append(SpecSummary(spec_id, title, stage="captured"))
        return WriteResult(ok=True, spec_id=spec_id)

    def agent_run(self) -> bool | None:
        return self.agent

    def approve(self, spec_id: str, version: object = None) -> WriteResult:
        self._write("approve", spec_id)
        self.approved_text = version
        self.rows = [replace(s, stage="approved", records=(*s.records, "spec:approved")) if s.id == spec_id else s
                     for s in self.rows]  # fmt: skip
        return WriteResult(ok=True, spec_id=spec_id)

    def rank(self, spec_id: str, *, before: str | None = None, after: str | None = None) -> WriteResult:
        self._write("rank", (spec_id, before, after))
        order = [s for s in sorted(self.rows, key=lambda s: (s.rank is None, s.rank or 0)) if s.rank is not None]
        moving = next(s for s in order if s.id == spec_id)
        order.remove(moving)
        anchor = next(i for i, s in enumerate(order) if s.id == (before or after))
        order.insert(anchor if before else anchor + 1, moving)
        ranks = {s.id: i for i, s in enumerate(order, 1)}
        self.rows = [replace(s, rank=ranks.get(s.id, s.rank)) for s in self.rows]
        return WriteResult(ok=True, spec_id=spec_id, detail={"order": [s.id for s in order]})

    def note(self, spec_id: str, text: str) -> WriteResult:
        self._write("note", (spec_id, text))
        return WriteResult(ok=True, spec_id=spec_id)


@pytest.fixture
def work() -> FakeWork:
    return FakeWork()


@pytest.fixture
def portal_tasks_panel(work: FakeWork) -> Tasks:
    return Tasks(work)  # type: ignore[arg-type]


def _ctx(tmp_path: Path, **kw: Any) -> PortalContext:  # noqa: ANN401
    return PortalContext(tmp_path, PortalConfig(), **kw)


def test_the_panel_keeps_the_contract_and_is_a_builtin() -> None:
    assert check(PANEL) is None
    assert "bricksmith.portal.panels.tasks" in BUILTINS
    assert (PANEL.id, PANEL.section) == ("tasks", "work")
    assert PANEL.screen is not None
    assert PANEL.screen.name == "tasks.js"
    assert sorted(PANEL.writes()) == ["approve", "capture", "note", "rank"]
    assert PANEL.writes()["approve"].role == "approver"


def test_without_a_launcher_or_store_branch_the_panel_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    # A basetemp inside a checkout must not let git walk up to that checkout's own store branch.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    reason = Tasks().available(_ctx(tmp_path))
    assert reason is not None
    assert "no quenching launcher" in reason
    assert Tasks().version(_ctx(tmp_path)) == ""


def test_a_launcher_makes_the_panel_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUENCHING_CQ", "/bin/true")
    assert Tasks().available(_ctx(tmp_path)) is None


def test_the_board_groups_open_specs_by_stage_in_rank_order(tmp_path: Path, portal_tasks_panel: Tasks) -> None:
    board = portal_tasks_panel.board(_ctx(tmp_path), {})
    stages = [c["stage"] for c in board["columns"]]
    assert stages == ["captured", "proposed", "designed", "ready", "approved", "executing", "blocked", "reviewing"]
    cards = {c["stage"]: [card["id"] for card in c["cards"]] for c in board["columns"]}
    assert cards["ready"] == ["12", "13"]
    assert cards["executing"] == ["11"]  # the epic is not a card
    assert "9" not in str(cards)  # archived specs are not on the board
    board_card = board["columns"][5]["cards"][0]
    assert board_card == {
        "id": "11", "title": "Board screen", "stage": "executing", "rank": 2, "complexity": "high", "epic": "10",
        "assignee": "ana", "tags": ["portal", "ui"], "claimed": "host-a", "blocked": False, "waiting_on": [],
        "approved": True, "waits": None, "age_days": 3, "started": True, "progress": {"done": 1, "total": 2},
        "blocked_tasks": 0, "tasks_unread": "",
    }  # fmt: skip
    assert board["columns"][6]["cards"][0]["blocked"] is True
    waits = {card["id"]: card["waits"] for c in board["columns"] for card in c["cards"] if card["waits"]}
    assert waits == {
        "12": {"kind": "approval", "reason": "ready and not approved"},
        "14": {"kind": "decision", "reason": "blocked and needs a decision"},
    }
    assert (board["total"], board["shown"]) == (6, 6)
    assert board["epics"] == [{"id": "10", "title": "Portal epic"}]
    assert board["tags"] == ["portal", "ui"]
    assert board["writable"] is True
    assert board["can_approve"] is True
    assert board["cli"] == "cq specs rank --json"
    assert len(board["version"]) == 16


def test_the_board_filters_by_epic_tag_and_text(tmp_path: Path, portal_tasks_panel: Tasks) -> None:
    ctx = _ctx(tmp_path)

    def ids(query: dict[str, str]) -> list[str]:
        return [card["id"] for c in portal_tasks_panel.board(ctx, query)["columns"] for card in c["cards"]]

    assert ids({"epic": "10"}) == ["12", "13", "11"]
    by_epic = portal_tasks_panel.board(ctx, {"epic": "10"})
    epic_view = next(card for c in by_epic["columns"] for card in c["cards"] if card["id"] == "13")
    assert (epic_view["blocked"], epic_view["waiting_on"]) == (True, ["S1"])
    assert ids({"tag": "ui"}) == ["11"]
    assert ids({"q": "VIEW"}) == ["12", "13"]
    assert ids({"q": "#14"}) == ["14"]
    assert portal_tasks_panel.board(ctx, {"tag": "portal"})["shown"] == 2
    with pytest.raises(Refused) as refused:
        portal_tasks_panel.board(ctx, {"epic": "99"})
    assert refused.value.status == 422


def test_read_only_viewer_and_the_store_fallback_hide_writes(tmp_path: Path, portal_tasks_panel: Tasks) -> None:
    assert portal_tasks_panel.board(_ctx(tmp_path, extras={"read_only": True}), {})["writable"] is False
    viewer = portal_tasks_panel.board(_ctx(tmp_path, role="viewer"), {})
    assert (viewer["writable"], viewer["can_approve"]) == (False, False)
    operator = portal_tasks_panel.board(_ctx(tmp_path, role="operator"), {})
    assert (operator["writable"], operator["can_approve"]) == (True, False)
    fallback = Tasks(GitStoreSource(tmp_path))
    rights = fallback._rights(_ctx(tmp_path))  # noqa: SLF001 - the fallback's rights without a store to read
    assert rights == {"writable": False, "can_approve": False, "store": "store branch (read-only)"}
    with pytest.raises(Refused) as refused:
        fallback.note(_ctx(tmp_path), {"spec": "1", "text": "x"})
    assert refused.value.status == 403


def test_the_spec_read_carries_sections_tasks_discoveries_decisions_records_and_links(
    tmp_path: Path, portal_tasks_panel: Tasks
) -> None:
    spec = portal_tasks_panel.spec(_ctx(tmp_path), {"id": "#12"})
    assert [s["heading"] for s in spec["sections"]] == ["Problem", "Design", "Risks"]
    assert spec["sections"][0]["body"].startswith("The **board**")
    assert spec["sections"][2] == {"heading": "Risks", "state": "absent", "body": ""}
    assert spec["tasks"] == [
        {"checked": True, "text": "1.1 first", "commit": "0123456789abcdef"},
        {"checked": False, "text": "1.2 second"},
    ]
    assert spec["discoveries"] == ["found a flaky read"]
    assert spec["decisions"] == ["keep rank-only drags — the epic says so"]
    assert spec["links"] == {"branch": "plan/12-x", "base": "main", "pr": "https://example.invalid/pull/7",
                             "pr_number": "7"}  # fmt: skip
    assert spec["records"]["approved"] == {"by": "human"}
    assert spec["cli"] == "cq specs show 12 --json"
    assert (spec["ready"], spec["complexity"]) == (True, "medium")
    assert spec["epic"] == {"id": "10", "title": "Portal epic"}
    assert spec["place"] == {"at": 2, "of": 5}  # the epic and the unranked spec hold no place
    assert spec["waits"] == {"kind": "approval", "reason": "ready and not approved"}
    loose = portal_tasks_panel.spec(_ctx(tmp_path), {"id": "15"})
    assert (loose["epic"], loose["place"], loose["waits"], loose["is_epic"]) == (None, None, None, False)
    assert portal_tasks_panel.spec(_ctx(tmp_path), {"id": "10"})["is_epic"] is True
    with pytest.raises(Refused, match="id is required"):
        portal_tasks_panel.spec(_ctx(tmp_path), {})
    with pytest.raises(Refused) as refused:
        portal_tasks_panel.spec(_ctx(tmp_path), {"id": "404"})
    assert (refused.value.status, refused.value.message) == (422, "the specs could not be read (sp-not-found)")


def test_the_epic_reads_carry_waves_members_edges_and_blocked_members(
    tmp_path: Path, portal_tasks_panel: Tasks
) -> None:
    assert portal_tasks_panel.epics(_ctx(tmp_path), {})["epics"] == [
        {"id": "10", "title": "Portal epic", "stage": "executing", "phase": "plans"}
    ]
    epic = portal_tasks_panel.epic(_ctx(tmp_path), {"id": "10"})
    assert epic["waves"] == ["Screens", "Polish"]
    assert [m["label"] for m in epic["members"]] == ["S1", "S2", "S3"]
    assert epic["edges"] == [{"from": "S1", "to": "S3"}, {"from": "S2", "to": "S3"}]
    assert [m["blocked"] for m in epic["members"]] == [False, False, True]
    assert [bool(m["waits"]) for m in epic["members"]] == [False, True, False]
    assert epic["progress"] == {"done": 0, "total": 3, "blocked": 1, "ready": 1, "dropped": 0, "unread": 0}
    assert epic["critical_path"] == ["S1", "S3"]
    assert epic["cli"] == "cq specs status 10 --json"
    with pytest.raises(Refused, match="work-not-epic"):
        portal_tasks_panel.epic(_ctx(tmp_path), {"id": "11"})


def test_decide_summary_and_inbox_list_what_waits_for_a_person(tmp_path: Path, portal_tasks_panel: Tasks) -> None:
    ctx = _ctx(tmp_path)
    decide = portal_tasks_panel.decide(ctx, {})
    assert [(i["spec"], i["kind"], i["actions"]) for i in decide["items"]] == [
        ("12", "approval", ["approve", "note"]), ("14", "decision", ["note"]),
    ]  # fmt: skip
    assert decide["items"][0]["title"] == "Spec view"
    summary = portal_tasks_panel.summary(ctx)
    assert (summary.state, summary.waiting) == ("attention", 2)
    assert summary.text == "6 open · 2 waiting for a decision"
    inbox = portal_tasks_panel.inbox(ctx)
    assert [(i.id, i.href, i.kind) for i in inbox] == [
        ("approval-12", "#/tasks/spec:12", "approval"), ("decision-14", "#/tasks/spec:14", "decision"),
    ]  # fmt: skip
    assert inbox[0].title == "#12 Spec view: ready and not approved"
    assert (inbox[0].role, dict(inbox[0].action)) == ("approver", {})  # Home shows no text, so it opens the spec
    assert (inbox[1].role, dict(inbox[1].action)) == ("viewer", {})


def test_rank_moves_within_the_board_and_refuses_a_stale_version(
    tmp_path: Path, portal_tasks_panel: Tasks, work: FakeWork
) -> None:
    ctx = _ctx(tmp_path)
    version = portal_tasks_panel.board(ctx, {})["version"]
    done = portal_tasks_panel.rank(ctx, {"spec": "13", "before": "12", "version": version})
    assert done["ok"] is True
    assert work.calls == [("rank", ("13", "12", None))]
    ready = next(c for c in portal_tasks_panel.board(ctx, {})["columns"] if c["stage"] == "ready")
    assert [card["id"] for card in ready["cards"]] == ["13", "12"]
    with pytest.raises(Refused) as stale:
        portal_tasks_panel.rank(ctx, {"spec": "12", "before": "13", "version": version})
    assert stale.value.status == 409
    assert len(work.calls) == 1
    with pytest.raises(Refused, match="exactly one"):
        portal_tasks_panel.rank(ctx, {"spec": "12", "version": version})


def test_writes_map_work_errors_to_refusals(tmp_path: Path, portal_tasks_panel: Tasks, work: FakeWork) -> None:
    ctx = _ctx(tmp_path)
    version = portal_tasks_panel.board(ctx, {})["version"]
    work.fail_with = WorkConflictError("sp-stale-write", "moved")
    with pytest.raises(Refused) as conflict:
        portal_tasks_panel.rank(ctx, {"spec": "13", "before": "12", "version": version})
    assert conflict.value.status == 409
    work.fail_with = WorkError("work-not-ready", "missing sections: Risks")
    with pytest.raises(Refused) as not_ready:
        portal_tasks_panel.approve(ctx, {"spec": "15"})
    assert (not_ready.value.status, not_ready.value.message) == (422, "work-not-ready: missing sections: Risks")


def test_capture_note_and_approve_validate_and_call_the_store(
    tmp_path: Path, portal_tasks_panel: Tasks, work: FakeWork
) -> None:
    ctx = _ctx(tmp_path)
    assert portal_tasks_panel.capture(ctx, {"title": "  A   new\tidea ", "problem": "It hurts."}) == {
        "ok": True,
        "spec": "17",
    }
    assert portal_tasks_panel.note(ctx, {"spec": "12", "text": "line one\nline two"}) == {"ok": True, "spec": "12"}
    assert portal_tasks_panel.approve(ctx, {"spec": "12"}) == {"ok": True, "spec": "12"}
    assert work.calls == [("capture", ("A new idea", "It hurts.")), ("note", ("12", "line one line two")),
                          ("approve", "12")]  # fmt: skip
    for bad in ({"title": "", "problem": "x"}, {"title": "x" * 201, "problem": "x"}, {"title": "x"}):
        with pytest.raises(Refused) as refused:
            portal_tasks_panel.capture(ctx, bad)
        assert refused.value.status == 422


def test_the_routes_serve_the_reads_and_writes_with_roles(
    tmp_path: Path, portal_tasks_panel: Tasks, work: FakeWork
) -> None:
    class Point:
        name = "tasks"

        def load(self) -> Tasks:
            return portal_tasks_panel

    roles = {"op": ["ops"], "lead": ["ops", "leads"]}
    access = Access({"operator": ("ops",), "approver": ("leads",)}, groups_for=lambda token: roles.get(token or "", []))
    app = create_portal(Registry.load(builtins=(), plugins=[Point()]), project=tmp_path, config=PortalConfig(),
                        allowed_hosts=(HOST,), on_behalf_of=True, access=access)  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}")
    operator = {TOKEN_HEADER: "op", EMAIL_HEADER: "op@example.com", "content-type": "application/json"}
    lead = {**operator, TOKEN_HEADER: "lead", EMAIL_HEADER: "lead@example.com"}
    board = client.get("/api/panels/tasks/board", headers=operator).json()
    assert board["can_approve"] is False
    assert client.post("/api/panels/tasks/approve", headers=operator, json={"spec": "12"}).status_code == 403
    refused = client.post("/api/panels/tasks/approve", headers=lead, json={"spec": "12"})
    assert (refused.status_code, refused.json()) == (403, {"error": APP_WRITES})
    assert work.calls == []


def test_a_local_read_only_portal_refuses_every_tasks_write(
    tmp_path: Path, portal_tasks_panel: Tasks, work: FakeWork
) -> None:
    class Point:
        name = "tasks"

        def load(self) -> Tasks:
            return portal_tasks_panel

    app = create_portal(Registry.load(builtins=(), plugins=[Point()]), project=tmp_path, config=PortalConfig(),
                        allowed_hosts=(HOST,), session=Session(TOKEN), read_only=True)  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}")
    assert client.get("/api/panels/tasks/board", headers=JSON).json()["writable"] is False
    for name in ("rank", "capture", "note", "approve"):
        assert client.post(f"/api/panels/tasks/{name}", headers=JSON, json={"spec": "12"}).status_code == 403
    assert work.calls == []


CRAFTED_IDS = ["--help", "-x", "1;2", "12 --json", "../12", "a/b#x", "owner/repo#", "12\n--help"]


@pytest.mark.parametrize("crafted", CRAFTED_IDS)
def test_a_crafted_spec_id_is_refused_before_it_reaches_the_store(
    tmp_path: Path, portal_tasks_panel: Tasks, work: FakeWork, crafted: str
) -> None:
    ctx = _ctx(tmp_path)
    before = list(work.calls)
    for call in (
        lambda: portal_tasks_panel.spec(ctx, {"id": crafted}),
        lambda: portal_tasks_panel.epic(ctx, {"id": crafted}),
        lambda: portal_tasks_panel.note(ctx, {"spec": crafted, "text": "x"}),
        lambda: portal_tasks_panel.approve(ctx, {"spec": crafted}),
        lambda: portal_tasks_panel.rank(ctx, {"spec": crafted, "before": "12", "version": "x"}),
        lambda: portal_tasks_panel.rank(ctx, {"spec": "12", "before": crafted, "version": "x"}),
        lambda: portal_tasks_panel.rank(ctx, {"spec": "12", "after": crafted, "version": "x"}),
    ):
        with pytest.raises(Refused) as caught:
            call()
        assert caught.value.status in {409, 422}
    assert work.calls == before


def test_plain_and_cross_repository_spec_ids_pass(tmp_path: Path, portal_tasks_panel: Tasks) -> None:
    assert portal_tasks_panel.spec(_ctx(tmp_path), {"id": "#12"})["id"] == "12"


class Dated(FakeWork):
    """The same specs with a schedule, which ``broken`` makes fail."""

    nodes = (
        ScheduleNode("10", target="2025-02-28"),
        ScheduleNode("11", start="2025-01-02", end="2025-02-10"),
        ScheduleNode("12", target="2025-02-10"),
    )
    broken = False

    def schedule(self) -> Schedule:
        if self.broken:
            raise WorkError("work-timeout", "launcher exceeded 30s")
        return Schedule(nodes=self.nodes)


def test_the_epic_screen_gives_the_verdict_of_the_portfolio(tmp_path: Path) -> None:
    source: Any = Dated()
    ctx, after = _ctx(tmp_path), date(2025, 3, 3)
    shown = Tasks(source, today=lambda: after).epic(ctx, {"id": "10"})["health"]
    assert shown == Portfolio(source, today=lambda: after).portfolio(ctx, {})["rows"][0]["health"]
    assert shown["reason"] == "1 of 3 specs blocked; the target 2025-02-28 has passed"


def test_a_schedule_that_fails_takes_only_the_verdict_from_the_epic(tmp_path: Path) -> None:
    source: Any = Dated()
    source.broken = True
    members = tuple(replace(m, waiting_on=()) for m in source.epic("10").members)
    calm = replace(source.epic("10"), members=members)
    source.epic = lambda _id: calm
    epic = Tasks(source).epic(_ctx(tmp_path), {"id": "10"})
    assert len(epic["members"]) == 3
    assert (epic["health"]["key"], epic["health"]["reason"]) == (
        "unread", "dates could not be read (work-timeout)",
    )  # fmt: skip


class Unanswered(Dated):
    """A store whose sections fail until ``broken`` is cleared."""

    def __init__(self) -> None:
        super().__init__()
        self.broken, self.reads = True, 0

    def spec(self, spec_id: str) -> SpecDetail:
        self.reads += 1
        found = super().spec(spec_id)
        if not self.broken:
            return found
        return replace(found, bodies={}, unread=dict.fromkeys(("Problem", "Design", "Discoveries"), "work-timeout"))


def _served(tmp_path: Path, panel: Tasks) -> TestClient:
    class Point:
        name = "tasks"

        def load(self) -> Tasks:
            return panel

    app = create_portal(Registry.load(builtins=(), plugins=[Point()]), project=tmp_path, config=PortalConfig(),
                        allowed_hosts=(HOST,), session=Session(TOKEN), cache=ReadCache())  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}", headers=JSON)


def test_a_section_that_could_not_be_read_is_said_and_never_cached(tmp_path: Path) -> None:
    source: Any = Unanswered()
    client = _served(tmp_path, Tasks(source))
    url = "/api/panels/tasks/spec?id=11"
    spec = client.get(url).json()
    assert {s["heading"]: (s["state"], s.get("reason")) for s in spec["sections"]} == {
        "Problem": ("unread", "work-timeout"), "Design": ("unread", "work-timeout"), "Risks": ("absent", None),
    }  # fmt: skip
    assert spec["discoveries_unread"] == "work-timeout"
    source.broken = False
    whole = client.get(url).json()  # the next read asks the source, without a press
    assert (whole["sections"][0]["state"], whole["discoveries_unread"]) == ("filled", "")
    assert client.get(url).json() == whole
    assert source.reads == 2  # and a whole answer is kept


def test_an_epic_whose_schedule_failed_is_not_cached(tmp_path: Path) -> None:
    source: Any = Unanswered()
    client = _served(tmp_path, Tasks(source, today=lambda: date(2025, 3, 3)))
    url = "/api/panels/tasks/epic?id=10"
    assert "passed" not in client.get(url).json()["health"]["reason"]
    source.broken = False
    assert client.get(url).json()["health"]["reason"].endswith("the target 2025-02-28 has passed")


def test_a_refresh_in_the_background_drops_an_answer_it_may_not_keep() -> None:
    cache, key = ReadCache(probe_seconds=0, spawn=lambda job: job()), Key("ana", "tasks", "spec")
    whole = lambda value: value != "partial"  # noqa: E731 - the rule under test
    assert cache.get(key, lambda: "v1", lambda: "old", whole) == ("old", "miss")
    assert cache.get(key, lambda: "v2", lambda: "partial", whole) == ("old", "stale")
    assert cache.get(key, lambda: "v2", lambda: "new", whole) == ("new", "miss")


@pytest.mark.parametrize(
    ("third", "fourth", "said", "found"),
    [
        ({"status": "open"}, {"status": "open"}, 3, (3, False)),
        ({"status": "open"}, {"status": "open"}, 2, (2, False)),  # the source also knows what a human step holds
        ({"status": "dropped"}, {"status": "unverified"}, 3, (1, True)),
        ({"status": "dropped"}, {"status": "open"}, 3, (2, True)),
        ({"status": "unverified"}, {"status": "open"}, 2, (2, True)),
        ({"status": "open", "tasks_unread": "work-timeout"}, {"status": "open"}, 3, (2, True)),
        ({"status": "unmerged"}, {"status": "not-ready"}, 3, (1, True)),
    ],
)
def test_ready_to_start_never_counts_a_member_that_is_dropped_or_not_read(
    tmp_path: Path, third: dict[str, str], fourth: dict[str, str], said: int, found: tuple[int, bool]
) -> None:
    class Ready(FakeWork):
        def epic(self, spec_id: str) -> Epic:
            epic = super().epic(spec_id)
            first = EpicMember("S1", "Board screen", spec="11", status="ready", stage="ready")
            more = tuple(
                EpicMember(f"S{n}", "More", spec=str(10 + n), stage="ready", **extra)  # type: ignore[arg-type]
                for n, extra in ((2, third), (3, fourth))
            )
            return replace(epic, members=(first, *more), progress=Progress(total=3, ready=said))

    progress = Tasks(Ready()).epic(_ctx(tmp_path), {"id": "10"})["progress"]  # type: ignore[arg-type]
    assert (progress["ready"], progress.get("ready_partial", False)) == found
