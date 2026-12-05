"""The ``[portal]`` table of ``bricksmith.toml``: the profile, warehouse, panels and refresh the portal starts with.

The profile is explicit and never ``DEFAULT`` (a portal must not follow whatever the machine's default workspace is).
An unknown key is refused so a typo is not silently ignored. Command-line flags override the table
(:func:`with_flags`); a missing file or table yields the defaults.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

PROJECT_FILE = "bricksmith.toml"
DEFAULT_REFRESH_SECONDS = 60
MIN_REFRESH_SECONDS = 5
_KEYS = ("profile", "warehouse", "panels", "refresh_seconds", "assistant")
_ASSISTANT_KEYS = ("max_tokens", "budget_tokens", "timeout_seconds")


@dataclass(frozen=True)
class PortalConfig:
    """The portal's settings; ``panels`` ``None`` shows every registered panel."""

    profile: str | None = None
    warehouse: str | None = None
    panels: tuple[str, ...] | None = None
    refresh_seconds: int = DEFAULT_REFRESH_SECONDS
    #: ``[portal.assistant]``: the drawer's caps (``max_tokens``, ``budget_tokens``, ``timeout_seconds``).
    assistant: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Refuse the ``DEFAULT`` profile and a refresh below the minimum."""
        if self.profile is not None and self.profile.strip().upper() == "DEFAULT":
            msg = "[portal] profile must name an explicit Databricks profile, never DEFAULT"
            raise ConfigError(msg)
        if self.refresh_seconds < MIN_REFRESH_SECONDS:
            msg = f"[portal] refresh_seconds must be at least {MIN_REFRESH_SECONDS}, got {self.refresh_seconds}"
            raise ConfigError(msg)

    def payload(self) -> dict[str, Any]:
        """Return the settings the shell may show (the profile's name only, never a credential)."""
        return {
            "profile": self.profile,
            "warehouse": self.warehouse,
            "panels": list(self.panels) if self.panels is not None else None,
            "refresh_seconds": self.refresh_seconds,
        }


def _text(table: dict[str, Any], key: str) -> str | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        msg = f"{PROJECT_FILE}: [portal] {key} must be a non-empty string"
        raise ConfigError(msg)
    return value.strip()


def _assistant(table: object) -> dict[str, float]:
    """Return the validated ``[portal.assistant]`` caps (positive numbers); an unknown key is refused."""
    if table is None:
        return {}
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [portal.assistant] must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - set(_ASSISTANT_KEYS))
    if unknown:
        known = ", ".join(_ASSISTANT_KEYS)
        msg = f"{PROJECT_FILE}: [portal.assistant] has unknown keys: {', '.join(unknown)} (known: {known})"
        raise ConfigError(msg)
    for key, value in table.items():
        if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
            msg = f"{PROJECT_FILE}: [portal.assistant] {key} must be a positive number"
            raise ConfigError(msg)
    return dict(table)


def load(project: Path) -> PortalConfig:
    """Read ``[portal]`` from ``project/bricksmith.toml``; a missing file or table yields the defaults."""
    path = project / PROJECT_FILE
    if not path.is_file():
        return PortalConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{path}: {error}"
        raise ConfigError(msg) from None
    table = data.get("portal", {})
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [portal] must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - set(_KEYS))
    if unknown:
        msg = f"{PROJECT_FILE}: [portal] has unknown keys: {', '.join(unknown)} (known: {', '.join(_KEYS)})"
        raise ConfigError(msg)
    panels = table.get("panels")
    if panels is not None and (not isinstance(panels, list) or not all(isinstance(p, str) and p for p in panels)):
        msg = f"{PROJECT_FILE}: [portal] panels must be a list of panel ids"
        raise ConfigError(msg)
    refresh = table.get("refresh_seconds", DEFAULT_REFRESH_SECONDS)
    if not isinstance(refresh, int) or isinstance(refresh, bool):
        msg = f"{PROJECT_FILE}: [portal] refresh_seconds must be an integer"
        raise ConfigError(msg)
    return PortalConfig(
        assistant=_assistant(table.get("assistant")),
        profile=_text(table, "profile"),
        warehouse=_text(table, "warehouse"),
        panels=tuple(panels) if panels is not None else None,
        refresh_seconds=refresh,
    )


def with_flags(
    config: PortalConfig,
    *,
    profile: str | None = None,
    warehouse: str | None = None,
    panels: Iterable[str] | None = None,
    refresh_seconds: int | None = None,
) -> PortalConfig:
    """Return ``config`` with every flag that was given overriding its table value."""
    changes: dict[str, Any] = {}
    if profile:
        changes["profile"] = profile
    if warehouse:
        changes["warehouse"] = warehouse
    if panels:
        changes["panels"] = tuple(panels)
    if refresh_seconds is not None:
        changes["refresh_seconds"] = refresh_seconds
    return replace(config, **changes) if changes else config


__all__ = ["DEFAULT_REFRESH_SECONDS", "PROJECT_FILE", "PortalConfig", "load", "with_flags"]
