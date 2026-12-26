"""What reads a panel's summary (Home, navigation, inbox, footer) follows it when nothing was measured."""

from __future__ import annotations

import datetime as dt
import json
import socket
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal import monitoring
from bricksmith.portal.bi.semantic import Refresh, SemanticError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.bi import BI
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.panels.model_monitoring import PANEL as MODELS
from bricksmith.portal.panels.quality import Quality
from bricksmith.portal.panels.stability import PANEL as STABILITY
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness, Point
from tests.unit.portal.test_portal_bi import SEMANTIC, FakeProvider
from tests.unit.portal.test_portal_bi_dashboards import Fake as FakeWorkspace
from tests.unit.portal.test_portal_costs import DAILY, FakeSql
from tests.unit.portal.test_portal_costs_panel import Jobs

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

QUALITY = {
    "dimensions": ["completeness"],
    "ledger": "ledger.json",
    "evidence": [{"id": "c1", "dimension": "completeness", "kind": "check", "ref": "ok"}],
    "deliveries": [{"period": "2026-09", "milestone": "published", "deadline": "2026-10-05"}],
}
#: panel: the state every reader shows, what waits, and the words of the summary.
EXPECTED = {
    "quality": ("ok", 0, "1 deliveries not measured: no milestones file declared"),
    "costs": ("unknown", 0, "money limit not measured: no list price"),
    "bi": ("unknown", 0, "1 could not be read: Costs"),
    "stability": ("unknown", 0, "1 datasets: 0 red, 0 yellow, 1 not judged by a rule"),
    "model-monitoring": ("unknown", 0, "1 model versions: 0 red, 0 yellow, 1 not judged by a rule"),
}


class Provider(FakeProvider):
    """Two models, one with an unreadable history."""

    def history(self, model: str, top: int = 10) -> list[Refresh]:
        if model == "m2":
            msg = "the refresh history could not be read"
            raise SemanticError(msg)
        return super().history(model, top)


class Unjudged:
    """A monitor whose only entity has no rule."""

    def __init__(self, row: dict[str, Any]) -> None:
        self.row = row

    def status(self) -> list[dict[str, Any]]:
        return [self.row]

    def alerts(self, name: str | None = None) -> list[dict[str, Any]]:  # noqa: ARG002
        return []


class ReadersHarness(Harness):
    """Home and the panels whose summary changed, each over a source where nothing was measured."""

    def __init__(self, root: Path) -> None:
        project = root / "demo-project"
        project.mkdir()
        (project / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
        (project / "bricksmith.toml").write_text("[ops.budgets]\nmax_monthly_cost = 30\n", encoding="utf-8")
        (project / "ledger.json").write_text(json.dumps([{"ref": "ok", "status": "pass", "at": "2026-12-05"}]))
        sql = FakeSql([{**r, "currency": None, "cost": "0", "unpriced_dbus": r["dbus"]} for r in DAILY])
        costs = Costs(
            lambda _profile: SimpleNamespace(jobs=Jobs()), sdk=True, runner=lambda _c, _w: sql,
            now=lambda: datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
        )  # fmt: skip
        bi = BI(lambda _ctx: FakeWorkspace(), lambda _ctx, _settings: Provider())
        quality = Quality(today=lambda: dt.date(2026, 12, 5))
        panels = [HOME, quality, costs, bi, STABILITY, MODELS]
        registry = Registry.load(builtins=(), plugins=[Point(p) for p in panels])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        tables = {"quality": QUALITY, "bi": {"semantic": SEMANTIC}, "monitoring": {"scope": "main.mon"}}
        config = PortalConfig(profile="free", warehouse="wh1", refresh_seconds=600, tables=tables)
        self.app = create_portal(
            registry, project=project, config=config, allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session
        )
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


PORTAL_FIXTURE = "readers_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def readers_portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ReadersHarness]:
    ops = {
        "stability": Unjudged({"dataset": "orders", "status": "no_rule"}),
        "model": Unjudged({"model": "churn", "model_version": "1", "monitoring_period": "2026-01", "light": None}),
    }
    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: ops)
    monkeypatch.setattr(monitoring, "build_settings", lambda *_a: None)
    started = ReadersHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def _nav_states(page: Page) -> None:
    """Assert each panel's state word in the navigation, waiting while a summary is still loading."""
    for panel, (state, _, _) in EXPECTED.items():
        word = page.page.locator(f".nav-group a[data-panel='{panel}'] [data-state]")
        expect(word).to_have_attribute("data-state", state)
        expect(word).to_have_text(state)


def test_home_the_navigation_and_the_inbox_follow_the_summaries(page: Page) -> None:
    page.sign_in()
    _nav_states(page)
    for panel, (state, _, text) in EXPECTED.items():
        card = page.page.locator(f"[data-card='{panel}']")
        expect(card).to_contain_text(text, use_inner_text=True)
        expect(card.locator("[data-state]")).to_have_attribute("data-state", state)
        badge = page.page.locator(f".nav-group a[data-panel='{panel}'] .count")
        # BI alone was read in part: its count is not known
        expect(badge).to_have_count(1 if panel == "bi" else 0)
        if panel == "bi":
            expect(badge).to_have_text("?")
    items = page.page.locator("[data-test=queue] li")
    expect(items).to_have_count(1)
    expect(items).to_contain_text("Costs: refresh history could not be read")
    page.shot("home-unmeasured")
    assert page.console == []


@pytest.mark.parametrize("panel", list(EXPECTED))
def test_the_footer_says_the_state_of_the_summary(page: Page, panel: str) -> None:
    page.sign_in(f"#/{panel}")
    state = page.page.locator("[data-test=screen-footer] [data-state]").first
    expect(state).to_have_attribute("data-state", EXPECTED[panel][0])


def test_the_routes_carry_the_same_states(page: Page) -> None:
    page.sign_in()
    _nav_states(page)
    for route in ("/api/panels", "/api/summary"):
        rows = page.page.request.get(page.portal.url + route).json()["panels"]
        found = {r["id"]: (r.get("summary") or r)["state"] for r in rows}
        assert {p: found[p] for p in EXPECTED} == {p: state for p, (state, _, _) in EXPECTED.items()}, route
    inbox = page.page.request.get(page.portal.url + "/api/inbox").json()["items"]
    assert [(i["panel"], i["id"], i["state"]) for i in inbox] == [("bi", "unread:m2", "unknown")]
