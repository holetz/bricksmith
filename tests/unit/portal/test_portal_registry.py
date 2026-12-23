"""The registry: built-ins and entry points, navigation order, and every panel failure kept to its own state."""
# ruff: noqa: ARG002, EM101 - the fakes keep the panel signatures and fail with a fixed message

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.portal.panel import InboxItem, Panel, PortalContext, Summary
from bricksmith.portal.panels.about import PANEL as ABOUT
from bricksmith.portal.registry import BUILTINS, Broken, Registry, Unavailable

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
    assert "failed to load: ImportError: no module" in str(broken["raises"].available(portal_registry_ctx))
    assert registry.summary(broken["odd"], portal_registry_ctx).state == "unknown"
    assert "already registered" in str(registry.summary(broken["about-duplicate"], portal_registry_ctx).reason)


def test_unavailable_and_failing_panels_answer_unknown_with_the_reason(portal_registry_ctx: PortalContext) -> None:
    registry = Registry.load(builtins=(), plugins=[Point("w", Missing()), Point("f", Failing())])
    missing, failing = registry.get("warehouse"), registry.get("failing")
    assert missing is not None
    assert failing is not None
    assert registry.summary(missing, portal_registry_ctx) == Summary("unknown", reason="no warehouse configured")
    assert registry.summary(failing, portal_registry_ctx) == Summary(
        "unknown", reason="the summary failed: RuntimeError: boom", unread=True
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
        "failing": "the inbox failed: RuntimeError: boom",
        "asleep": "the warehouse is asleep",
        "raises": "failed to load: ImportError: no module",  # nobody knows what it holds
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


def test_a_multi_line_statement_error_becomes_one_short_reason_and_the_detail_stays_in_the_log(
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
    assert reason.startswith("the summary failed: table or view not found: a.b.c; ")
    assert "\n" not in reason
    assert "== SQL ==" in caplog.text
