"""A person's "Read again" reads the source once, past the portal's caches; the periodic refresh uses them."""

# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.cache import ReadCache
from bricksmith.portal import monitoring
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Action, Panel, PortalContext, Summary
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.summaries import Summaries
from bricksmith.portal.work.cli import QuenchingCliSource
from tests.unit.portal.test_portal_costs import DAILY, FakeSql
from tests.unit.portal.test_portal_costs_panel import Jobs
from tests.unit.portal.test_portal_registry import Point
from tests.unit.portal.test_portal_summaries import HANG, settle

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

TOKEN = "r" * 40
HOST = "127.0.0.1:9000"


class Counting(Panel):
    """A panel with no cache version that counts how often each read and its summary run."""

    title, section, source = "Counting", "engineering", "fake"

    def __init__(self, panel_id: str = "count") -> None:
        self.id = panel_id
        self.calls: dict[str, int] = {"rows": 0, "more": 0, "summary": 0}

    def _count(self, name: str) -> int:
        self.calls[name] += 1
        return self.calls[name]

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("ok", text=f"summary {self._count('summary')}")

    def reads(self) -> dict[str, Any]:
        return {name: lambda _ctx, _query, name=name: {"n": self._count(name)} for name in ("rows", "more")}


def _client(tmp_path: Path, *panels: Panel, **config: Any) -> TestClient:  # noqa: ANN401
    app = create_portal(
        Registry.load(builtins=(), plugins=[Point(p.id, p) for p in panels]),
        project=tmp_path, config=PortalConfig(**config), allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana@example.com"), cache=ReadCache(),
    )  # fmt: skip
    summaries = cast("Any", app).state.portal.summaries
    summaries.wait_for = settle(0)
    # A fixed clock: on the real one a cache bucket may end between two requests and add a background refresh.
    summaries._clock = summaries.cache._clock = lambda: 0.0  # noqa: SLF001
    return TestClient(app, base_url=f"http://{HOST}")


