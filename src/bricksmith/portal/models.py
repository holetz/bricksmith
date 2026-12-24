"""The Models panel's reads: registered models of the configured scopes, their versions, aliases and review records.

Everything goes through :class:`bricksmith.mlops.store.ModelStore` (aliases, versions, review events and alias history
are the tags bricksmith's promotion flow writes); the only new call is the listing, because Unity Catalog's
``search_registered_models`` takes no filter: the reader pages through the results (bounded) and keeps the names under
the configured ``catalog.schema.`` prefixes. Settings come from ``[portal.models]`` (``scopes``) beside ``[portal]``
``profile``; nothing talks to a workspace until a read is asked.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.portal.panel import WrongSetting

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.mlops.store import ModelStore
    from bricksmith.portal.config import PortalConfig

TABLE = "models"
KEYS = ("scopes",)
MAX_MODELS = 200
MAX_PAGES = 20
NOT_CONFIGURED = "not configured"


@dataclass(frozen=True)
class Settings:
    """The ``[portal.models]`` table, checked."""

    scopes: tuple[str, ...]


def settings_of(config: PortalConfig) -> Settings | str:
    """Return the checked settings, or the reason the panel cannot work in this project."""
    table = config.tables.get(TABLE, {})
    unknown = sorted(set(table) - set(KEYS))
    if unknown:
        return WrongSetting(f"[portal.models] has unknown keys: {', '.join(unknown)} (known: {', '.join(KEYS)})")
    scopes = table.get("scopes")
    if scopes is None:
        return "no scopes: set [portal.models] scopes to a list of catalog.schema names"
    if (
        not isinstance(scopes, list)
        or not scopes
        or not all(
            isinstance(s, str) and s.count(".") == 1 and all(part.strip() for part in s.split(".")) for s in scopes
        )
    ):
        return WrongSetting(f"[portal.models] scopes must be a list of catalog.schema names, not {scopes!r}")
    return Settings(tuple(s.strip() for s in scopes))


def unavailable(config: PortalConfig, *, on_behalf_of_ok: bool = False) -> str | None:
    """Return why the panel cannot work (``None`` when it can); locally a profile is also required."""
    found = settings_of(config)
    if isinstance(found, str):
        return found
    if not config.profile and not on_behalf_of_ok:
        return "no profile: set [portal] profile to an explicit Databricks profile"
    return None


class Registry(Protocol):
    """What the panel reads: the registered models of some scopes and one model's versions and records."""

    def models(self, scopes: tuple[str, ...]) -> tuple[list[dict[str, Any]], bool]:
        """Return the models under ``scopes`` and whether the listing was cut short."""
        ...

    def detail(self, name: str) -> dict[str, Any] | None:
        """Return one model's versions with their review events, or ``None`` when it does not exist."""
        ...


class StoreRegistry:
    """The registry over a :class:`ModelStore` (the real one, or one over an in-memory fake client)."""

    def __init__(self, store: ModelStore) -> None:
        """Keep the store."""
        self.store = store

    def models(self, scopes: tuple[str, ...]) -> tuple[list[dict[str, Any]], bool]:
        """List the models whose name sits under one of ``scopes``, newest registrations unordered, capped."""
        prefixes = tuple(f"{s}." for s in scopes)
        found: list[dict[str, Any]] = []
        token: str | None = None
        cut = False
        for page in range(MAX_PAGES):
            kwargs: dict[str, Any] = {"page_token": token} if token else {}
            result = self.store.client.search_registered_models(**kwargs)
            for item in result:
                name = str(item.name)
                if name.startswith(prefixes):
                    found.append(self._row(name, item))
                if len(found) >= MAX_MODELS:
                    return sorted(found, key=lambda r: r["name"]), True
            token = getattr(result, "token", None)
            if not token:
                break
            cut = page == MAX_PAGES - 1
        return sorted(found, key=lambda r: r["name"]), cut

    def _row(self, name: str, item: Any) -> dict[str, Any]:  # noqa: ANN401 - an MLflow RegisteredModel or a fake
        aliases = {a: int(v) for a, v in sorted(dict(getattr(item, "aliases", None) or {}).items())}
        versions = sorted(int(v.version) for v in self.store.client.search_model_versions(f"name = '{name}'"))
        return {
            "name": name,
            "aliases": aliases,
            "versions": len(versions),
            "latest": versions[-1] if versions else None,
        }

    def detail(self, name: str) -> dict[str, Any] | None:
        """Return the versions (state, aliases, newest review events) and the alias history of ``name``."""
        if self.store.registered(name) is None:
            return None
        aliases = self.store.aliases(name)
        return {
            "name": name,
            "aliases": aliases,
            "versions": [
                {**v.to_dict(), "events": self.store.events(name, v.version)}
                for v in reversed(self.store.versions(name))
            ],
            "history": {a: self.store.history(name, a) for a in aliases},
        }


def monitoring_states(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Return the model-monitoring state word per model name (from :func:`bricksmith.portal.monitoring.entities`)."""
    heavier = ("ok", "unknown", "attention", "critical")  # one unjudged version keeps the model from reading ok
    states: dict[str, str] = {}
    for row in rows:
        name, state = str(row.get("name") or ""), str(row.get("state") or "unknown")
        if name and (name not in states or heavier.index(state) > heavier.index(states[name])):
            states[name] = state
    return states


def monitoring_for(name: str, states: Mapping[str, str] | None) -> str:
    """Return the monitoring state of the registered model ``name`` (full name, else its last segment)."""
    if states is None:
        return NOT_CONFIGURED
    return states.get(name) or states.get(name.rsplit(".", 1)[-1]) or "unknown"


def with_monitoring(models: list[dict[str, Any]], states: Mapping[str, str] | None) -> list[dict[str, Any]]:
    """Return ``models`` with a ``monitoring`` word each."""
    return [{**m, "monitoring": monitoring_for(m["name"], states)} for m in models]


def review_text(name: str, detail: Mapping[str, Any] | None, reason: str) -> tuple[str, str]:
    """Return the ``(title, problem)`` of the spec that asks for a review of ``name``."""
    lines = [f"A person asked for a review of the registered model `{name}` from the portal's Models screen."]
    if reason:
        lines += ["", f"Reason: {reason}"]
    if detail:
        aliases = ", ".join(f"{a} -> v{v}" for a, v in detail["aliases"].items()) or "none"
        versions = detail["versions"]
        lines += ["", f"Aliases: {aliases}.", f"Versions: {len(versions)}, newest v{versions[0]['version']}."]
    lines += ["", "Decide whether to retrain, promote, roll back or retire; nothing was changed by the request."]
    return f"Review model {name}", "\n".join(lines)


__all__ = [
    "KEYS", "MAX_MODELS", "NOT_CONFIGURED", "TABLE", "Registry", "Settings", "StoreRegistry", "monitoring_for",
    "monitoring_states", "review_text", "settings_of", "unavailable", "with_monitoring",
]  # fmt: skip
