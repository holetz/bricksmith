"""The registry: built-ins and entry points, navigation order, and every panel failure kept to its own state."""
# ruff: noqa: ARG002, EM101 - the fakes keep the panel signatures and fail with a fixed message

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.ops.events import RUN_STARTED, RunEvents
from bricksmith.ops.runlog import RunLogSink
from bricksmith.portal.agent_sessions import claude, opencode
from bricksmith.portal.config import PortalConfig, load
from bricksmith.portal.panel import InboxItem, Panel, PortalContext, Summary
from bricksmith.portal.panels.about import PANEL as ABOUT
from bricksmith.portal.registry import BUILTINS, Broken, Registry, Unavailable
from tests.unit.portal.test_portal_sessions_adapters import make_db, write_claude

if TYPE_CHECKING:
    from pathlib import Path

#: The built-ins these tests are about; other panels registered by sibling specs must not change their lists.
ONLY_ABOUT = ("bricksmith.portal.panels.about",)


class Point:
    """A fake entry point."""

    def __init__(self, name: str, value: object) -> None:
        self.name, self.value = name, value

    def load(self) -> object:
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class Waiting(Panel):
    id, title, section, order, source = "queue", "Queue", "work", 10, "fake store"

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("attention", 2, "two wait", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [InboxItem("queue", "b", "Second", since="2026-02"), InboxItem("queue", "a", "First", "critical")]

    def reads(self) -> dict:
        return {"rows": lambda _ctx, query: {"rows": [query.get("q")]}}


class Missing(Panel):
    id, title, section = "warehouse", "Warehouse", "data"

    def available(self, ctx: PortalContext) -> str | None:
        return "no warehouse configured"

    def reads(self) -> dict:
        return {"rows": lambda _ctx, _query: []}


class Failing(Panel):
    id, title, section = "failing", "Failing", "engineering"

    def summary(self, ctx: PortalContext) -> Summary:
        raise RuntimeError("boom")

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        raise RuntimeError("boom")


@pytest.fixture
def portal_registry_ctx(tmp_path: Path) -> PortalContext:
    return PortalContext(tmp_path, cast("Any", None))


def test_the_builtins_hold_the_about_panel_and_it_reports_ok(portal_registry_ctx: PortalContext) -> None:
    assert "bricksmith.portal.panels.about" in BUILTINS
    assert "about" in [p.id for p in Registry.load(plugins=[]).panels]
    registry = Registry.load(builtins=ONLY_ABOUT, plugins=[])
    assert [p.id for p in registry.panels] == ["about"]
    summary = registry.summary(ABOUT, portal_registry_ctx)
    assert summary.state == "ok"
    assert portal_registry_ctx.project.name in summary.text
    assert "no bricksmith.toml" in summary.text
    (portal_registry_ctx.project / "bricksmith.toml").write_text("")
    assert registry.read(ABOUT, "info", portal_registry_ctx, {})["configured"] is True
    assert ABOUT.screen is not None
    assert ABOUT.screen.name == "about.js"


def test_entry_points_load_instances_classes_and_modules_in_navigation_order() -> None:
    module = type("Module", (), {"PANEL": Missing()})
    registry = Registry.load(
        builtins=ONLY_ABOUT, plugins=[Point("queue", Waiting), Point("warehouse", module), Point("f", Failing())]
    )
    assert [p.id for p in registry.panels] == ["queue", "failing", "warehouse", "about"]
    assert registry.get("queue") is not None
    assert registry.get("nothing") is None


def test_load_failures_bad_panels_and_duplicates_become_unknown_placeholders(
    portal_registry_ctx: PortalContext,
) -> None:
    registry = Registry.load(
        builtins=ONLY_ABOUT,
        plugins=[Point("raises", ImportError("no module")), Point("odd", object()), Point("again", ABOUT)],
    )
    broken = {p.id: p for p in registry.panels if isinstance(p, Broken)}
    assert set(broken) == {"raises", "odd", "about-duplicate"}
    assert broken["raises"].available(portal_registry_ctx) == "failed to load: ImportError"
    assert registry.summary(broken["odd"], portal_registry_ctx).state == "unknown"
    assert "already registered" in str(registry.summary(broken["about-duplicate"], portal_registry_ctx).reason)


def test_unavailable_and_failing_panels_answer_unknown_with_the_reason(portal_registry_ctx: PortalContext) -> None:
    registry = Registry.load(builtins=(), plugins=[Point("w", Missing()), Point("f", Failing())])
    missing, failing = registry.get("warehouse"), registry.get("failing")
    assert missing is not None
    assert failing is not None
    assert registry.summary(missing, portal_registry_ctx) == Summary(
        "unknown", reason="no warehouse configured", unset=True
    )
    assert registry.summary(failing, portal_registry_ctx) == Summary(
        "unknown", reason="the summary failed: RuntimeError", unread=True
    )
    with pytest.raises(Unavailable, match="no warehouse"):
        registry.read(missing, "rows", portal_registry_ctx, {})
    with pytest.raises(KeyError):
        registry.read(missing, "other", portal_registry_ctx, {})


def test_the_inbox_names_the_panels_nobody_could_read(portal_registry_ctx: PortalContext) -> None:
    class Asleep(Panel):
        id, title, section = "asleep", "Asleep", "data"

        def inbox(self, ctx: PortalContext) -> list[InboxItem]:
            msg = "the warehouse is asleep"
            raise Unavailable(msg)

    plugins = [Point("q", Waiting()), Point("w", Missing()), Point("f", Failing()), Point("s", Asleep())]
    registry = Registry.load(builtins=(), plugins=[*plugins, Point("raises", ImportError("no module"))])
    found = registry.inbox(portal_registry_ctx)
    assert [i["id"] for i in found["items"]] == ["a", "b"]  # what was read stays
    assert {u["panel"]: u["reason"] for u in found["unread"]} == {
        "failing": "the inbox failed: RuntimeError",
        "asleep": "the warehouse is asleep",
        "raises": "failed to load: ImportError",  # nobody knows what it holds
    }  # and not the panel that is not set up in this project
    broken = registry.get("raises")
    assert broken is not None
    assert registry.summary(broken, portal_registry_ctx).unread


def test_the_aggregate_takes_the_heaviest_state_and_sums_the_waiting(portal_registry_ctx: PortalContext) -> None:
    registry = Registry.load(
        builtins=ONLY_ABOUT, plugins=[Point("q", Waiting()), Point("w", Missing()), Point("f", Failing())]
    )
    aggregate = registry.aggregate(portal_registry_ctx)
    assert aggregate["state"] == "attention"
    assert aggregate["waiting"] == 2
    assert {r["id"]: r["state"] for r in aggregate["panels"]} == {
        "about": "ok", "queue": "attention", "failing": "unknown", "warehouse": "unknown",
    }  # fmt: skip
    assert [i["id"] for i in registry.inbox(portal_registry_ctx)["items"]] == ["a", "b"]
    assert registry.panels_payload(portal_registry_ctx)[0]["summary"]["waiting"] == 2
    assert registry.read(registry.panels[0], "rows", portal_registry_ctx, {"q": "x"}) == {"rows": ["x"]}


def test_enabled_keeps_only_the_named_panels() -> None:
    registry = Registry.load(builtins=ONLY_ABOUT, plugins=[Point("q", Waiting())], enabled=["queue"])
    assert [p.id for p in registry.panels] == ["queue"]


def test_a_multi_line_statement_error_becomes_one_short_reason_and_the_log_keeps_its_frames(
    portal_registry_ctx: PortalContext, caplog: pytest.LogCaptureFixture
) -> None:
    class Raw(Failing):
        def summary(self, ctx: PortalContext) -> Summary:
            message = "[TABLE_OR_VIEW_NOT_FOUND] The table or view `a`.`b`.`c` cannot be found.\n== SQL ==\nSELECT 1"
            raise RuntimeError(message)

    registry = Registry.load(builtins=(), plugins=[Point("f", Raw())])
    failing = registry.get("failing")
    assert failing is not None
    with caplog.at_level("WARNING"):
        reason = registry.summary(failing, portal_registry_ctx).reason
    assert reason.startswith("the summary failed: table or view not found; ")
    assert "\n" not in reason
    assert "RuntimeError" in caplog.text
    assert "in summary" in caplog.text
    assert "SELECT 1" not in caplog.text


@pytest.mark.parametrize(
    ("panels", "state", "set_up", "waiting"),
    [
        (["ok", "missing"], "ok", 1, 0),
        (["missing"], "unknown", 0, 0),
        ([], "unknown", 0, 0),
        (["ok", "failing"], "unknown", 2, 0),
        (["missing", "failing"], "unknown", 1, 0),
        (["missing", "waiting"], "attention", 1, 2),
    ],
)
def test_a_panel_that_is_not_set_up_does_not_change_the_state(
    portal_registry_ctx: PortalContext, panels: list[str], state: str, set_up: int, waiting: int
) -> None:
    class Fine(Panel):
        id, title, section = "fine", "Fine", "data"

    known = {"ok": Fine(), "missing": Missing(), "failing": Failing(), "waiting": Waiting()}
    registry = Registry.load(builtins=ONLY_ABOUT, plugins=[Point(name, known[name]) for name in panels])
    found = registry.aggregate(portal_registry_ctx)
    assert (found["state"], found["set_up"], found["waiting"]) == (state, set_up, waiting)
    assert [r["id"] for r in found["panels"] if r["unset"]] == ["warehouse"] * ("missing" in panels)


WRONG = [
    ("stability", {"monitoring": {"scope": "main.mon", "oops": 1}}),
    ("model-monitoring", {"monitoring": {"scope": "main.mon", "serving": "yes"}}),
    ("stability", {"monitoring": {"scope": 5}}),
    ("stability", {"monitoring": {"scope": ["main.mon"]}}),
    ("model-monitoring", {"monitoring": {"scope": ""}}),
    ("models", {"models": {"scopes": ["orchard"]}}),
    ("bi", {"bi": {"oops": 1}}),
    ("quality", {"quality": {"oops": 1}}),
]


@pytest.mark.parametrize(("panel_id", "tables"), WRONG)
def test_a_panel_set_up_wrongly_is_not_known_and_never_not_set_up(
    tmp_path: Path, panel_id: str, tables: dict[str, Any]
) -> None:
    registry = Registry.load(plugins=[], enabled=[panel_id])
    [panel] = registry.panels
    bare = PortalConfig(profile="free", warehouse="wh1")
    summary = registry.summary(panel, PortalContext(tmp_path, bare))
    assert (summary.state, summary.unset, summary.unread) == ("unknown", True, False)
    ctx = PortalContext(tmp_path, PortalConfig(profile="free", warehouse="wh1", tables=tables))
    summary = registry.summary(panel, ctx)
    assert (summary.state, summary.unset, summary.unread) == ("unknown", False, True)
    assert summary.reason
    assert registry.inbox(ctx)["unread"] == [{"panel": panel_id, "title": panel.title, "reason": summary.reason}]


PROFILE, WAREHOUSE = 'profile = "free"', 'warehouse = "wh1"'
MONITORING = '[portal.monitoring]\nscope = "main.mon"'
QUALITY = '[portal.quality]\ndimensions = ["volume"]'
#: One wrong value per line of ``bricksmith.toml``; no panel here has every other setting it needs.
HIDDEN = [
    ("stability", "", "[portal.monitoring]\nscope = 5"),
    ("model-monitoring", "", '[portal.monitoring]\nscope = ""'),
    ("stability", PROFILE, '[portal.monitoring]\nscope = ["main.mon"]'),
    ("stability", PROFILE, '[portal.monitoring]\nscope = "a.b.c"'),
    ("stability", PROFILE, f"{MONITORING}\nstability_prefix = 5"),
    ("model-monitoring", PROFILE, f"{MONITORING}\nmodel_prefix = 'a b'"),
    ("model-monitoring", PROFILE, f"{MONITORING}\nserving = 'yes'"),
    ("stability", PROFILE, f"{MONITORING}\nsettings_table = 'limits'"),
    ("stability", PROFILE, f"{MONITORING}\njob = 5"),
    ("stability", f"{PROFILE}\n{WAREHOUSE}", "[portal.monitoring]\nserving = 1"),
    ("stability", 'profile = "nope"', MONITORING),
    ("costs", 'profile = "nope"', ""),
    ("costs", "", "[ops.budgets]\nmax_monthly_cost = -1"),
    ("costs", PROFILE, "[ops.budgets]\nmax_monthly_dbus = 'x'"),
    ("genie", "", "[portal.genie]\nlimit = 0"),
    ("genie", PROFILE, "[portal.genie]\ntriage_path = 5"),
    ("genie", PROFILE, "[portal.genie]\ntriage_path = '.'"),
    ("genie", PROFILE, "[portal.genie]\nprovider = 5"),
    ("genie", PROFILE, "[portal.genie]\nprovider = 'nope'"),
    ("genie", 'profile = "nope"', ""),
    ("models", PROFILE, "[portal.models]\nscopes = ['orchard. ']"),
    ("models", "", "[portal.models]\nscopes = []"),
    ("bi", "", "[portal.bi]\nsemantic = {}"),
    ("bi", PROFILE, "[portal.bi]\ndashboards = ['d']\nstale_hours = nan"),
    ("bi", "", "[portal.bi]\nstale_hours = inf"),
    ("sessions", "", "[portal.sessions]\nclaude_home = ''"),
    ("sessions", "", "[portal.sessions]\nclaude_home = 'bricksmith.toml'"),
    ("sessions", "", "[portal.sessions]\nopencode_db = false"),
    ("sessions", "", "[portal.sessions]\nopencode_db = '.'"),
    ("sessions", "", "[portal.sessions]\nopencode_url = 'javascript:x'"),
    ("quality", "", f"{QUALITY}\nledger = '../ledger.json'"),
    ("quality", "", f"{QUALITY}\nrevisions = '/revisions.json'"),
    ("quality", "", f"{QUALITY}\nmilestones = '../milestones.json'"),
    ("quality", "", f"{QUALITY}\nmilestones = '.'"),
]


@pytest.mark.parametrize(("panel_id", "portal", "tables"), HIDDEN)
def test_a_wrong_setting_is_not_known_whatever_else_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, panel_id: str, portal: str, tables: str
) -> None:
    profiles = tmp_path / "databrickscfg"
    profiles.write_text("[free]\nhost = http://127.0.0.1:9\ntoken = x\nretry_timeout_seconds = 1\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(profiles))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "bricksmith.toml").write_text(f"[portal]\n{portal}\n{tables}\n", encoding="utf-8")
    ctx = PortalContext(tmp_path, load(tmp_path))
    registry = Registry.load(plugins=[], enabled=[panel_id])
    [panel] = registry.panels
    summary = registry.summary(panel, ctx)
    assert (summary.state, summary.unset, summary.unread) == ("unknown", False, True)
    assert not summary.reason.startswith("no ")
    assert registry.inbox(ctx)["unread"] == [{"panel": panel_id, "title": panel.title, "reason": summary.reason}]


def test_a_monitoring_table_without_a_scope_is_not_set_up(tmp_path: Path) -> None:
    registry = Registry.load(plugins=[], enabled=["stability"])
    [panel] = registry.panels
    for tables in ({}, {"monitoring": {}}, {"monitoring": {"serving": True}}):
        for warehouse, why in ((None, "no warehouse"), ("wh1", "no scope")):
            config = PortalConfig(profile="free", warehouse=warehouse, tables=tables)
            summary = registry.summary(panel, PortalContext(tmp_path, config))
            assert (summary.unset, summary.unread) == (True, False)
            assert summary.reason.startswith(why)


@pytest.fixture
def bare_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PortalContext:
    """A project with nothing configured, on a machine whose agent stores hold only another project's sessions."""
    project, other, home, db = (tmp_path / name for name in ("orchard", "bakery", "home", "opencode.db"))
    project.mkdir()
    write_claude(home, other, "c1")
    make_db(db, [("o1", None, str(other), "Another project", 1.5, 1, 1, 0, 0, 0, 1_700_000_000_000, None)])
    monkeypatch.setattr(claude, "DEFAULT_HOME", home)
    monkeypatch.setattr(opencode, "DEFAULT_DB", db)
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    return PortalContext(project, PortalConfig())


def test_a_project_with_nothing_configured_has_nothing_set_up_with_the_default_panels(
    bare_project: PortalContext,
) -> None:
    registry = Registry.load()
    assert len(registry.panels) >= len(BUILTINS)
    found = registry.aggregate(bare_project)
    assert (found["state"], found["set_up"], found["waiting"]) == ("unknown", 0, 0)
    rows = {row["id"]: row for row in found["panels"]}
    assert {i for i, row in rows.items() if not row["unset"]} == {"home", "about", "help", "settings", "states"}
    assert (rows["runs"]["text"], rows["sessions"]["text"]) == ("no run yet", "no session yet")
    assert not any(row["unread"] or row["partial"] for row in found["panels"])
    assert registry.inbox(bare_project) == {"items": [], "unread": []}


@pytest.mark.parametrize("url", ["ftp://orchard:hunter2@127.0.0.1:4096", ["http://orchard:hunter2@127.0.0.1:4096"]])
def test_the_reason_of_a_wrong_opencode_address_never_repeats_it(bare_project: PortalContext, url: object) -> None:
    config = PortalConfig(tables={"sessions": {"opencode_url": url}})
    ctx = PortalContext(bare_project.project, config)
    registry = Registry.load()
    rows = {row["id"]: row for row in registry.aggregate(ctx)["panels"]}
    inbox = registry.inbox(ctx)
    panel = registry.get("sessions")
    assert panel is not None
    reason = panel.available(ctx)
    assert reason is not None
    assert "opencode_url" in reason
    assert "http:// or https://" in reason
    assert [u["panel"] for u in inbox["unread"]] == ["sessions"]
    assert "hunter2" not in f"{rows['sessions']} {inbox} {reason}"


@pytest.mark.parametrize("broken", ["runs", "sessions"])
def test_a_store_that_could_not_be_read_is_not_known_in_a_project_with_nothing_configured(
    bare_project: PortalContext, broken: str
) -> None:
    if broken == "runs":
        log = RunLogSink.for_project(bare_project.project).path
        log.parent.mkdir(parents=True)
        log.write_text("not an event\n", encoding="utf-8")
    else:
        opencode.DEFAULT_DB.write_text("not a database", encoding="utf-8")
    found = Registry.load().aggregate(bare_project)
    assert (found["state"], found["set_up"]) == ("unknown", 1)
    [row] = [row for row in found["panels"] if row["id"] == broken]
    assert (row["state"], row["unset"]) == ("unknown", False)
    assert "could not be read" in row["text"]


@pytest.mark.parametrize("found_in", ["runs", "sessions"])
def test_the_first_run_or_session_of_the_project_makes_its_panel_count(
    bare_project: PortalContext, found_in: str
) -> None:
    if found_in == "runs":
        RunEvents(RunLogSink.for_project(bare_project.project), "fp", run_id="r1").emit(RUN_STARTED)
    else:
        write_claude(claude.DEFAULT_HOME, bare_project.project.resolve(), "mine")
    found = Registry.load().aggregate(bare_project)
    assert found["set_up"] == 1
    assert [row["id"] for row in found["panels"] if row["id"] in ("runs", "sessions") and not row["unset"]] == [
        found_in
    ]