def _get(client: TestClient, path: str, again: str = "") -> Any:  # noqa: ANN401
    headers = {"authorization": f"Bearer {TOKEN}", **({"x-read-again": again} if again else {})}
    reply = client.get(path, headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()


def _refreshes(client: TestClient) -> Callable[[], None]:
    """Keep each background refresh of a summary from now on; return what waits for every one of them to end.

    With the wait of `_client`, a request answers after its summaries' jobs, so each refresh is spawned by then.
    """
    running: list[threading.Thread] = []

    def spawn(job: Callable[[], None]) -> None:
        running.append(threading.Thread(target=job, daemon=True))
        running[-1].start()

    cast("Any", client.app).state.portal.summaries.cache._spawn = spawn  # noqa: SLF001

    def ended() -> None:
        for thread in running:
            thread.join(HANG)
            assert not thread.is_alive()

    return ended


def test_read_again_bypasses_the_cache_once_and_the_periodic_refresh_does_not(tmp_path: Path) -> None:
    client = _client(tmp_path, Counting())
    rows = "/api/panels/count/rows"
    assert [_get(client, rows)["n"] for _ in range(2)] == [1, 1]
    assert _get(client, rows, "press-1")["n"] == 2
    assert _get(client, rows)["n"] == 2  # the next refresh finds what the press read
    assert _get(client, rows, "press-1")["n"] == 2  # one press, one read
    assert _get(client, rows, "press-2")["n"] == 3


def test_read_again_covers_every_read_of_that_panel_and_no_other_panel(tmp_path: Path) -> None:
    client = _client(tmp_path, Counting(), Counting("other"))
    for path in ("count/rows", "count/more", "other/rows"):
        _get(client, f"/api/panels/{path}")
    assert _get(client, "/api/panels/count/rows", "press-1")["n"] == 2
    assert _get(client, "/api/panels/count/more", "press-1")["n"] == 2
    assert _get(client, "/api/panels/count/rows", "press-1")["n"] == 2  # its sibling did not drop it again
    assert _get(client, "/api/panels/other/rows")["n"] == 1


def test_read_again_goes_past_the_costs_panels_own_cache(tmp_path: Path) -> None:
    sql = FakeSql(DAILY)
    costs = Costs(lambda _profile: SimpleNamespace(jobs=Jobs()), sdk=True, runner=lambda _c, _w: sql)
    client = _client(tmp_path, costs, profile="free", warehouse="wh1")
    path = "/api/panels/costs/overview?days=30"
    _get(client, path)
    before = len(sql.calls)
    assert _get(client, path, "press-1")["cached"] is False
    asked = len(sql.calls)
    assert asked > before
    _get(client, path)
    assert len(sql.calls) == asked


def test_read_again_computes_the_summaries_again(tmp_path: Path) -> None:
    client = _client(tmp_path, Counting())
    refreshed = _refreshes(client)

    def text(again: str = "") -> tuple[str, bool]:
        [panel] = _get(client, "/api/panels", again)["panels"]
        return panel["summary"]["text"], panel["summary"].get("pending", False)

    assert text() == ("summary 1", False)
    assert text() == ("summary 1", False)
    assert text("press-1") in {("summary 1", True), ("summary 2", False)}  # the one held, marked, or the new one
    refreshed()
    assert text() == ("summary 2", False)


def test_a_summary_held_from_before_the_press_is_pending_until_the_new_one_lands() -> None:
    held: list[Any] = []
    summaries = Summaries(Registry([Counting()]), clock=lambda: 0.0, spawn=lambda job: job())
    ctx = PortalContext(cast("Any", None), cast("Any", None), identity="ana")
    assert "pending" not in summaries.collect(ctx, 0)["count"]
    summaries.renew("ana")
    summaries.cache._spawn = held.append  # noqa: SLF001 - the background refresh waits for the test
    waiting = summaries.collect(ctx, 0)["count"]
    assert (waiting["text"], waiting["pending"]) == ("summary 1", True)
    held[0]()
    found = summaries.collect(ctx, 0)["count"]
    assert (found["text"], "pending" in found) == ("summary 2", False)


@pytest.mark.parametrize("mark", ["x" * 500, " "])
def test_an_odd_id_is_harmless(tmp_path: Path, mark: str) -> None:
    client = _client(tmp_path, Counting())
    assert _get(client, "/api/panels/count/rows", mark)["n"] == 1
    assert _get(client, "/api/panels/count/rows", mark)["n"] == 1


class Launcher(QuenchingCliSource):
    """The launcher source over fixed answers, on a clock that never moves, so its own cache never expires."""

    def __init__(self, root: Path) -> None:
        super().__init__(root, launcher=["cq"], clock=lambda: 0.0)
        self.ran: list[str] = []

    def _store_ref(self) -> str | None:
        return "sha"

    def _run(self, args: Any, stdin: str | None = None) -> tuple[int, Any]:  # noqa: ANN401
        self.ran.append(" ".join(args[:2]))
        return 0, {"schema": "management/v1", "version": "1.0", "ok": True, "specs": []}


def set_apart(ran: list[str]) -> list[str]:
    """Leave out who runs the portal: that cannot change while the process lives, so it is asked once."""
    return [verb for verb in ran if verb != "roles --json"]


def test_who_runs_the_portal_is_asked_once_whatever_is_pressed(tmp_path: Path) -> None:
    source = Launcher(tmp_path)
    client = _client(tmp_path, Tasks(source))
    for again in ("", "press-1", "press-2"):
        _get(client, "/api/panels/tasks/board", again)
    assert source.ran.count("roles --json") == 1
    assert source.ran.count("rank --json") >= 3


@pytest.mark.parametrize(
    ("panel", "path"),
    [
        (Tasks, "/api/panels/tasks/board"),
        (Portfolio, "/api/panels/portfolio/portfolio"),
        (Tasks, "/api/inbox"),
        (Tasks, "/api/panels"),
    ],
)
def test_read_again_goes_past_the_cache_of_the_spec_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, panel: type[Tasks | Portfolio], path: str
) -> None:
    monkeypatch.setattr(f"{panel.__module__}._store_sha", lambda _project: "sha")
    source = Launcher(tmp_path)
    client = _client(tmp_path, panel(source))
    refreshed = _refreshes(client)

    def ran(again: str = "") -> list[str]:
        """What the launcher ran for one request, the summaries' background refresh included."""
        before = len(source.ran)
        _get(client, path, again)
        refreshed()
        return sorted(set_apart(source.ran[before:]))

    first = ran()
    assert "rank --json" in first
    assert ran() == []  # the periodic refresh stays on the cache
    assert ran("press-1") == first, source.ran  # one whole reading
    assert ran("press-1") == [], source.ran  # one press, one read


class Orchard(Launcher):
    """The launcher over one epic with one member and one delivery."""

    def _run(self, args: Any, stdin: str | None = None) -> tuple[int, Any]:  # noqa: ANN401
        code, found = super()._run(args, stdin)
        rows = [
            {"id": 1, "title": "Plant the grove", "phase": "plans", "level": "epic"},
            {"id": 2, "title": "Graft the pears", "phase": "archive", "outcome": "done", "date": "2026-01-02"},
        ]
        members = [{"label": "S1", "title": "Graft the pears", "spec": 2, "status": "unread"}]
        more = {
            "list": {"specs": rows},
            "status": {"id": 1, "title": "Plant the grove", "composition": {"items": members}},
            "activity": {"events": [{"id": "e", "at": "2026-01-05T10:00:00Z", "kind": "archive", "spec": 2}]},
        }
        return code, {**found, **more.get(args[0], {})}


