"""The portal assistant over a fake provider: streaming, storage, caps, tools, privacy and refusals."""
# ruff: noqa: ARG002, ANN401, EM101, TRY003 - the fakes keep the provider and panel signatures and fail plainly

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.ai.base import AIRateLimitError, Completion, Message, TextDelta, Usage, collect
from bricksmith.errors import ConfigError
from bricksmith.portal.assistant import Assistant, ConversationStore, Limits, parse_tool, state_dir
from bricksmith.portal.config import PortalConfig, load
from bricksmith.portal.panel import Panel, PortalContext, Summary
from bricksmith.portal.registry import Registry, Unavailable
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "a" * 40
BEARER = {"authorization": f"Bearer {TOKEN}", "content-type": "application/json"}
PROVIDERS = [
    {"name": "fake", "kind": "openai", "model": "tiny", "default": True},
    {"name": "other", "kind": "claude-cli", "model": "", "default": False},
]


class Point:
    def __init__(self, value: object) -> None:
        self.name, self.value = "point", value

    def load(self) -> object:
        return self.value


class Jobs(Panel):
    id, title, section, source = "jobs", "Jobs", "engineering", "fake"

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("ok")

    def reads(self) -> dict[str, Any]:
        return {"failed": lambda _ctx, query: {"failed": ["nightly"], "since": query.get("since", "")}}


class Down(Panel):
    id, title, section = "down", "Down", "data"

    def available(self, ctx: PortalContext) -> str | None:
        return "no warehouse"

    def reads(self) -> dict[str, Any]:
        def read(_ctx: PortalContext, _query: dict[str, str]) -> None:
            raise Unavailable("no warehouse")

        return {"rows": read}


class Fake:
    """A provider scripted round by round; it records every call."""

    name = "fake"

    def __init__(self, *rounds: Sequence[str] | Exception) -> None:
        self.rounds, self.calls = list(rounds), []

    def complete(self, messages: Sequence[Message], **kwargs: Any) -> Completion:
        return collect(self.stream(messages, **kwargs))

    def stream(self, messages: Sequence[Message], *, model: str | None = None, max_tokens: int = 1024,
               tools: object = None) -> Iterator[TextDelta | Usage]:  # fmt: skip
        self.calls.append({"messages": list(messages), "model": model, "max_tokens": max_tokens})
        script = self.rounds.pop(0)
        if isinstance(script, Exception):
            raise script
        for piece in script:
            yield TextDelta(piece)
        yield Usage(10, 5, model or "tiny", "fake", 1)


