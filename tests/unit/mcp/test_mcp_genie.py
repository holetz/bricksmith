"""Genie MCP tools with a fake workspace client: ask, list agents, last benchmark and usage, never a real call."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.genie.client import CallerIdentity
from bricksmith.mcp.genie import GenieTools, genie_tools
from bricksmith.mcp.server import Server, build_parser, build_tools
from bricksmith.mcp.workspace import Workspace

AGENT = "0123456789abcdef0123456789abcdef"
CALLER = CallerIdentity("agent_tool", "bricksmith-mcp")
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def ms(day: int) -> int:
    return int(datetime(2026, 3, day, 9, 0, tzinfo=UTC).timestamp() * 1000)


class FakeContents:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self, size: int) -> bytes:
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    def close(self) -> None:
        pass


class FakeApi:
    """Answers chat requests in order and streams an agent report; records the headers of every call."""

    def __init__(self, answers: list[dict[str, Any]], stream: bytes = b"") -> None:
        self.answers = answers
        self.stream = stream
        self.calls: list[dict[str, Any]] = []

    def do(self, method: str, path: str, **kwargs: object) -> object:
        self.calls.append({"method": method, "path": path, **kwargs})
        if kwargs.get("raw"):
            return {"contents": FakeContents(self.stream)}
        return self.answers.pop(0)


class FakeGenie:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def list_spaces(self, page_token: str | None = None) -> dict[str, Any]:
        self.calls.append(("list_spaces", (), {"page_token": page_token}))
        if page_token is None:
            return {"spaces": [{"space_id": "s1", "title": "Sales", "description": "orders"}], "next_page_token": "p2"}
        return {"spaces": [SimpleNamespace(space_id="s2", title="Stock", description=None)]}

    def genie_list_eval_runs(self, space_id: str, page_token: str | None = None) -> dict[str, Any]:
        self.calls.append(("genie_list_eval_runs", (space_id,), {"page_token": page_token}))
        if space_id == "empty":
            return {}
        return {"eval_runs": [
            {"eval_run_id": "old", "created_timestamp": ms(1), "eval_run_status": "DONE", "num_questions": 4},
            {"eval_run_id": "new", "created_timestamp": ms(8), "eval_run_status": SimpleNamespace(value="DONE"),
             "num_questions": 5, "num_done": 5, "num_correct": 4, "num_needs_review": 1, "run_by_user": "ci-bot"},
        ]}  # fmt: skip

    def list_conversations(self, space_id: str, **kwargs: object) -> dict[str, Any]:
        self.calls.append(("list_conversations", (space_id,), kwargs))
        if kwargs.get("page_token") is None:
            return {"conversations": [{"created_timestamp": ms(9)}, {"created_timestamp": ms(9)}],
                    "next_page_token": "p2"}  # fmt: skip
        return {"conversations": [{"created_timestamp": ms(5)}, {"created_timestamp": ms(1)}, {}]}


def tools(api: FakeApi | None = None, genie: FakeGenie | None = None, built: list[int] | None = None) -> Server:
    client = SimpleNamespace(api_client=api or FakeApi([]), genie=genie or FakeGenie(), config=SimpleNamespace())

    def factory() -> object:
        if built is not None:
            built.append(1)
        return client

    return Server(genie_tools(GenieTools(Workspace(factory, None), CALLER, clock=lambda: NOW)))


def call(server: Server, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}})  # fmt: skip
    assert reply is not None
    return reply.get("result") or reply


def agent_stream() -> bytes:
    text = f"Up 3% [1](https://h/genie/rooms/{AGENT}/chats/c9?o=1&gra_focus=att9)."
    done = {
        "response": {
            "status": "completed",
            "conversation_id": "c9",
            "output": [
                {"id": "m1", "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
            ],
        }
    }
    return f"event: response.completed\ndata: {json.dumps(done)}\n\n".encode()  # fmt: skip


def test_genie_ask_answers_in_chat_mode_by_default_and_sends_the_caller() -> None:
    api = FakeApi([{"conversation_id": "c1", "message_id": "m1"},
                   {"status": "COMPLETED", "attachments": [{"text": {"content": "42"}}]}])  # fmt: skip
    result = call(tools(api), "genie_ask", {"agent_id": AGENT, "question": "how many?"})
    payload = result["structuredContent"]
    assert (payload["mode"], payload["status"], payload["text"]) == ("chat", "COMPLETED", "42")
    assert payload["caller"] == {"kind": "agent_tool", "label": "bricksmith-mcp"}
    assert all(c["headers"]["User-Agent"] == CALLER.user_agent() for c in api.calls)


def test_genie_ask_in_agent_mode_returns_the_report_with_citations() -> None:
    api = FakeApi([], stream=agent_stream())
    payload = call(tools(api), "genie_ask", {"agent_id": AGENT, "question": "why?", "mode": "agent",
                                             "conversation_id": "c9"})["structuredContent"]  # fmt: skip
    assert payload["status"] == "completed"
    assert payload["citations"][0]["attachment_id"] == "att9"
    assert api.calls[0]["body"]["conversation_id"] == "c9"


@pytest.mark.parametrize(
    ("arguments", "match"),
    [
        ({"agent_id": AGENT, "question": "q", "mode": "deep"}, "mode"),
        ({"agent_id": AGENT, "question": "  "}, "empty"),
        ({"agent_id": "../x", "question": "q"}, "agent_id"),
    ],
)
def test_genie_ask_refuses_bad_arguments_before_any_call(arguments: dict[str, Any], match: str) -> None:
    built: list[int] = []
    result = call(tools(built=built), "genie_ask", arguments)
    assert result["isError"] is True
    assert match in result["content"][0]["text"]
    assert built == []


def test_genie_agents_lists_every_page() -> None:
    payload = call(tools(), "genie_agents", {})["structuredContent"]
    assert payload == {"count": 2, "agents": [{"id": "s1", "title": "Sales", "description": "orders"},
                                              {"id": "s2", "title": "Stock", "description": ""}]}  # fmt: skip


def test_genie_last_benchmark_reads_the_newest_run() -> None:
    payload = call(tools(), "genie_last_benchmark", {"agent_id": AGENT})["structuredContent"]
    assert payload["run"] == {"id": "new", "status": "DONE", "created": "2026-03-08T09:00:00+00:00",
                              "run_by": "ci-bot", "questions": 5, "done": 5, "correct": 4,
                              "needs_review": 1}  # fmt: skip
    assert call(tools(), "genie_last_benchmark", {"agent_id": "empty"})["structuredContent"]["run"] is None


def test_genie_usage_counts_conversations_per_day_in_the_window() -> None:
    genie = FakeGenie()
    payload = call(tools(genie=genie), "genie_usage", {"agent_id": AGENT, "days": 7})["structuredContent"]
    assert payload["conversations"] == 3
    assert payload["per_day"] == [{"day": "2026-03-05", "conversations": 1}, {"day": "2026-03-09", "conversations": 2}]
    assert genie.calls[0][2]["include_all"] is True
    assert call(tools(), "genie_usage", {"agent_id": AGENT, "days": 0})["isError"] is True


def test_a_platform_refusal_is_the_tool_error() -> None:
    class Refusing(FakeGenie):
        def list_conversations(self, *_: object, **__: object) -> dict[str, Any]:
            msg = "PERMISSION_DENIED: CAN MANAGE required"
            raise PermissionError(msg)

    result = call(tools(genie=Refusing()), "genie_usage", {"agent_id": AGENT})
    assert result["isError"] is True
    assert "CAN MANAGE" in result["content"][0]["text"]


def test_only_genie_ask_is_not_idempotent_and_every_genie_tool_is_read_only() -> None:
    listed = {t["name"]: t["annotations"] for t in tools().handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}  # type: ignore[index]  # fmt: skip
    assert set(listed) == {"genie_ask", "genie_agents", "genie_last_benchmark", "genie_usage"}
    assert all(a["readOnlyHint"] for a in listed.values())
    assert [n for n, a in listed.items() if not a["idempotentHint"]] == ["genie_ask"]


def test_the_server_sends_the_declared_caller_label_and_refuses_a_bad_one() -> None:
    assert build_parser().parse_args([]).genie_caller == "bricksmith-mcp"
    names = [t.name for t in build_tools(build_parser().parse_args(["--genie-caller", "ops-agent"]))]
    assert names[-4:] == ["genie_ask", "genie_agents", "genie_last_benchmark", "genie_usage"]
    with pytest.raises(ValidationError, match="label"):
        build_tools(build_parser().parse_args(["--genie-caller", "me@example.com"]))
