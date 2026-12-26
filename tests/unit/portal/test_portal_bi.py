"""The ``bi`` panel over fake workspace and provider objects: settings, reads, summary, inbox and the refresh write."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path  # noqa: TC003 - used at runtime by the helpers
from typing import Any

import pytest

from bricksmith.app.guards import Refused
from bricksmith.errors import ConfigError
from bricksmith.portal.bi.semantic import AlreadyRunning, Model, Refresh, SemanticError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.bi import BI, PANEL, semantic_provider, settings_of
from bricksmith.portal.registry import BUILTINS, Registry
from tests.unit.portal.test_portal_bi_dashboards import Fake as FakeWorkspace
from tests.unit.portal.test_portal_bi_dashboards import serialized

SEMANTIC = {
    "provider": "powerbi", "workspace_id": "ws", "models": ["m1", "m2"], "tenant_id": "tn", "client_id": "cid",
    "client_secret_env": "BI_TEST_SECRET",
}  # fmt: skip


class FakeProvider:
    name = "fake"

    def __init__(self) -> None:
        self.triggered: list[str] = []
        self.trigger_error: Exception | None = None
        self.histories = {"m1": [Refresh("completed", "t1", "t2")], "m2": [Refresh("failed", "t3", "t4", error="boom")]}

    def models(self) -> list[Model]:
        return [Model("m1", "Sales"), Model("m2", "Costs")]

    def history(self, model: str, top: int = 10) -> list[Refresh]:  # noqa: ARG002
        return self.histories[model]

    def trigger(self, model: str) -> None:
        if self.trigger_error:
            raise self.trigger_error
        self.triggered.append(model)


def context(project: Path, table: dict[str, Any], profile: str | None = "bricksmith-free") -> PortalContext:
    return PortalContext(project, replace(PortalConfig(profile=profile), tables={"bi": table}))


def panel(workspace: FakeWorkspace, provider: FakeProvider) -> BI:
    return BI(lambda _ctx: workspace, lambda _ctx, _settings: provider)


def test_the_panel_keeps_the_contract_and_is_registered() -> None:
    assert check(PANEL) is None
    assert PANEL.section == "bi"
    assert "bricksmith.portal.panels.bi" in BUILTINS
    assert "bi" in [p.id for p in Registry.load(plugins=[]).panels]


def test_availability_names_what_is_missing(tmp_path: Path) -> None:
    assert "nothing declared" in (PANEL.available(context(tmp_path, {})) or "")
    assert "no profile" in (PANEL.available(context(tmp_path, {"dashboards": ["Sales"]}, profile=None)) or "")
    assert PANEL.available(context(tmp_path, {"dashboards": ["Sales"]})) is None
    assert PANEL.available(context(tmp_path, {"semantic": SEMANTIC}, profile=None)) is None
    assert "unknown keys: nope" in (PANEL.available(context(tmp_path, {"nope": 1})) or "")


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"stale_hours": 0}, "stale_hours"),
        ({"dashboards": "Sales"}, "list of non-empty strings"),
        ({"semantic": {**SEMANTIC, "provider": "tableau"}}, "provider must be one of"),
        ({"semantic": {**SEMANTIC, "client_secret_env": None}}, "secret_scope and secret_key"),
        ({"semantic": {**SEMANTIC, "models": []}}, "at least one dataset"),
        ({"semantic": {**SEMANTIC, "extra": 1}}, "unknown keys: extra"),
    ],
)
def test_malformed_settings_are_refused(tmp_path: Path, table: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        settings_of(context(tmp_path, table))


def test_reads_summary_and_inbox_report_stale_data_and_failed_refreshes(tmp_path: Path) -> None:
    workspace, provider = FakeWorkspace(), FakeProvider()
    bi = panel(workspace, provider)
    ctx = context(tmp_path, {"dashboards": ["Sales"], "stale_hours": 24, "semantic": SEMANTIC})
    reads = bi.reads()
    catalog = reads["catalog"](ctx, {})
    assert [d["name"] for d in catalog["dashboards"]] == ["Sales"]
    semantic = reads["semantic"](ctx, {})
    assert {m["id"]: m["state"] for m in semantic["models"]} == {"m1": "fresh", "m2": "failed"}
    json.dumps([catalog, semantic])
    summary = bi.summary(ctx)
    assert summary.state == "attention"
    assert summary.waiting == 2
    assert summary.text == "1 dashboards (1 with stale data), 2 semantic models (1 failed)"
    assert {i.id for i in bi.inbox(ctx)} == {"dashboard:d1", "model:m2"}


def test_a_healthy_project_is_ok_and_an_undeclared_source_has_a_reason(tmp_path: Path) -> None:
    workspace, provider = FakeWorkspace(), FakeProvider()
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    workspace.updated = dict.fromkeys(workspace.updated, now_ms)
    provider.histories["m2"] = [Refresh("running", "t5")]
    bi = panel(workspace, provider)
    ctx = context(tmp_path, {"dashboards": ["Sales"], "semantic": SEMANTIC})
    assert bi.summary(ctx).state == "running"
    provider.histories["m2"] = [Refresh("completed", "t5", "t6")]
    assert bi.summary(ctx).state == "unknown"  # the dashboard also reads a name that could not be resolved
    workspace.dashboards["d1"].serialized_dashboard = serialized("SELECT * FROM main.sales.orders")
    assert bi.summary(ctx).state == "ok"
    only_dashboards = context(tmp_path, {"dashboards": ["Sales"]})
    assert bi.reads()["semantic"](only_dashboards, {})["reason"] == "no [portal.bi.semantic] declared"
    only_models = context(tmp_path, {"semantic": SEMANTIC})
    assert bi.reads()["catalog"](only_models, {})["dashboards"] == []


def test_refresh_triggers_a_declared_model_and_turns_409_into_a_warning(tmp_path: Path) -> None:
    provider = FakeProvider()
    bi = panel(FakeWorkspace(), provider)
    ctx = context(tmp_path, {"semantic": SEMANTIC})
    action = bi.writes()["refresh"]
    assert action.role == "operator"
    assert action.run(ctx, {"model": "m1"}) == {"ok": True, "model": "m1", "accepted": True}
    assert provider.triggered == ["m1"]
    provider.trigger_error = AlreadyRunning("m1")
    warned = action.run(ctx, {"model": "m1"})
    assert warned["ok"] is True
    assert "already running" in warned["warning"]
    provider.trigger_error = SemanticError("the refresh of m1 was refused (403)")
    with pytest.raises(Refused) as raised:
        action.run(ctx, {"model": "m1"})
    assert raised.value.status == 502
    with pytest.raises(Refused) as undeclared:
        action.run(ctx, {"model": "nope"})
    assert undeclared.value.status == 422


def test_the_secret_comes_from_the_environment_and_never_enters_a_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BI_TEST_SECRET", "env-secret-value")
    ctx = context(tmp_path, {"semantic": SEMANTIC})
    provider: Any = semantic_provider(ctx, settings_of(ctx))
    assert provider._secret() == "env-secret-value"  # noqa: SLF001 - the callable the provider calls for a token
    monkeypatch.delenv("BI_TEST_SECRET")
    with pytest.raises(SemanticError, match="client_secret_env names is not set") as raised:
        provider._secret()  # noqa: SLF001
    assert "env-secret-value" not in str(raised.value)


def _unread(provider: FakeProvider, *models: str) -> None:
    """Make the refresh history of ``models`` unreadable."""
    known = provider.histories

    def history(model: str, top: int = 10) -> list[Refresh]:  # noqa: ARG001
        if model in models:
            msg = "the refresh history could not be read"
            raise SemanticError(msg)
        return known[model]

    provider.history = history  # type: ignore[method-assign]


def test_a_model_whose_history_cannot_be_read_is_named_and_not_counted(tmp_path: Path) -> None:
    provider = FakeProvider()
    bi, ctx = panel(FakeWorkspace(), provider), context(tmp_path, {"semantic": SEMANTIC})
    _unread(provider, "m2")
    summary = bi.summary(ctx)
    assert (summary.state, summary.waiting) == ("unknown", 0)
    assert "2 semantic models (0 failed, 1 could not be read: Costs)" in summary.text
    [item] = bi.inbox(ctx)
    assert (item.id, item.state, item.href) == ("unread:m2", "unknown", "#/bi/models")
    assert item.title == "Costs: refresh history could not be read"
    _unread(provider, "m1")  # a failure that is known keeps its state
    known = bi.summary(ctx)
    assert (known.state, known.waiting, known.partial) == ("attention", 1, True)
    assert "(1 failed, 1 could not be read: Sales)" in known.text


def test_a_dashboard_with_an_unread_source_is_not_counted_as_healthy(tmp_path: Path) -> None:
    workspace = FakeWorkspace()
    workspace.updated = {}
    bi, ctx = panel(workspace, FakeProvider()), context(tmp_path, {"dashboards": ["Sales"]})
    summary = bi.summary(ctx)
    assert (summary.state, summary.waiting, summary.partial) == ("unknown", 0, True)
    assert "1 dashboards (0 with stale data, 1 with a source that could not be read)" in summary.text


def test_a_declared_dashboard_that_was_not_found_is_named_and_waits(tmp_path: Path) -> None:
    workspace = FakeWorkspace()
    workspace.updated = dict.fromkeys(workspace.updated, int(datetime.now(UTC).timestamp() * 1000))
    workspace.dashboards["d1"].serialized_dashboard = serialized("SELECT * FROM main.sales.orders")
    bi, ctx = panel(workspace, FakeProvider()), context(tmp_path, {"dashboards": ["Sales", "Harvest"]})
    summary = bi.summary(ctx)
    assert (summary.state, summary.waiting, summary.partial) == ("unknown", 1, False)  # the item itself is known
    assert (
        "1 dashboards (0 with stale data, 1 declared but not found: entry 2 of [portal.bi] dashboards)" in summary.text
    )
    [item] = bi.inbox(ctx)
    assert (item.id, item.state, item.title) == (
        "missing:entry 2 of [portal.bi] dashboards", "unknown",
        "entry 2 of [portal.bi] dashboards: declared but not found",
    )  # fmt: skip
    assert "Harvest" not in json.dumps(bi.reads()["catalog"](ctx, {}))


def test_a_model_the_provider_does_not_name_is_told_by_its_place_and_still_refreshes(tmp_path: Path) -> None:
    provider = FakeProvider()
    provider.models = lambda: [Model("m1", "Sales"), Model("m2", "m2")]  # type: ignore[method-assign]
    bi, ctx = panel(FakeWorkspace(), provider), context(tmp_path, {"semantic": SEMANTIC})
    rows = bi.reads()["semantic"](ctx, {})["models"]
    place = "entry 2 of [portal.bi.semantic] models"
    assert [(r["id"], r["name"]) for r in rows] == [("m1", "Sales"), (place, place)]
    assert bi.writes()["refresh"].run(ctx, {"model": place}) == {"ok": True, "model": place, "accepted": True}
    assert provider.triggered == ["m2"]


def test_dashboards_nobody_could_ask_for_and_a_model_never_refreshed_are_not_ok(tmp_path: Path) -> None:
    provider = FakeProvider()
    provider.histories["m2"] = [Refresh("completed", "t3", "t4")]
    bi = panel(FakeWorkspace(), provider)
    no_profile = context(tmp_path, {"dashboards": ["Sales"], "semantic": SEMANTIC}, profile=None)
    summary = bi.summary(no_profile)
    assert summary.state == "unknown"
    assert "the declared ones not read: no profile: set [portal] profile" in summary.text
    provider.histories["m2"] = []
    summary = bi.summary(context(tmp_path, {"semantic": SEMANTIC}))
    assert summary.state == "unknown"
    assert "1 with no known latest refresh" in summary.text