class Env:
    def __init__(
        self, root: Path, fake: Fake, limits: Limits | None = None, providers: list[dict] | None = None
    ) -> None:
        self.root, self.fake = root, fake
        self.project = root / "proj"
        self.project.mkdir(exist_ok=True)
        self.state = root / "state"
        registry = Registry.load(plugins=[Point(Jobs()), Point(Down())], builtins=())
        self.built: list[str] = []
        listed = PROVIDERS if providers is None else providers
        self.app = create_portal(
            registry, project=self.project, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN),
            assistant=lambda portal: Assistant(
                portal, limits=limits or Limits(), store_for=lambda _who: ConversationStore(self.state),
                make=self._make, providers=lambda: listed,
            ),
        )  # fmt: skip
        self.assistant: Assistant = self.app.state.assistant
        self.client = TestClient(self.app, base_url=f"http://{HOST}", headers=BEARER)

    def _make(self, name: str) -> Fake:
        self.built.append(name)
        return self.fake

    def chat(self, **body: Any) -> tuple[int, list[tuple[str, Any]]]:
        reply = self.client.post("/api/assistant/chat", json=body)
        if reply.headers["content-type"].startswith("application/json"):
            return reply.status_code, [("json", reply.json())]
        events = []
        for block in reply.text.strip().split("\n\n"):
            head, data = block.split("\n", 1)
            events.append((head.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
        return reply.status_code, events


def names(events: list[tuple[str, Any]]) -> list[str]:
    return [e[0] for e in events]


def text(events: list[tuple[str, Any]]) -> str:
    return "".join(d["text"] for e, d in events if e == "delta")


@pytest.fixture
def portal_assistant_env(tmp_path: Path) -> Env:
    return Env(tmp_path, Fake(["Hel", "lo ", "there"]))


def test_listing_the_providers_builds_nothing_and_shows_no_secret(portal_assistant_env: Env) -> None:
    info = portal_assistant_env.client.get("/api/assistant").json()
    assert [p["name"] for p in info["providers"]] == ["fake", "other"]
    assert info["configured"] is True
    assert info["limits"]["budget_tokens"] == 60000
    assert portal_assistant_env.built == []
    assert portal_assistant_env.client.get("/api/assistant/conversations").json() == {"conversations": []}


def test_a_message_streams_deltas_then_usage_and_is_kept_locally(portal_assistant_env: Env) -> None:
    status, events = portal_assistant_env.chat(message="hi", provider="fake", context={"panel": "jobs", "view": ""})
    assert status == 200
    assert names(events) == ["start", "delta", "delta", "delta", "usage", "done"]
    assert text(events) == "Hello there"
    usage = next(d for e, d in events if e == "usage")
    assert usage["input_tokens"] == 10
    assert usage["conversation"] == {"input_tokens": 10, "output_tokens": 5, "budget": 60000}
    cid = events[0][1]["conversation"]
    saved = portal_assistant_env.client.get(f"/api/assistant/conversations/{cid}").json()
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
    assert saved["messages"][1]["content"] == "Hello there"
    assert (portal_assistant_env.state / f"{cid}.json").is_file()
    assert not any(portal_assistant_env.project.rglob("*.json")), "a conversation never lands in the repository"
    sent = portal_assistant_env.fake.calls[0]["messages"]
    assert sent[0].role == "system"
    assert "Screen context" in sent[-1].content
    assert "jobs" in sent[-1].content


def test_the_context_is_attached_only_when_given_and_capped(tmp_path: Path) -> None:
    fake = Fake(["a"], ["b"])
    env = Env(tmp_path, fake, Limits(context_chars=50))
    env.chat(message="hi")
    assert "Screen context" not in fake.calls[0]["messages"][-1].content
    _, events = env.chat(message="hi", context={"text": "x" * 500})
    last = fake.calls[1]["messages"][-1].content
    assert "more characters not shown" in last
    assert len(last) < 300
    assert events[0][1]["context_cut"] is True  # the drawer says so


def test_a_context_sent_whole_is_not_marked_as_cut(portal_assistant_env: Env) -> None:
    _, events = portal_assistant_env.chat(message="hi", context={"text": "x" * 500})
    assert events[0][1]["context_cut"] is False
    sent = portal_assistant_env.fake.calls[0]["messages"]
    assert "more characters not shown" not in sent[-1].content
    assert "more characters not shown" in sent[0].content  # what the mark means, for the model


def test_a_follow_up_replays_the_history_and_totals_the_tokens(tmp_path: Path) -> None:
    fake = Fake(["one"], ["two"])
    env = Env(tmp_path, fake)
    _, first = env.chat(message="first")
    cid = first[0][1]["conversation"]
    _, second = env.chat(message="second", conversation=cid)
    history = [m.content for m in fake.calls[1]["messages"] if m.role in ("user", "assistant")]
    assert history == ["first", "one", "second"]
    done = next(d for e, d in second if e == "done")
    assert done["tokens"] == 30
    assert [c["id"] for c in env.client.get("/api/assistant/conversations").json()["conversations"]] == [cid]


def test_provider_and_model_come_from_the_request(portal_assistant_env: Env) -> None:
    portal_assistant_env.chat(message="hi", provider="other", model="big-1")
    assert portal_assistant_env.built == ["other"]
    assert portal_assistant_env.fake.calls[0]["model"] == "big-1"
    assert portal_assistant_env.fake.calls[0]["max_tokens"] == 1024


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"message": "  "}, 400),
        ({}, 400),
        ({"message": "x" * 9000}, 413),
        ({"message": "hi", "provider": "nope"}, 400),
        ({"message": "hi", "model": "bad model;rm"}, 400),
        ({"message": "hi", "model": "--dangerously-skip-permissions"}, 400),
        ({"message": "hi", "model": "-x"}, 400),
        ({"message": "hi", "conversation": "0123456789abcdef"}, 404),
        ({"message": "hi", "conversation": "../../etc/passwd"}, 404),
    ],
)
def test_bad_requests_are_refused_before_a_provider_is_built(
    portal_assistant_env: Env, body: dict, status: int
) -> None:
    code, _ = portal_assistant_env.chat(**body)
    assert code == status
    assert portal_assistant_env.built == []