@pytest.mark.parametrize(
    ("panel", "paths", "asked"),
    [
        (Portfolio, ("portfolio/portfolio", "portfolio/deliveries"), {"activity", "list", "status", "rank"}),
        (Tasks, ("tasks/epic?id=1", "tasks/board?epic=1"), {"status", "list", "rank"}),
    ],
)
def test_one_press_reaches_the_deliveries_and_the_member_states_once(
    tmp_path: Path, panel: type[Tasks | Portfolio], paths: tuple[str, ...], asked: set[str]
) -> None:
    source = Orchard(tmp_path)
    client = _client(tmp_path, panel(source))

    def read(again: str = "") -> list[str]:
        """What the launcher ran for the reads of one screen."""
        before = len(source.ran)
        for path in paths:
            _get(client, f"/api/panels/{path}", again)
        return sorted(set_apart(source.ran[before:]))

    first = read()
    assert asked <= {ran.split()[0] for ran in first}
    assert read() == []  # the periodic refresh runs nothing while the answers are fresh
    assert read("press-1") == first  # every one of them again, each once for the whole screen
    assert read("press-1") == []
    assert read() == []


class Stubborn(Counting):
    """A panel that cannot drop what it keeps."""

    def renew(self, ctx: PortalContext) -> None:
        msg = "no"
        raise RuntimeError(msg)


def test_a_panel_that_cannot_drop_what_it_keeps_does_not_break_the_press(tmp_path: Path) -> None:
    client = _client(tmp_path, Stubborn(), Counting("other"))
    assert _get(client, "/api/panels/count/rows")["n"] == 1
    assert _get(client, "/api/panels/count/rows", "press-1")["n"] == 2
    assert len(_get(client, "/api/panels", "press-1")["panels"]) == 2


class Keeper(Counting):
    """A panel that counts how often it is told to drop what it keeps."""

    def __init__(self, panel_id: str = "keeper") -> None:
        super().__init__(panel_id)
        self.renewed = 0

    def renew(self, ctx: PortalContext) -> None:
        self.renewed += 1


def test_a_press_renews_a_panel_once_whatever_it_reads(tmp_path: Path) -> None:
    keeper, other = Keeper(), Keeper("other")
    client = _client(tmp_path, keeper, other)
    reads = ("/api/panels", "/api/panels/keeper/rows", "/api/inbox", "/api/panels/keeper/more")
    for path in reads:
        _get(client, path)
    assert (keeper.renewed, other.renewed) == (0, 0)
    for path in reads:
        _get(client, path, "press-1")
    assert (keeper.renewed, other.renewed) == (1, 1)
    for path in reversed(reads):
        _get(client, path, "press-2")
    assert (keeper.renewed, other.renewed) == (2, 2)


@pytest.mark.parametrize("elsewhere", ["/api/inbox", "/api/panels"])  # what the shell reads on every screen
def test_a_press_on_another_screen_drops_only_the_callers_monitoring_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, elsewhere: str
) -> None:
    """Two people use the monitoring screens; one presses elsewhere and only their reads are computed again."""
    reads: list[str] = []

    class Monitor:
        def __init__(self, kind: str) -> None:
            self.kind = kind

        def status(self) -> list[dict[str, Any]]:
            reads.append(self.kind)
            return []

        def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
            return []

    monitors = {kind: Monitor(kind) for kind in ("stability", "model")}
    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: monitors)
    registry = Registry.load(enabled=["count", "stability", "model-monitoring"], plugins=[Point("count", Counting())])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(warehouse="wh1", tables={"monitoring": {"scope": "main.mon"}}),
        allowed_hosts=(HOST,), session=Session(TOKEN), on_behalf_of=True, access=Access(),
    )  # fmt: skip
    cast("Any", app).state.portal.summaries.wait_for = settle(0)
    client = TestClient(app, base_url=f"http://{HOST}")

    def get(who: str, path: str, again: str = "") -> Any:  # noqa: ANN401
        headers = {"x-forwarded-email": f"{who}@example.com", "x-forwarded-access-token": f"tok-{who}",
                   "authorization": f"Bearer {TOKEN}", **({"x-read-again": again} if again else {})}  # fmt: skip
        reply = client.get(path, headers=headers)
        assert reply.status_code == 200, reply.text
        return reply

    paths = ("/api/monitoring/stability/status", "/api/monitoring/model/status", "/api/monitoring/overview")

    def served(who: str) -> list[str]:
        return [get(who, path).headers["x-cache"] for path in paths]

    for who in ("ana", "bo"):
        assert served(who) == ["miss"] * 3
    assert served("ana") == ["hit"] * 3
    get("ana", elsewhere, "press-1")
    assert served("ana") == ["miss"] * 3
    assert served("bo") == ["hit"] * 3
    get("ana", elsewhere, "press-1")  # the same press drops nothing twice
    assert served("ana") == ["hit"] * 3
    # a press whose monitoring read arrives first: the portal's own read of that press throws nothing away
    assert get("ana", paths[0], "press-2").headers["x-cache"] == "miss"
    get("ana", elsewhere, "press-2")
    assert get("ana", paths[0]).headers["x-cache"] == "hit"


