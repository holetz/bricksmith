"""``bricksmith ai providers|ask|check`` with a fake provider: no network."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from bricksmith.ai import AIAuthError, Completion, Message, TextDelta, Usage
from bricksmith.ai import config as ai_config
from bricksmith.cli.groups import GROUPS
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from bricksmith.ai.config import ProviderConfig

TOML = """
[ai]
default = "first"
[ai.providers.first]
kind = "claude-cli"
[ai.providers.second]
kind = "openai"
base_url = "http://127.0.0.1:1/v1"
api_key_env = "SECOND_KEY"
model = "m"
"""

USAGE = Usage(input_tokens=5, output_tokens=2, model="fake-model", provider="first", latency_ms=12)


@dataclass
class FakeProvider:
    name: str
    fail: bool = False
    seen: list[tuple[list[Message], dict[str, object]]] = field(default_factory=list)

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Completion:
        if self.fail:
            msg = "not logged in"
            raise AIAuthError(msg)
        self.seen.append((list(messages), {"model": model, "max_tokens": max_tokens, "tools": tools}))
        return Completion(text="whole answer", usage=USAGE)

    def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Iterator[TextDelta | Usage]:
        self.seen.append((list(messages), {"model": model, "max_tokens": max_tokens, "tools": tools}))
        yield TextDelta("str")
        yield TextDelta("eamed")
        yield USAGE


@pytest.fixture
def ai_cli_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeProvider]:
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    built: dict[str, FakeProvider] = {}

    def fake_make(config: ProviderConfig, *, profile: str | None = None) -> FakeProvider:
        assert profile is None
        built[config.name] = FakeProvider(config.name, fail=config.name == "second")
        return built[config.name]

    monkeypatch.setattr(ai_config, "make_provider", fake_make)
    monkeypatch.chdir(tmp_path)
    return built


def test_group_is_registered() -> None:
    assert "bricksmith.ai.cli" in GROUPS


def test_providers_lists_names_kinds_and_default(
    ai_cli_project: dict[str, FakeProvider], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ai", "providers", "--json"]) == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["default"] == "first"
    assert [(p["name"], p["kind"], p["default"]) for p in data["providers"]] == [
        ("first", "claude-cli", True),
        ("second", "openai", False),
    ]
    assert data["providers"][1]["api_key_env"] == "SECOND_KEY"
    assert ai_cli_project == {}  # listing builds and sends nothing


def test_ask_streams_text_and_reports_usage_on_stderr(
    ai_cli_project: dict[str, FakeProvider], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ai", "ask", "hello", "--system", "be brief", "--model", "m2", "--max-tokens", "64"]) == EXIT_OK
    out = capsys.readouterr()
    assert out.out == "streamed\n"
    assert "fake-model" in out.err
    assert "in 5 / out 2 tokens" in out.err
    messages, options = ai_cli_project["first"].seen[0]
    assert messages == [Message("system", "be brief"), Message("user", "hello")]
    assert options == {"model": "m2", "max_tokens": 64, "tools": None}


@pytest.mark.usefixtures("ai_cli_project")
def test_ask_json_prints_one_object(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ai", "ask", "hello", "--json"]) == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["provider"] == "first"
    assert data["text"] == "streamed"
    assert data["usage"]["output_tokens"] == 2


def test_ask_no_stream_reads_stdin(
    ai_cli_project: dict[str, FakeProvider], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    assert main(["ai", "ask", "-", "--no-stream"]) == EXIT_OK
    assert capsys.readouterr().out == "whole answer\n"
    assert ai_cli_project["first"].seen[0][0] == [Message("user", "from stdin")]


def test_ask_empty_prompt_is_a_usage_error(ai_cli_project: dict[str, FakeProvider]) -> None:
    assert main(["ai", "ask", "  "]) == EXIT_USAGE
    assert ai_cli_project["first"].seen == []


def test_check_reports_each_provider_without_failing_fast(
    ai_cli_project: dict[str, FakeProvider], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ai", "check", "--json"]) == EXIT_RUN_FAILED
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False
    first, second = data["providers"]
    assert (first["name"], first["ok"], first["model"]) == ("first", True, "fake-model")
    assert (second["name"], second["ok"], second["code"]) == ("second", False, "ai_auth")
    assert sorted(ai_cli_project) == ["first", "second"]


@pytest.mark.usefixtures("ai_cli_project")
def test_check_one_provider(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ai", "check", "--provider", "first"]) == EXIT_OK
    assert capsys.readouterr().out.startswith("ok   first")