def test_no_provider_configured_says_how(tmp_path: Path) -> None:
    env = Env(tmp_path, Fake(), providers=[])
    assert env.client.get("/api/assistant").json()["configured"] is False
    assert "bricksmith.toml" in env.client.get("/api/assistant").json()["hint"]
    status, events = env.chat(message="hi")
    assert status == 409
    assert "[ai.providers" in events[0][1]["error"]


def test_a_conversation_over_its_budget_is_refused(tmp_path: Path) -> None:
    env = Env(tmp_path, Fake(["a"]), Limits(budget_tokens=15))
    _, first = env.chat(message="one")
    cid = first[0][1]["conversation"]
    status, events = env.chat(message="two", conversation=cid)
    assert status == 429
    assert "budget" in events[0][1]["error"]


def test_a_slow_answer_stops_at_the_timeout(tmp_path: Path) -> None:
    ticks = iter(range(0, 1000, 100))
    env = Env(tmp_path, Fake(["a", "b", "c"]), Limits(timeout_seconds=150))
    env.assistant.clock = lambda: next(ticks)
    _, events = env.chat(message="hi")
    assert "error" in names(events)
    assert next(d for e, d in events if e == "error")["code"] == "ai_timeout"


def test_a_provider_error_becomes_an_event_without_secrets(tmp_path: Path) -> None:
    env = Env(tmp_path, Fake(AIRateLimitError("slow down, key s3cr3t")))
    status, events = env.chat(message="hi")
    assert status == 200
    assert names(events)[-2:] == ["error", "done"]
    assert next(d for e, d in events if e == "error") == {
        "code": "ai_rate_limit",
        "message": "the AI provider is limiting the calls; wait and try again (AIRateLimitError); "
        "run `bricksmith ai check` to see why",
    }
    saved = env.client.get("/api/assistant/conversations").json()["conversations"]
    assert saved[0]["messages"] == 1


def test_a_tool_line_runs_a_read_and_feeds_the_result_back(tmp_path: Path) -> None:
    call = '<tool>{"panel": "jobs", "read": "failed", "query": {"since": "24h"}}</tool>'
    fake = Fake([call[:4], call[4:]], ["Nightly ", "failed."])
    env = Env(tmp_path, fake)
    _, events = env.chat(message="what failed?")
    assert names(events).count("tool") == 1
    assert next(d for e, d in events if e == "tool") == {"read": "jobs/failed"}
    assert text(events) == "Nightly failed.", "the tool line itself is never shown"
    fed = fake.calls[1]["messages"][-1].content
    assert "Tool result for jobs/failed" in fed
    assert "nightly" in fed
    assert "24h" in fed


def test_tool_failures_are_text_for_the_model(tmp_path: Path) -> None:
    assistant = Env(tmp_path, Fake()).assistant
    ctx = PortalContext(tmp_path, PortalConfig())
    assert "no such read: nope/x" in assistant.run_tool({"panel": "nope", "read": "x"}, ctx)
    assert "no such read" in assistant.run_tool({"panel": "jobs", "read": "write-things"}, ctx)
    assert "jobs (Jobs): failed" in assistant.run_tool({"list": True}, ctx)
    assert "down" not in assistant.run_tool({"list": True}, ctx), "an unavailable panel is not offered"
    assert "unavailable: no warehouse" in assistant.run_tool({"panel": "down", "read": "rows"}, ctx)
    assert "not valid JSON" in assistant.run_tool(parse_tool("<tool>{oops</tool>") or {}, ctx)


