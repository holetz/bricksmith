"""The Claude subscription provider against a fake ``claude`` executable."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

import pytest

from bricksmith.ai import AIAuthError, AIProviderError, AITimeoutError, Message, TextDelta, Usage
from bricksmith.ai.claude_cli import ClaudeSubscriptionProvider, flatten
from bricksmith.errors import ConfigError, UsageError

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the fake executable is a POSIX script")

FAKE = """#!{python}
import json, os, sys, time
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
record = {{"argv": sys.argv[1:], "stdin": sys.stdin.read(),
          "api_key": "ANTHROPIC_API_KEY" in os.environ, "auth_token": "ANTHROPIC_AUTH_TOKEN" in os.environ}}
with open(os.environ["FAKE_CLAUDE_RECORD"], "w") as handle:
    json.dump(record, handle)
def out(event):
    print(json.dumps(event), flush=True)
out({{"type": "system", "subtype": "init"}})
if mode == "sleep":
    time.sleep(30)
if mode == "crash":
    print("segfault in the fake", file=sys.stderr)
    sys.exit(3)
if mode == "stderr-login":
    print("Please run /login to authenticate", file=sys.stderr)
    sys.exit(1)
if mode == "late-exit":
    print("Please run /login to authenticate", file=sys.stderr, flush=True)
    os.close(1)
    time.sleep(0.5)
    sys.exit(1)
if mode == "not-logged-in":
    out({{"type": "result", "subtype": "success", "is_error": True, "result": "Invalid API key · Please run /login"}})
    sys.exit(1)
if mode == "ok":
    for piece in ("Hel", "lo"):
        delta = {{"type": "text_delta", "text": piece}}
        out({{"type": "stream_event", "event": {{"type": "content_block_delta", "delta": delta}}}})
out({{"type": "assistant", "message": {{"model": "claude-fake-1", "content": [{{"type": "text", "text": "Hello"}}]}}}})
out({{"type": "result", "subtype": "success", "is_error": False, "result": "Hello",
     "usage": {{"input_tokens": 4, "cache_read_input_tokens": 6, "output_tokens": 2}}}})
"""


@pytest.fixture
def claude_cli_fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "claude"
    script.write_text(FAKE.format(python=sys.executable), encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(tmp_path / "record.json"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-not-reach-the-child")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "must-not-reach-the-child")
    return script


def _record(claude_cli_fake: Path) -> dict[str, object]:
    return json.loads((claude_cli_fake.parent / "record.json").read_text(encoding="utf-8"))


MESSAGES = [Message("system", "be brief"), Message("user", "say hello")]


def test_streams_partial_text_then_usage_without_api_keys_or_tools(claude_cli_fake: Path) -> None:
    provider = ClaudeSubscriptionProvider(executable=str(claude_cli_fake), model="haiku", max_budget_usd=0.5)
    events = list(provider.stream(MESSAGES))

    assert events[:2] == [TextDelta("Hel"), TextDelta("lo")]
    assert len(events) == 3
    usage = events[-1]
    assert isinstance(usage, Usage)
    assert (usage.input_tokens, usage.output_tokens) == (10, 2)
    assert (usage.model, usage.provider) == ("claude-fake-1", "claude")
    record = _record(claude_cli_fake)
    assert record["api_key"] is False
    assert record["auth_token"] is False
    assert record["stdin"] == "say hello"
    argv = record["argv"]
    assert isinstance(argv, list)
    assert argv[:3] == ["-p", "--output-format", "stream-json"]
    assert "--model=haiku" in argv
    assert "--model" not in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--max-budget-usd") + 1] == "0.5"
    assert argv[argv.index("--system-prompt") + 1] == "be brief"


def test_complete_falls_back_to_the_assistant_message(claude_cli_fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "whole")
    completion = ClaudeSubscriptionProvider(executable=str(claude_cli_fake)).complete(
        [Message("user", "hi")], model="opus"
    )
    assert completion.text == "Hello"
    argv = _record(claude_cli_fake)["argv"]
    assert isinstance(argv, list)
    assert "--system-prompt" not in argv
    assert "--model=opus" in argv


def test_missing_executable_is_a_clear_config_error(tmp_path: Path) -> None:
    provider = ClaudeSubscriptionProvider(executable=str(tmp_path / "no-claude"))
    with pytest.raises(ConfigError, match="Claude Code CLI not found"):
        list(provider.stream(MESSAGES))


def test_an_oversized_system_prompt_is_a_provider_error(claude_cli_fake: Path) -> None:
    provider = ClaudeSubscriptionProvider(executable=str(claude_cli_fake))
    messages = [Message("system", "x" * 4_000_000), Message("user", "hi")]
    with pytest.raises(AIProviderError, match="cannot start the Claude Code CLI"):
        provider.complete(messages)


@pytest.mark.parametrize("mode", ["not-logged-in", "stderr-login"])
def test_not_logged_in_is_an_auth_error(claude_cli_fake: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(AIAuthError, match="log in"):
        ClaudeSubscriptionProvider(executable=str(claude_cli_fake)).complete(MESSAGES)


def test_a_crash_is_a_provider_error_with_the_stderr_line(
    claude_cli_fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "crash")
    with pytest.raises(AIProviderError, match="segfault in the fake"):
        ClaudeSubscriptionProvider(executable=str(claude_cli_fake)).complete(MESSAGES)


def test_timeout_kills_the_cli(claude_cli_fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    with pytest.raises(AITimeoutError):
        ClaudeSubscriptionProvider(executable=str(claude_cli_fake), timeout=0.5).complete(MESSAGES)


def test_function_tools_are_refused(claude_cli_fake: Path) -> None:
    with pytest.raises(UsageError):
        ClaudeSubscriptionProvider(executable=str(claude_cli_fake)).complete(MESSAGES, tools=[{"type": "function"}])


def test_allowed_tools_are_named_explicitly(claude_cli_fake: Path) -> None:
    provider = ClaudeSubscriptionProvider(executable=str(claude_cli_fake), allowed_tools=("Read", "Grep"))
    assert provider.argv("claude", "sonnet", None)[-2:] == ["--tools", "Read,Grep"]


def test_flatten_renders_a_conversation() -> None:
    system, prompt = flatten([Message("user", "a"), Message("assistant", "b"), Message("user", "c")])
    assert system is None
    assert prompt == "User: a\n\nAssistant: b\n\nUser: c"


def test_stdout_closing_before_exit_is_not_a_timeout(claude_cli_fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "late-exit")
    with pytest.raises(AIAuthError, match="log in"):
        ClaudeSubscriptionProvider(executable=str(claude_cli_fake), timeout=30).complete(MESSAGES)


def test_a_model_that_looks_like_a_flag_stays_one_option_value(claude_cli_fake: Path) -> None:
    argv = ClaudeSubscriptionProvider(executable=str(claude_cli_fake)).argv(
        "claude", "--dangerously-skip-permissions", None
    )
    assert "--model=--dangerously-skip-permissions" in argv
    assert "--dangerously-skip-permissions" not in argv
