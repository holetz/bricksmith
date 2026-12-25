"""The ``[portal]`` table of ``bricksmith.toml``: the profile, warehouse, panels, refresh and brand of the portal.

The profile is explicit and never ``DEFAULT`` (a portal must not follow whatever the machine's default workspace is).
An unknown key is refused so a typo is not silently ignored. Command-line flags override the table
(:func:`with_flags`); a missing file or table yields the defaults.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError
from bricksmith.portal import brand as brands
from bricksmith.portal.panel import WrongSetting

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

PROJECT_FILE = "bricksmith.toml"
DEFAULT_REFRESH_SECONDS = 60
MIN_REFRESH_SECONDS = 5
_KEYS = ("profile", "warehouse", "panels", "refresh_seconds", "notifications", "brand")


@dataclass(frozen=True)
class PortalConfig:
    """The portal's settings; ``panels`` ``None`` shows every registered panel."""

    profile: str | None = None
    warehouse: str | None = None
    panels: tuple[str, ...] | None = None
    refresh_seconds: int = DEFAULT_REFRESH_SECONDS
    #: Whether the desktop tray raises alerts (the shell reads it; the portal only stores and validates it).
    notifications: bool = True
    #: ``[portal.brand]`` as declared (:mod:`bricksmith.portal.brand`).
    brand: brands.BrandConfig = field(default_factory=brands.BrandConfig)
    #: The declared logo's content, read by :func:`load`; ``None`` without a logo or without a project to read.
    logo: brands.Logo | None = field(default=None, repr=False)
    #: Sub-tables a panel owns (``[portal.monitoring]``), by name; the panel validates its own.
    tables: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Refuse the ``DEFAULT`` profile and a refresh below the minimum."""
        if self.profile is not None and self.profile.strip().upper() == "DEFAULT":
            msg = "[portal] profile must name an explicit Databricks profile, never DEFAULT"
            raise ConfigError(msg)
        if self.refresh_seconds < MIN_REFRESH_SECONDS:
            msg = f"[portal] refresh_seconds must be at least {MIN_REFRESH_SECONDS}"
            raise ConfigError(msg)

    def payload(self) -> dict[str, Any]:
        """Return the settings the shell may show (the profile's name only, never a credential)."""
        return {
            "profile": self.profile,
            "warehouse": self.warehouse,
            "panels": list(self.panels) if self.panels is not None else None,
            "refresh_seconds": self.refresh_seconds,
            "notifications": self.notifications,
            "brand": {"name": self.brand.name, "accent": self.brand.accent, "logo": self.brand.logo},
        }


def _text(table: dict[str, Any], key: str) -> str | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        msg = f"{PROJECT_FILE}: [portal] {key} must be a non-empty string"
        raise ConfigError(msg)
    return value.strip()


def load(project: Path) -> PortalConfig:
    """Read ``[portal]`` from ``project/bricksmith.toml``; a missing file or table yields the defaults.

    A declared logo is read and checked here (:func:`bricksmith.portal.brand.read_logo`), so a bad one stops the start.
    """
    path = project / PROJECT_FILE
    if not path.is_file():
        return PortalConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{path}: {error}"
        raise ConfigError(msg) from None
    config = from_data(data)
    if config.brand.logo is None:
        return config
    return replace(config, logo=brands.read_logo(project, config.brand.logo))


def from_data(data: dict[str, Any]) -> PortalConfig:
    """Read ``[portal]`` from an already parsed ``bricksmith.toml``; no table yields the defaults."""
    table = data.get("portal", {})
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [portal] must be a table"
        raise ConfigError(msg)
    tables = {k: v for k, v in table.items() if k not in _KEYS and isinstance(v, dict)}
    unknown = sorted(set(table) - set(_KEYS) - set(tables))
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
    notifications = table.get("notifications", True)
    if not isinstance(notifications, bool):
        msg = f"{PROJECT_FILE}: [portal] notifications must be true or false"
        raise ConfigError(msg)
    return PortalConfig(
        profile=_text(table, "profile"),
        warehouse=_text(table, "warehouse"),
        panels=tuple(panels) if panels is not None else None,
        refresh_seconds=refresh,
        notifications=notifications,
        brand=brands.parse(table.get("brand")),
        tables=tables,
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


def profile_state(config: PortalConfig) -> str:
    """Return ``unset``, ``set``, ``wrong`` (this machine has no such profile) or ``unread`` (not checked)."""
    from bricksmith.env import UnreadableConfigError, require_profile_defined  # noqa: PLC0415 - loaded where used

    if not config.profile:
        return "unset"
    try:
        require_profile_defined(config.profile, os.environ)
    except UnreadableConfigError:
        return "unread"
    except ConfigError:
        return "wrong"
    return "set"


def shown_profile(config: PortalConfig) -> str | None:
    """Return the profile's name when this machine has it, else ``None``: any other text may be a secret by mistake."""
    return config.profile if profile_state(config) == "set" else None


def wrong_profile(config: PortalConfig) -> WrongSetting | None:
    """Return why the declared profile is wrong (no such profile on this machine), or ``None``; it asks no workspace.

    For a panel that would answer without the profile, or name another setting as missing and hide the wrong one.
    """
    state = profile_state(config)
    if state == "unread":
        return WrongSetting(
            "[portal] profile could not be checked: the Databricks configuration file could not be read"
        )
    if state == "wrong":
        return WrongSetting("[portal] profile must name a profile of this machine's Databricks configuration file")
    return None


__all__ = [
    "DEFAULT_REFRESH_SECONDS",
    "PROJECT_FILE",
    "PortalConfig",
    "from_data",
    "load",
    "profile_state",
    "shown_profile",
    "with_flags",
    "wrong_profile",
]
