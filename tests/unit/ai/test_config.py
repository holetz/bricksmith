"""The ``[ai]`` table: parsing, selection and provider construction."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.ai.claude_cli import ClaudeSubscriptionProvider
from bricksmith.ai.config import load_ai_config, make_provider, parse_ai_config
from bricksmith.ai.databricks import DatabricksGatewayProvider
from bricksmith.ai.openai_compat import OpenAICompatibleProvider
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

TOML = """
[ai]
default = "gateway"

[ai.providers.gateway]
kind = "databricks"
profile = "dev"
model = "chat-route"

[ai.providers.claude]
kind = "claude-cli"
model = "haiku"
max_budget_usd = 0.25
timeout = 60

[ai.providers.local]
kind = "openai"
base_url = "http://127.0.0.1:11434/v1"
api_key_env = "LOCAL_LLM_KEY"
model = "small"
"""


def test_load_builds_every_kind(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    config = load_ai_config(tmp_path)

    assert config.default == "gateway"
    assert sorted(config.providers) == ["claude", "gateway", "local"]
    gateway = make_provider(config.select())
    assert isinstance(gateway, DatabricksGatewayProvider)
    assert (gateway.name, gateway.model, gateway.auth.profile) == ("gateway", "chat-route", "dev")
    claude = make_provider(config.select("claude"))
    assert isinstance(claude, ClaudeSubscriptionProvider)
    assert (claude.model, claude.max_budget_usd, claude.timeout) == ("haiku", 0.25, 60)
    local = make_provider(config.select("local"))
    assert isinstance(local, OpenAICompatibleProvider)
    assert (local.base_url, local.api_key_env) == ("http://127.0.0.1:11434/v1", "LOCAL_LLM_KEY")


def test_profile_override_wins(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    gateway = make_provider(load_ai_config(tmp_path).select("gateway"), profile="other")
    assert isinstance(gateway, DatabricksGatewayProvider)
    assert gateway.auth.profile == "other"


def test_missing_file_or_table_yields_no_providers(tmp_path: Path) -> None:
    assert load_ai_config(tmp_path).providers == {}
    (tmp_path / "bricksmith.toml").write_text("[tasks]\n", encoding="utf-8")
    config = load_ai_config(tmp_path)
    with pytest.raises(ConfigError, match="no AI provider selected"):
        config.select()


def test_a_single_provider_is_the_default() -> None:
    config = parse_ai_config({"ai": {"providers": {"only": {"kind": "claude-cli"}}}})
    assert config.select().name == "only"


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"providers": {"x": {"kind": "magic"}}}, "kind must be one of"),
        ({"providers": {"x": {"kind": "openai", "model": "m"}}}, "needs base_url"),
        ({"providers": {"x": {"kind": "claude-cli", "api_key": "k"}}}, "unknown key 'api_key'"),
        ({"providers": {"x": {"kind": "claude-cli", "timeout": "soon"}}}, "wrong type"),
        ({"providers": {"x": "nope"}}, "must be a table"),
        ({"default": "y", "providers": {"x": {"kind": "claude-cli"}}}, "default must name"),
        ({"colour": "blue"}, "unknown keys"),
    ],
)
def test_invalid_tables_are_refused(table: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_ai_config({"ai": table})


def test_unknown_selection_lists_the_configured(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    with pytest.raises(ConfigError, match="claude, gateway, local"):
        load_ai_config(tmp_path).select("nope")


def test_invalid_toml_is_a_config_error(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("[ai\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_ai_config(tmp_path)
