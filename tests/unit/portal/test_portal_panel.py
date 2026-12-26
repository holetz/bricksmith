"""The panel contract: states and their weight, the summary's checks, the declaration and the contract check."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from bricksmith.portal.panel import (
    SECTIONS,
    STATES,
    InboxItem,
    Link,
    Panel,
    PortalContext,
    Summary,
    check,
    heaviest,
    weight,
)


class Sample(Panel):
    id = "sample"
    title = "Sample"
    section = "data"
    source = "memory"
    cli = "bricksmith portal panels --project {project}"
    screen = Path(__file__)

    def reads(self) -> dict:
        return {"rows": lambda _ctx, _query: [1], "info": lambda _ctx, _query: {}}


def test_states_weigh_ok_lightest_and_critical_heaviest() -> None:
    assert STATES == ("ok", "unknown", "running", "attention", "critical")
    assert heaviest([]) == "ok"
    assert heaviest(["ok", "unknown"]) == "unknown"
    assert heaviest(["running", "attention", "ok"]) == "attention"
    assert heaviest(["critical", "attention"]) == "critical"
    assert weight("nonsense") == weight("unknown")


def test_a_summary_refuses_a_state_outside_the_list_and_a_negative_count() -> None:
    assert Summary("attention", 2, "two wait", "memory").payload() == {
        "state": "attention", "waiting": 2, "text": "two wait", "source": "memory", "reason": "",
        "unread": False, "partial": False, "unset": False,
    }  # fmt: skip
    with pytest.raises(ValueError, match="state must be one of"):
        Summary("green")
    with pytest.raises(ValueError, match="zero or more"):
        Summary("ok", -1)


def test_an_inbox_item_is_json_able() -> None:
    item = InboxItem("sample", "a1", "Approve the plan", href="#/sample/plan")
    assert item.payload()["state"] == "attention"
    assert item.payload()["href"] == "#/sample/plan"
    assert (item.payload()["role"], item.payload()["action"]) == ("viewer", {})


def test_an_inbox_item_may_declare_a_role_and_a_primary_action() -> None:
    action = {"label": "Approve", "write": "approve", "body": {"spec": "7"}}
    item = InboxItem("sample", "a1", "Approve the plan", role="approver", action=action)
    assert item.payload()["role"] == "approver"
    assert item.payload()["action"] == action


def test_a_panel_declares_its_icon_and_its_entries_in_the_navigation(tmp_path: Path) -> None:
    class Views(Sample):
        """A panel whose second view is its own entry."""

        icon = "board"
        links = (Link("new", "New sample", "plus", create=True), Link("", "Board", "board"))

    ctx = PortalContext(tmp_path, cast("Any", None))
    assert check(Views()) is None
    described = Views().describe(ctx)
    assert described["icon"] == "board"
    assert [(link["view"], link["title"], link["create"]) for link in described["links"]] == [
        ("new", "New sample", True), ("", "Board", False),
    ]  # fmt: skip


def test_every_section_id_of_the_first_contract_stays_valid() -> None:
    assert {"overview", "work", "engineering", "data", "ai", "support"} <= set(SECTIONS)


def test_the_declaration_formats_the_cli_and_lists_reads_and_screen(tmp_path: Path) -> None:
    ctx = PortalContext(tmp_path, cast("Any", None))  # the declaration reads no setting
    described = Sample().describe(ctx)
    assert described == {
        "id": "sample", "title": "Sample", "section": "data", "order": 100, "source": "memory", "icon": "",
        "links": [{"view": "", "title": "Sample", "icon": "", "create": False}],
        "cli": f"bricksmith portal panels --project {tmp_path}", "reads": ["info", "rows"],
        "writes": [], "screen": "/screens/sample.js", "of_portal": False,
    }  # fmt: skip
    base = Panel()
    assert base.available(ctx) is None
    assert base.summary(ctx).state == "ok"
    assert base.inbox(ctx) == []
    assert base.writes() == {}


def test_the_contract_check_names_what_is_wrong() -> None:
    assert check(Sample()) is None
    assert "is not a bricksmith.portal.panel.Panel" in str(check(object()))

    class Bad(Panel):
        id = "Bad id"
        title = "Bad"

    assert "lower-case" in str(check(Bad()))
    Bad.id, Bad.title = "bad", ""
    assert "no title" in str(check(Bad()))
    Bad.title, Bad.section = "Bad", "elsewhere"
    assert "section must be one of" in str(check(Bad()))
    assert "support" in SECTIONS
