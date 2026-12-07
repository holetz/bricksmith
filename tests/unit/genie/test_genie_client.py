from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.genie.client import (
    AgentEvent,
    CallerIdentity,
    ChatStep,
    Citation,
    GenieClient,
    assemble,
    citations,
    parse_sse,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

AGENT = "0123456789abcdef0123456789abcdef"
CALLER = CallerIdentity("service_principal", "sales-app")
URL = "https://example.cloud.databricks.com/genie/rooms/{a}/chats/c1?o=1&gra_focus={f}"


def frame(event: str, data: Mapping[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


class FakeTransport:
    """Records every call with its headers; answers requests from a queue and streams a fixed body."""

    def __init__(self, answers: Sequence[Mapping[str, Any]] = (), body: Iterable[bytes] = ()) -> None:
        self.answers = list(answers)
        self.body = list(body)
        self.calls: list[dict[str, Any]] = []

    def request(
        self, method: str, path: str, *, headers: Mapping[str, str], query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:  # fmt: skip
        self.calls.append({"method": method, "path": path, "headers": dict(headers), "body": body, "query": query})
        return self.answers.pop(0)

    def stream(self, method: str, path: str, *, headers: Mapping[str, str], body: Mapping[str, Any]) -> Iterable[bytes]:
        self.calls.append({"method": method, "path": path, "headers": dict(headers), "body": body})
        return iter(self.body)


def report_stream() -> list[bytes]:
    text = f"Sales rose 12% [1]({URL.format(a=AGENT, f='att-1')}) in the north [2]({URL.format(a=AGENT, f='att-2')})."
    sql_call = {"id": "call1", "type": "function_call", "name": "execute_sql", "call_id": "call1",
                "arguments": json.dumps({"query": "SELECT region, sum(x) FROM sales GROUP BY region"})}  # fmt: skip
    events = [
        frame("response.created", {
            "sequence_number": 0, "response": {"status": "in_progress", "output": [], "conversation_id": "conv1"}}),
        frame("response.output_item.added", {"sequence_number": 1, "item": {
            "id": "r1", "type": "reasoning",
            "content": [{"type": "reasoning_text", "text": "Plan: compare regions"}]}}),
        frame("response.output_item.done", {"sequence_number": 2, "item": sql_call}),
        frame("response.output_item.done", {"sequence_number": 3, "item": {
            "id": "call1_output", "type": "function_call_output", "call_id": "call1", "output": "| region |"}}),
        frame("response.output_item.updated", {"sequence_number": 4, "item": {
            "id": "m1", "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "Sales"}]}}),
        frame("response.completed", {"sequence_number": 5, "response": {
            "status": "completed", "conversation_id": "conv1", "output": [
                {"id": "r1", "type": "reasoning", "content": [{"type": "reasoning_text", "text": "Plan: compare"}]},
                sql_call,
                {"id": "call1_output", "type": "function_call_output", "output": "| region |"},
                {"id": "m1", "type": "message", "role": "assistant",
                 "content": [{"type": "output_text", "text": text}]},
            ]}}),
    ]  # fmt: skip
    whole = "".join(events).encode()
    return [whole[i : i + 7] for i in range(0, len(whole), 7)]  # chunks split lines and frames anywhere


# -- caller identity -----------------------------------------------------------------------------------------------


def test_the_caller_identity_is_a_kind_and_a_plain_label() -> None:
    assert CALLER.user_agent() == "bricksmith-genie caller/service_principal label/sales-app"
    assert CALLER.to_dict() == {"kind": "service_principal", "label": "sales-app"}
    with pytest.raises(ValidationError, match="kind"):
        CallerIdentity("robot", "x")
    for label in ("someone@example.com", "", "two words", "x" * 65):
        with pytest.raises(ValidationError, match="label"):
            CallerIdentity("user", label)


# -- agent mode ----------------------------------------------------------------------------------------------------


def test_streamed_steps_assemble_into_one_report_with_citations() -> None:
    transport = FakeTransport(body=report_stream())
    seen: list[AgentEvent] = []
    report = GenieClient(transport, CALLER).agent(AGENT, "How did sales move?", on_event=seen.append)
    assert seen[0].type == "response.created"
    assert [e.sequence for e in seen] == [0, 1, 2, 3, 4, 5]
    assert report.status == "completed"
    assert report.conversation_id == "conv1"
    assert report.text.startswith("Sales rose 12% [1](")
    assert report.citations == (
        Citation(1, URL.format(a=AGENT, f="att-1"), "att-1"),
        Citation(2, URL.format(a=AGENT, f="att-2"), "att-2"),
    )
    assert [s.kind for s in report.steps] == ["reasoning", "sql", "sql_result"]
    assert report.steps[1].sql.startswith("SELECT region")
    payload = report.to_dict()
    assert payload["caller"] == CALLER.to_dict()
    assert payload["citations"][0]["attachment_id"] == "att-1"
    call = transport.calls[0]
    assert call["path"] == f"/api/2.0/genie/agents/{AGENT}/responses"
    assert call["body"]["input"][0]["content"] == [{"type": "input_text", "text": "How did sales move?"}]
    assert "conversation_id" not in call["body"]


def test_an_agent_follow_up_names_the_conversation() -> None:
    transport = FakeTransport(body=report_stream())
    GenieClient(transport, CALLER).agent(AGENT, "Break that down by region", conversation_id="conv1")
    assert transport.calls[0]["body"]["conversation_id"] == "conv1"


def test_a_stream_without_a_terminal_event_is_a_failed_report() -> None:
    body = frame("response.output_item.added", {"item": {"id": "r1", "type": "reasoning", "content": []}})
    report = GenieClient(FakeTransport(body=[body.encode()]), CALLER).agent(AGENT, "q")
    assert report.status == "failed"
    assert "terminal" in report.error


def test_a_failed_and_an_incomplete_response_keep_their_status_and_error() -> None:
    error = {"code": "sql_execution_error", "message": "Table 'sales' does not exist"}
    failed = assemble(parse_sse([frame("response.failed", {"response": {"status": "failed", "error": error}})]))
    assert (failed.status, failed.error) == ("failed", "Table 'sales' does not exist")
    paused = assemble(parse_sse([frame("response.incomplete", {"response": {"status": "incomplete", "output": []}})]))
    assert paused.status == "incomplete"


def test_the_agent_timeout_returns_what_arrived_as_failed() -> None:
    ticks = iter([0.0, 1.0, 1000.0])
    client = GenieClient(FakeTransport(body=report_stream()), CALLER, timeout=10, clock=lambda: next(ticks))
    report = client.agent(AGENT, "q")
    assert report.status == "failed"
    assert "10s" in report.error


def test_the_sse_parser_reads_multiline_data_comments_and_crlf() -> None:
    body = ': keep-alive\r\nevent: custom\r\ndata: {"a":\r\ndata: 1}\r\n\r\ndata: not json\r\n\r\ndata: [1]'
    events = list(parse_sse([body]))
    assert events[0] == AgentEvent("custom", None, {"a": 1})
    assert events[1].data == {"raw": "not json"}
    assert events[2].data == {"raw": [1]}


def test_citations_are_numbered_once_and_keep_their_attachment() -> None:
    text = "a [1](https://h/x?gra_focus=q1) b [1](https://h/y) c [3](https://h/z)"
    assert citations(text) == (Citation(1, "https://h/x?gra_focus=q1", "q1"), Citation(3, "https://h/z", ""))


# -- chat mode -----------------------------------------------------------------------------------------------------


def chat_answers() -> list[dict[str, Any]]:
    return [
        {"conversation_id": "c1", "message_id": "m1", "message": {"status": "SUBMITTED"}},
        {"status": "EXECUTING_QUERY"},
        {"status": "EXECUTING_QUERY"},
        {"status": "COMPLETED", "attachments": [
            {"attachment_id": "a1", "query": {"query": "SELECT 1", "description": "one", "statement_id": "s1"}},
            {"attachment_id": "a2", "text": {"content": "One row."}},
        ]},
    ]  # fmt: skip


def test_a_chat_question_is_polled_to_its_answer_with_each_step() -> None:
    transport = FakeTransport(chat_answers())
    sleeps: list[float] = []
    steps: list[ChatStep] = []
    answer = GenieClient(transport, CALLER, poll=0.5, sleep=sleeps.append).chat(AGENT, "count", on_step=steps.append)
    assert answer.status == "COMPLETED"
    assert (answer.conversation_id, answer.message_id, answer.text) == ("c1", "m1", "One row.")
    assert answer.queries[0].to_dict() == {"attachment_id": "a1", "description": "one", "sql": "SELECT 1",
                                           "statement_id": "s1"}  # fmt: skip
    assert [s.status for s in steps] == ["EXECUTING_QUERY", "COMPLETED"]
    assert sleeps == [0.5, 0.5]
    assert transport.calls[0]["path"] == f"/api/2.0/genie/spaces/{AGENT}/start-conversation"
    assert transport.calls[0]["body"] == {"content": "count"}
    assert transport.calls[1]["path"] == f"/api/2.0/genie/spaces/{AGENT}/conversations/c1/messages/m1"


def test_a_chat_follow_up_posts_into_the_conversation() -> None:
    transport = FakeTransport([{"message_id": "m2", "status": "SUBMITTED"}, {"status": "FAILED", "error": {
        "error": "no warehouse"}}])  # fmt: skip
    answer = GenieClient(transport, CALLER).chat(AGENT, "and by month?", conversation_id="c1")
    assert transport.calls[0]["path"] == f"/api/2.0/genie/spaces/{AGENT}/conversations/c1/messages"
    assert (answer.status, answer.error, answer.message_id) == ("FAILED", "no warehouse", "m2")
    assert answer.to_dict()["mode"] == "chat"


def test_a_chat_message_still_running_at_the_timeout_answers_timeout() -> None:
    ticks = iter([0.0, 5.0, 20.0])
    transport = FakeTransport([{"conversation_id": "c1", "message_id": "m1"}, {"status": "ASKING_AI"},
                               {"status": "ASKING_AI"}])  # fmt: skip
    answer = GenieClient(transport, CALLER, timeout=10, sleep=lambda _: None, clock=lambda: next(ticks)).chat(
        AGENT, "q"
    )
    assert answer.status == "TIMEOUT"
    assert "ASKING_AI" in answer.error


def test_the_caller_identity_is_sent_on_every_call() -> None:
    transport = FakeTransport([*chat_answers(), {"message_id": "m2"}, {"status": "COMPLETED"}], body=report_stream())
    client = GenieClient(transport, CALLER, sleep=lambda _: None)
    client.chat(AGENT, "first")
    client.chat(AGENT, "second", conversation_id="c1")
    client.agent(AGENT, "third")
    assert len(transport.calls) == 7
    assert {c["headers"]["User-Agent"] for c in transport.calls} == {CALLER.user_agent()}


@pytest.mark.parametrize("bad", ["../spaces", "a/b", "x?y", ""])
def test_ids_that_are_not_one_path_segment_are_refused(bad: str) -> None:
    client = GenieClient(FakeTransport(), CALLER)
    with pytest.raises(ValidationError):
        client.chat(bad, "q")
    with pytest.raises(ValidationError):
        list(client.agent_events(AGENT, "q", conversation_id=bad))
