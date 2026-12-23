"""Genie models, the SDK adapter over a fake client and the append-only triage store."""

from __future__ import annotations

from types import SimpleNamespace as Obj
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.portal.genie.api import SdkGenie
from bricksmith.portal.genie.models import Conversation, Message, Space
from bricksmith.portal.genie.triage import CLASSES, TriageStore, make_row, parse_class

if TYPE_CHECKING:
    from pathlib import Path


class FakeGenie:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def list_spaces(self) -> Obj:
        return Obj(spaces=[Obj(space_id="s1", title="Sales", description=None, table_identifiers=None)])

    def get_space(self, space_id: str) -> Obj:
        self.calls.append(("get_space", {"id": space_id}))
        return Obj(space_id=space_id, title="Sales", description="Revenue", table_identifiers=["c.s.orders"])

    def list_conversations(self, **kw: object) -> Obj:
        self.calls.append(("list_conversations", kw))
        return Obj(conversations=[Obj(conversation_id=f"c{i}", title=f"T{i}", created_timestamp=i) for i in range(5)])

    def list_conversation_messages(self, **kw: object) -> Obj:
        self.calls.append(("messages", kw))
        ok = Obj(
            message_id="m1", content="revenue?", status=Obj(value="COMPLETED"), error=None, feedback=None,
            attachments=[Obj(text=Obj(content="It is 5"), query=Obj(query="select 5", description=None))],
        )  # fmt: skip
        bad = Obj(
            message_id="m2", content="margin?", status="FAILED", error=Obj(error="boom"),
            feedback=Obj(rating=Obj(value="NEGATIVE")), attachments=None,
        )  # fmt: skip
        return Obj(messages=[ok, bad])


def test_the_adapter_completes_spaces_and_parses_messages() -> None:
    fake = FakeGenie()
    api = SdkGenie(Obj(genie=fake))
    assert api.spaces() == [Space("s1", "Sales", "Revenue", ("c.s.orders",))]
    assert api.conversations("s1", 2) == [Conversation("c0", "T0", "0"), Conversation("c1", "T1", "1")]
    ok, bad = api.messages("s1", "c0")
    assert (ok.answer, ok.sql, ok.status, ok.failed, ok.rating) == ("It is 5", "select 5", "COMPLETED", False, "none")
    assert (bad.error, bad.failed, bad.rating) == ("boom", True, "negative")
    assert bad.payload()["failed"] is True


def test_a_space_whose_detail_fails_still_lists() -> None:
    class Broken(FakeGenie):
        def get_space(self, space_id: str) -> Obj:
            raise RuntimeError(space_id)

    assert SdkGenie(Obj(genie=Broken())).spaces()[0].title == "Sales"


def test_connect_needs_a_profile_or_a_token() -> None:
    with pytest.raises(ConfigError, match="explicit Databricks profile"):
        SdkGenie.connect(None)


def test_the_store_appends_and_the_latest_row_wins(tmp_path: Path) -> None:
    store = TriageStore(tmp_path / "deep" / "log.jsonl")
    assert store.rows() == []
    first = make_row(space="s", conversation="c", message="m", cls="join", decision="backlog", note="", spec="", by="a")
    second = make_row(space="s", conversation="c", message="m", cls="join", decision="fix", note="x", spec="7", by="a")
    store.append(first)
    store.append(second)
    with store.path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    assert [r["decision"] for r in store.rows()] == ["backlog", "fix"]  # history kept, damaged line skipped
    assert store.latest()[("s", "m")]["spec"] == "7"


def test_a_row_refuses_what_is_outside_the_closed_sets() -> None:
    base = {"space": "s", "conversation": "c", "message": "m", "note": "", "spec": "", "by": ""}
    with pytest.raises(ValueError, match="class must be one of"):
        make_row(**base, cls="vibes", decision="fix")
    with pytest.raises(ValueError, match="decision must be one of"):
        make_row(**base, cls="join", decision="later")
    with pytest.raises(ValueError, match="note is longer"):
        make_row(**{**base, "note": "x" * 3000}, cls="join", decision="fix")
    assert len(CLASSES) == 9


def test_parse_class_takes_the_first_closed_set_word() -> None:
    assert parse_class("I think this is a filter-value issue, not a join") == "filter-value"
    assert parse_class("no idea") is None
    assert Message.parse({"id": "x", "content": "q"}).rating == "none"


def test_a_listing_with_a_next_page_token_says_there_is_more() -> None:
    class Paged(FakeGenie):
        def list_spaces(self) -> Obj:
            return Obj(spaces=super().list_spaces().spaces, next_page_token="page-2")  # noqa: S106 - a page cursor

        def list_conversation_messages(self, **kw: object) -> Obj:
            return Obj(messages=super().list_conversation_messages(**kw).messages, next_page_token="page-2")  # noqa: S106 - a page cursor

    paged, whole = SdkGenie(Obj(genie=Paged())), SdkGenie(Obj(genie=FakeGenie()))
    assert paged.spaces().more
    assert paged.messages("s1", "c1").more
    assert not whole.spaces().more
    assert not whole.messages("s1", "c1").more


def test_a_next_page_of_conversations_says_there_is_more() -> None:
    class Paged(FakeGenie):
        def list_conversations(self, **kw: object) -> Obj:
            found = super().list_conversations(**kw)
            return Obj(conversations=found.conversations, next_page_token="page-2")  # noqa: S106 - a page cursor

    assert SdkGenie(Obj(genie=Paged())).conversations("s1", 25).more
    assert not SdkGenie(Obj(genie=FakeGenie())).conversations("s1", 25).more
