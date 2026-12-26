"""The ``[ai]`` table of ``bricksmith.toml`` and provider construction."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.ai.base import ChatProvider

PROJECT_FILE = "bricksmith.toml"

KINDS: dict[str, dict[str, type | tuple[type, ...]]] = {
    "databricks": {"profile": str, "model": str, "endpoint_base": str, "timeout": (int, float)},
    "claude-cli": {
        "model": str,
        "executable": str,
        "timeout": (int, float),
        "max_budget_usd": (int, float),
        "allowed_tools": list,
    },
    "openai": {"base_url": str, "api_key_env": str, "model": str, "timeout": (int, float)},
}
REQUIRED: dict[str, tuple[str, ...]] = {
    "databricks": ("model",),
    "claude-cli": (),
    "openai": ("base_url", "model"),
}


@dataclass(frozen=True)
class ProviderConfig:
    """One named provider: its kind and its settings, never a secret value."""

    name: str
    kind: str
    settings: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form; settings hold names (profile, variable), never tokens."""
        return {"name": self.name, "kind": self.kind, **dict(self.settings)}


@dataclass(frozen=True)
class AIConfig:
    """The configured providers and the default one."""

    providers: Mapping[str, ProviderConfig] = field(default_factory=dict)
    default: str | None = None

    def select(self, name: str | None = None) -> ProviderConfig:
        """Return the named provider, else the default, else the only one."""
        chosen = name or self.default or (next(iter(self.providers)) if len(self.providers) == 1 else None)
        if chosen is None:
            msg = "no AI provider selected: set [ai] default in bricksmith.toml or pass --provider"
            raise ConfigError(msg)
        if chosen not in self.providers:
            known = ", ".join(sorted(self.providers)) or "none configured"
            msg = f"that AI provider is not configured (configured: {known})"
            raise ConfigError(msg)
        return self.providers[chosen]


def _provider(name: str, data: object) -> ProviderConfig:
    where = f"{PROJECT_FILE}: [ai.providers.{name}]"
    if not isinstance(data, dict):
        msg = f"{where} must be a table"
        raise ConfigError(msg)
    settings = dict(data)
    kind = settings.pop("kind", None)
    if kind not in KINDS:
        msg = f"{where} kind must be one of {', '.join(sorted(KINDS))}"
        raise ConfigError(msg)
    allowed = KINDS[kind]
    for key, value in settings.items():
        if key not in allowed:
            msg = f"{where} has unknown key {key!r} for kind {kind!r}"
            raise ConfigError(msg)
        if not isinstance(value, allowed[key]) or isinstance(value, bool):
            msg = f"{where} {key} has the wrong type"
            raise ConfigError(msg)
    for key in REQUIRED[kind]:
        if key not in settings:
            msg = f"{where} needs {key}"
            raise ConfigError(msg)
    return ProviderConfig(name=name, kind=kind, settings=settings)


def parse_ai_config(data: Mapping[str, Any]) -> AIConfig:
    """Parse the ``[ai]`` table of an already loaded ``bricksmith.toml``."""
    table = data.get("ai", {})
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [ai] must be a table"
        raise ConfigError(msg)
    unknown = set(table) - {"default", "providers"}
    if unknown:
        msg = f"{PROJECT_FILE}: [ai] has unknown keys: {', '.join(sorted(unknown))}"
        raise ConfigError(msg)
    raw = table.get("providers", {})
    if not isinstance(raw, dict):
        msg = f"{PROJECT_FILE}: [ai.providers] must be a table"
        raise ConfigError(msg)
    providers = {name: _provider(name, value) for name, value in raw.items()}
    default = table.get("default")
    if default is not None and (not isinstance(default, str) or default not in providers):
        msg = f"{PROJECT_FILE}: [ai] default must name a configured provider"
        raise ConfigError(msg)
    return AIConfig(providers=providers, default=default)


def load_ai_config(root: Path | str = ".") -> AIConfig:
    """Read ``[ai]`` from ``bricksmith.toml`` under ``root``; a missing file or table yields no providers."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return AIConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    return parse_ai_config(data)


def make_provider(config: ProviderConfig, *, profile: str | None = None) -> ChatProvider:
    """Build the provider; ``profile`` overrides a Databricks provider's profile."""
    settings = dict(config.settings)
    if config.kind == "databricks":
        from bricksmith.ai.databricks import DatabricksGatewayProvider  # noqa: PLC0415

        chosen = profile or settings.pop("profile", None)
        settings.pop("profile", None)
        return DatabricksGatewayProvider(chosen or "", name=config.name, **settings)
    if config.kind == "claude-cli":
        from bricksmith.ai.claude_cli import ClaudeSubscriptionProvider  # noqa: PLC0415

        return ClaudeSubscriptionProvider(name=config.name, **settings)
    from bricksmith.ai.openai_compat import OpenAICompatibleProvider  # noqa: PLC0415

    base_url = settings.pop("base_url")
    return OpenAICompatibleProvider(base_url, name=config.name, **settings)
