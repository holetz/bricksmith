"""The ``genie`` panel over a fake Genie API, a fake work source and a fake provider."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path  # noqa: TC003 - used at runtime by the helpers
from typing import Any

import pytest

from bricksmith.app.guards import Refused
from bricksmith.errors import ConfigError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.genie.models import Conversation, Message, Space
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.genie import PANEL, Genie
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.work import WorkError
from bricksmith.portal.work.models import WriteResult


class FakeApi:
    def spaces(self) -> list[Space]:
        return [Space("s1", "Sales", "Revenue", ("c.s.orders",))]

    def conversations(self, space: str, limit: int) -> list[Conversation]:  # noqa: ARG002
        return [Conversation("c1", "Q1", "1")][:limit]

    def messages(self, space: str, conversation: str) -> list[Message]:  # noqa: ARG002
        return [
            Message("m1", "revenue?", "5", "select 5", "COMPLETED"),
            Message("m2", "margin?", status="FAILED", error="boom", rating="negative"),
            Message("m3", "units?", "9", rating="negative"),
        ]


class FakeWork:
    def __init__(self, error: Exception | None = None) -> None:
        self.captured: list[tuple[str, str]] = []
        self.error = error

    def capture(self, title: str, problem: str) -> WriteResult:
        if self.error:
            raise self.error
        self.captured.append((title, problem))
        return WriteResult(ok=True, spec_id="321")


def context(tmp_path: Path, **table: object) -> PortalContext:
    config = replace(
        PortalConfig(profile="free"), tables={"genie": {"triage_path": str(tmp_path / "t.jsonl"), **table}}
    )
    return PortalContext(tmp_path, config, identity="ana")


def body(**over: object) -> dict[str, Any]:
    return {"space": "s1", "conversation": "c1", "message": "m2", "class": "join", "decision": "backlog", **over}


def test_the_panel_keeps_the_contract_and_is_registered() -> None:
    assert check(PANEL) is None
    assert PANEL.section == "ai"
    assert [link.view for link in PANEL.links] == ["", "conversations"]
    assert "bricksmith.portal.panels.genie" in BUILTINS
    assert "genie" in [p.id for p in Registry.load(plugins=[]).panels]
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()


def test_without_a_profile_the_panel_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))
    ctx = PortalContext(tmp_path, PortalConfig())
    assert "explicit Databricks profile" in (Genie().available(ctx) or "")
    assert Genie().available(context(tmp_path)) is None
    assert Genie(api=FakeApi()).available(ctx) is None


def test_reads_drill_from_spaces_to_messages_with_triage(tmp_path: Path) -> None:
    ctx, panel = context(tmp_path), Genie(api=FakeApi(), work=FakeWork())
    assert panel.spaces(ctx, {})["spaces"][0]["sources"] == ["c.s.orders"]
    assert panel.conversations(ctx, {"space": "s1"})["conversations"][0]["id"] == "c1"
    first = panel.messages(ctx, {"space": "s1", "conversation": "c1"})["messages"]
    assert [m["needs_triage"] for m in first] == [False, True, True]
    panel.record(ctx, body())
    second = panel.messages(ctx, {"space": "s1", "conversation": "c1"})["messages"]
    assert [m["needs_triage"] for m in second] == [False, False, True]
    assert second[1]["triage"]["class"] == "join"
    with pytest.raises(Refused, match="space is required"):
        panel.conversations(ctx, {})
    assert "business-logic" in panel.classes(ctx, {})["classes"]
    json.dumps(first)


def test_backlog_feeds_the_summary_and_the_inbox_and_history_is_kept(tmp_path: Path) -> None:
    ctx, panel = context(tmp_path), Genie(api=FakeApi(), work=FakeWork())
    assert panel.summary(ctx).state == "ok"
    panel.record(ctx, body(question="margin?"))
    summary = panel.summary(ctx)
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert panel.inbox(ctx)[0].title == "Genie join: margin?"
    assert panel.inbox(ctx)[0].href == "#/genie/conversations"
    panel.record(ctx, body(decision="discard"))
    assert panel.summary(ctx).waiting == 0
    assert [r["decision"] for r in reversed(panel.triage(ctx, {})["rows"])] == ["backlog", "discard"]


def test_fix_captures_a_spec_and_stores_its_id(tmp_path: Path) -> None:
    work = FakeWork()
    ctx, panel = context(tmp_path), Genie(api=FakeApi(), work=work)
    row = panel.record(ctx, body(decision="fix", note="use the orders table", question="margin?"))["row"]
    assert row["spec"] == "321"
    title, problem = work.captured[0]
    assert title == "Genie fix: margin?"
    assert "join" in problem
    assert "use the orders table" in problem


def test_triage_carries_the_corrected_sql_and_an_instruction_line(tmp_path: Path) -> None:
    work = FakeWork()
    ctx, panel = context(tmp_path), Genie(api=FakeApi(), work=work)
    fix = body(decision="fix", question="margin?", sql="SELECT 1 AS margin", instruction="Margin is net of returns.")
    row = panel.record(ctx, fix)["row"]
    assert (row["sql"], row["instruction"]) == ("SELECT 1 AS margin", "Margin is net of returns.")
    assert "Corrected SQL:\nSELECT 1 AS margin" in work.captured[0][1]
    stored = panel.triage(ctx, {})["rows"][0]
    assert stored["sql"] == "SELECT 1 AS margin"
    plain = panel.record(ctx, body(message="m3"))["row"]
    assert (plain["sql"], plain["instruction"]) == ("", "")
    with pytest.raises(Refused, match="sql is longer"):
        panel.record(ctx, body(sql="x" * 2001))


def test_a_refused_capture_appends_nothing(tmp_path: Path) -> None:
    ctx = context(tmp_path)
    panel = Genie(api=FakeApi(), work=FakeWork(WorkError("work-read-only")))
    with pytest.raises(Refused) as caught:
        panel.record(ctx, body(decision="fix"))
    assert caught.value.status == 403
    assert panel.triage(ctx, {})["rows"] == []
    with pytest.raises(Refused) as viewer:
        Genie(api=FakeApi(), work=FakeWork()).record(replace(ctx, role="viewer"), body(decision="fix"))
    assert viewer.value.status == 403


def test_bad_triage_input_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    ctx, panel = context(tmp_path), Genie(api=FakeApi(), work=FakeWork())
    with pytest.raises(Refused, match="class must be one of"):
        panel.record(ctx, body(**{"class": "vibes"}))
    with pytest.raises(Refused, match="decision must be one of"):
        panel.record(ctx, body(decision="later"))
    with pytest.raises(Refused, match="message is required"):
        panel.record(ctx, body(message=" "))
    assert panel.triage(ctx, {})["rows"] == []


def test_suggest_proposes_a_class_through_the_provider(tmp_path: Path) -> None:
    seen: list[str] = []

    def suggest(_ctx: PortalContext, text: str) -> str:
        seen.append(text)
        return "Looks like a grain-measure problem."

    panel = Genie(api=FakeApi(), suggest=suggest)
    done = panel.propose(context(tmp_path), {"question": "revenue?", "error": "boom"})
    assert done["class"] == "grain-measure"
    assert "Question:\nrevenue?" in seen[0]
    assert "Error:\nboom" in seen[0]
    with pytest.raises(Refused, match="question is required"):
        panel.propose(context(tmp_path), {})


def test_settings_refuse_unknown_keys_and_bad_limits(tmp_path: Path) -> None:
    panel = Genie(api=FakeApi())
    with pytest.raises(ConfigError, match="unknown keys: nope"):
        panel.conversations(context(tmp_path, nope=1), {"space": "s1"})
    with pytest.raises(ConfigError, match="limit must be"):
        panel.conversations(context(tmp_path, limit=0), {"space": "s1"})
    assert panel.conversations(context(tmp_path, limit=1), {"space": "s1"})["conversations"]