class Slow(Panel):
    """A panel whose read and summary take the value and then wait, while ``hold`` says so, to answer it."""

    id, title, section, source = "slow", "Slow", "engineering", "fake"

    def __init__(self) -> None:
        self.value, self.asked, self.hold = "old", 0, True
        self.taken, self.release = threading.Event(), threading.Event()

    def _answer(self) -> str:
        self.asked += 1
        value = self.value
        if self.hold:
            self.taken.set()
            assert self.release.wait(HANG)
        return value

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("ok", text=self._answer())

    def reads(self) -> dict[str, Any]:
        return {"rows": lambda _ctx, _query: {"value": self._answer()}}

    def writes(self) -> dict[str, Action]:
        def save(_ctx: PortalContext, body: Any) -> dict[str, Any]:  # noqa: ANN401 - the JSON body
            self.value = body["value"]
            return {"ok": True}

        return {"save": Action(save)}


def _save(client: TestClient, value: str) -> None:
    headers = {"authorization": f"Bearer {TOKEN}", "content-type": "application/json"}
    assert client.post("/api/panels/slow/save", headers=headers, json={"value": value}).status_code == 200


@pytest.mark.parametrize("asks", ["press", "write"])
def test_a_panel_read_in_flight_is_not_what_the_next_read_gets(tmp_path: Path, asks: str) -> None:
    slow = Slow()
    client, rows = _client(tmp_path, slow), "/api/panels/slow/rows"
    before: list[Any] = []
    reader = threading.Thread(target=lambda: before.append(_get(client, rows)), daemon=True)
    reader.start()
    assert slow.taken.wait(HANG)
    slow.hold = False
    if asks == "press":
        slow.value = "new"
    else:
        _save(client, "new")
    assert _get(client, rows, "press-1" if asks == "press" else "") == {"value": "new"}
    slow.release.set()
    reader.join(HANG)
    assert before == [{"value": "old"}]
    assert _get(client, rows) == {"value": "new"}
    assert slow.asked == 2


def test_a_summary_in_flight_at_a_write_is_not_kept() -> None:
    slow = Slow()
    jobs: list[threading.Thread] = []

    def spawn(job: Callable[[], None]) -> None:
        jobs.append(threading.Thread(target=job, daemon=True))
        jobs[-1].start()

    summaries = Summaries(Registry([slow]), clock=lambda: 0.0, spawn=spawn, wait_for=settle(1))
    ctx = PortalContext(cast("Any", None), cast("Any", None), identity="ana")
    assert summaries.collect(ctx, 0)["slow"]["pending"]
    assert slow.taken.wait(HANG)
    slow.hold, slow.value = False, "new"
    summaries.forget("slow")
    summaries.wait_for = settle(0)
    assert summaries.collect(ctx, 0)["slow"]["text"] == "new"
    slow.release.set()
    for job in jobs:
        job.join(HANG)
    found = summaries.collect(ctx, 0)["slow"]
    assert (found["text"], "pending" in found, slow.asked) == ("new", False, 2)


def test_a_summary_in_flight_at_a_press_is_never_shown_as_new() -> None:
    slow = Slow()
    jobs: list[threading.Thread] = []

    def spawn(job: Callable[[], None]) -> None:
        jobs.append(threading.Thread(target=job, daemon=True))
        jobs[-1].start()

    def ended() -> None:
        for job in jobs:
            job.join(HANG)

    summaries = Summaries(Registry([slow]), clock=lambda: 0.0, spawn=spawn, wait_for=settle(1))
    summaries.cache._spawn = spawn  # noqa: SLF001 - its refreshes are waited for too
    ctx = PortalContext(cast("Any", None), cast("Any", None), identity="ana")
    summaries.collect(ctx, 0)
    assert slow.taken.wait(HANG)
    slow.hold, slow.value = False, "new"
    summaries.renew("ana")
    slow.release.set()
    ended()
    summaries.wait_for = settle(0)
    found = summaries.collect(ctx, 0)["slow"]
    assert (found["text"], found.get("pending", False)) in {("old", True), ("new", False)}
    ended()
    found = summaries.collect(ctx, 0)["slow"]
    assert (found["text"], "pending" in found) == ("new", False)
