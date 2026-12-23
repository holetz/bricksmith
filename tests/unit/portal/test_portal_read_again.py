"""A person's "Read again" reads the source once, past the portal's caches; the periodic refresh uses them."""

# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.cache import ReadCache
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Panel, PortalContext, Summary
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.summaries import Summaries
from tests.unit.portal.test_portal_costs import DAILY, FakeSql
from tests.unit.portal.test_portal_costs_panel import Jobs
from tests.unit.portal.test_portal_registry import Point
from tests.unit.portal.test_portal_summaries import settle

if TYPE_CHECKING:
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

    def text(again: str = "") -> tuple[str, bool]:
        [panel] = _get(client, "/api/panels", again)["panels"]
        return panel["summary"]["text"], panel["summary"].get("pending", False)

    assert text() == ("summary 1", False)
    assert text() == ("summary 1", False)
    assert text("press-1") in {("summary 1", True), ("summary 2", False)}  # the one held, marked, or the new one
    for _ in range(200):
        if text() == ("summary 2", False):
            break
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