def test_a_model_that_keeps_asking_for_reads_is_stopped(tmp_path: Path) -> None:
    call = '<tool>{"list": true}</tool>'
    fake = Fake([call], [call], [call], [call])
    env = Env(tmp_path, fake)
    _, events = env.chat(message="loop")
    assert len(fake.calls) == 4
    assert "more reads than one answer may use" in text(events)
    assert names(events)[-1] == "done"


def test_a_plain_answer_that_mentions_a_tag_later_is_streamed(tmp_path: Path) -> None:
    env = Env(tmp_path, Fake(["Use the <tool> ", "line."]))
    _, events = env.chat(message="how?")
    assert text(events) == "Use the <tool> line."
    assert names(events).count("tool") == 0


def test_clearing_one_or_all_conversations(tmp_path: Path) -> None:
    env = Env(tmp_path, Fake(["a"], ["b"], ["c"]))
    ids = [env.chat(message=m)[1][0][1]["conversation"] for m in ("x", "y", "z")]
    assert env.client.post("/api/assistant/clear", json={"conversation": ids[0]}).json() == {"cleared": 1}
    assert len(env.client.get("/api/assistant/conversations").json()["conversations"]) == 2
    assert env.client.get(f"/api/assistant/conversations/{ids[0]}").status_code == 404
    assert env.client.post("/api/assistant/clear", json={}).json() == {"cleared": 2}
    assert env.client.get("/api/assistant/conversations").json() == {"conversations": []}


def test_the_routes_need_the_session_and_a_json_post(portal_assistant_env: Env) -> None:
    anonymous = TestClient(portal_assistant_env.app, base_url=f"http://{HOST}")
    assert anonymous.get("/api/assistant").status_code == 401
    assert anonymous.post("/api/assistant/chat", json={"message": "hi"}).status_code == 401
    plain = portal_assistant_env.client.post(
        "/api/assistant/chat", content="hi", headers={"content-type": "text/plain"}
    )
    assert plain.status_code == 415
    assert portal_assistant_env.client.delete("/api/assistant/conversations/0123456789abcdef").status_code == 405


def test_the_state_directory_is_outside_the_project_and_per_caller(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    env = {"BRICKSMITH_STATE_DIR": str(tmp_path / "s")}
    a, b = state_dir(project, "ana", env), state_dir(project, "bob", env)
    assert a != b
    assert not a.is_relative_to(project)
    assert a.is_relative_to(tmp_path / "s")
    assert state_dir(project, "ana", {"XDG_STATE_HOME": str(tmp_path / "x")}).is_relative_to(tmp_path / "x")


def test_the_store_prunes_the_oldest_conversations(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path)
    for n in range(55):
        conv = store.new("fake", "m")
        conv["messages"].append({"role": "user", "content": str(n)})
        store.save(conv)
    assert len(store.list()) == 50


def test_limits_come_from_the_portal_table_and_bad_ones_are_refused(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("[portal.assistant]\nbudget_tokens = 99\ntimeout_seconds = 5\n")
    limits = Limits.from_settings(load(tmp_path).tables["assistant"])
    assert (limits.budget_tokens, limits.timeout_seconds, limits.max_tokens) == (99, 5.0, 1024)
    assert Limits.from_settings({}) == Limits()
    for bad, word in (
        ({"model": 1}, "unknown keys: model"),
        ({"max_tokens": 0}, "positive"),
        ({"max_tokens": "a"}, "positive"),
    ):
        with pytest.raises(ConfigError, match=word):
            Limits.from_settings(bad)
