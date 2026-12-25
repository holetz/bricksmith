"""The ``bi`` panel (data): the project's declared AI/BI dashboards with source-table freshness, and semantic models.

Settings, in ``bricksmith.toml``::

    [portal.bi]
    dashboards = ["Sales overview"]          # display names or ids; only these are listed
    stale_hours = 24                         # a source table older than this is stale

    [portal.bi.semantic]                     # optional: a semantic model refresh provider
    provider = "powerbi"
    workspace_id = "…"
    models = ["<dataset id>"]
    tenant_id = "…"
    client_id = "…"
    client_secret_env = "POWERBI_CLIENT_SECRET"      # or: secret_scope = "…" and secret_key = "…"

The panel is read-only except ``refresh`` (role ``operator``), which asks the provider to refresh one declared model:
an already-running refresh answers a warning, not an error. Nothing talks to a workspace or a provider until a read, the
summary or the inbox asks.
"""

from __future__ import annotations

import base64
import hashlib
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.errors import ConfigError
from bricksmith.portal.bi.dashboards import DEFAULT_STALE_HOURS, catalog
from bricksmith.portal.bi.semantic import AlreadyRunning, SemanticError
from bricksmith.portal.panel import Action, InboxItem, Link, Panel, Summary, WrongSetting, heaviest

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.bi.semantic import SemanticModelRefresh
    from bricksmith.portal.panel import PortalContext, Read

TABLE = "bi"
_KEYS = ("dashboards", "stale_hours", "semantic")
_SEMANTIC_KEYS = (
    "provider", "workspace_id", "models", "tenant_id", "client_id", "client_secret_env", "secret_scope", "secret_key",
)  # fmt: skip
_PROVIDERS = ("powerbi",)
_MAX_CLIENTS = 16
_CLIENTS: dict[tuple[Any, ...], Any] = {}

type WorkspaceFactory = Callable[[PortalContext], Any]
type SemanticFactory = Callable[[PortalContext, Settings], SemanticModelRefresh]


@dataclass(frozen=True)
class Semantic:
    """The ``[portal.bi.semantic]`` table, checked."""

    provider: str
    workspace_id: str
    models: tuple[str, ...]
    tenant_id: str
    client_id: str
    secret_env: str | None = None
    secret_scope: str | None = None
    secret_key: str | None = None


@dataclass(frozen=True)
class Settings:
    """The ``[portal.bi]`` table, checked."""

    dashboards: tuple[str, ...] = ()
    stale_hours: float = DEFAULT_STALE_HOURS
    semantic: Semantic | None = None


def _strings(table: dict[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        msg = f"{where} {key} must be a list of non-empty strings"
        raise ConfigError(msg)
    return tuple(v.strip() for v in value)


def _text(table: dict[str, Any], key: str, where: str, *, required: bool = True) -> str | None:
    value = table.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        msg = f"{where} {key} must be a non-empty string"
        raise ConfigError(msg)
    return value.strip()


def _semantic(table: dict[str, Any]) -> Semantic:
    where = "[portal.bi.semantic]"
    unknown = sorted(set(table) - set(_SEMANTIC_KEYS))
    if unknown:
        msg = f"{where} has unknown keys: {', '.join(unknown)} (known: {', '.join(_SEMANTIC_KEYS)})"
        raise ConfigError(msg)
    provider = _text(table, "provider", where) or ""
    if provider not in _PROVIDERS:
        msg = f"{where} provider must be one of {', '.join(_PROVIDERS)}"
        raise ConfigError(msg)
    env = _text(table, "client_secret_env", where, required=False)
    scope = _text(table, "secret_scope", where, required=False)
    key = _text(table, "secret_key", where, required=False)
    if env is None and not (scope and key):
        msg = f"{where} needs client_secret_env, or secret_scope and secret_key, for the service principal's secret"
        raise ConfigError(msg)
    models = _strings(table, "models", where)
    if not models:
        msg = f"{where} models must list at least one dataset id"
        raise ConfigError(msg)
    return Semantic(
        provider, _text(table, "workspace_id", where) or "", models, _text(table, "tenant_id", where) or "",
        _text(table, "client_id", where) or "", env, scope, key,
    )  # fmt: skip


def settings_of(ctx: PortalContext) -> Settings:
    """Read ``[portal.bi]``; refuse an unknown key or a malformed value with a :class:`ConfigError`."""
    table = ctx.config.tables.get(TABLE, {})
    unknown = sorted(set(table) - set(_KEYS))
    if unknown:
        msg = f"[portal.bi] has unknown keys: {', '.join(unknown)} (known: {', '.join(_KEYS)})"
        raise ConfigError(msg)
    stale = table.get("stale_hours", DEFAULT_STALE_HOURS)
    if isinstance(stale, bool) or not isinstance(stale, int | float) or not 0 < stale < math.inf:
        msg = "[portal.bi] stale_hours must be a positive number"
        raise ConfigError(msg)
    semantic = table.get("semantic")
    if semantic is not None and not isinstance(semantic, dict):
        msg = "[portal.bi] semantic must be a table"
        raise ConfigError(msg)
    return Settings(
        _strings(table, "dashboards", "[portal.bi]"),
        float(stale),
        _semantic(semantic) if semantic is not None else None,
    )


def _places(semantic: Semantic | None) -> dict[str, str]:
    """Return every declared model by its place, which stands for it while the provider gives no name."""
    declared = semantic.models if semantic else ()
    return {f"entry {n} of [portal.bi.semantic] models": model for n, model in enumerate(declared, 1)}


def _bounded(key: tuple[Any, ...], build: Callable[[], Any]) -> Any:  # noqa: ANN401 - a client
    if key not in _CLIENTS:
        if len(_CLIENTS) >= _MAX_CLIENTS:
            _CLIENTS.clear()
        _CLIENTS[key] = build()
    return _CLIENTS[key]


def workspace_client(ctx: PortalContext) -> Any:  # noqa: ANN401 - a WorkspaceClient
    """Build the workspace client: the explicit profile locally, the caller's own token under a Databricks App."""
    from bricksmith.clients import import_extra  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.env import require_profile_defined  # noqa: PLC0415 - loaded where used

    sdk = import_extra("databricks.sdk", "portal")
    if ctx.token is not None:
        host = os.environ.get("DATABRICKS_HOST", "")
        digest = hashlib.sha256(ctx.token.encode()).hexdigest()
        return _bounded(
            ("token", host, digest), lambda: sdk.WorkspaceClient(host=host, token=ctx.token, auth_type="pat")
        )
    profile = ctx.config.profile or ""
    require_profile_defined(profile, os.environ)
    return _bounded(("profile", profile), lambda: sdk.WorkspaceClient(profile=profile))


def semantic_provider(ctx: PortalContext, settings: Settings) -> SemanticModelRefresh:
    """Build the declared provider; the secret is read when a request needs a token, never earlier."""
    from bricksmith.portal.bi.powerbi import PowerBI  # noqa: PLC0415 - loaded where used

    declared = settings.semantic
    if declared is None:
        msg = "no [portal.bi.semantic] declared"
        raise ConfigError(msg)

    def secret() -> str:
        if declared.secret_env:
            value = os.environ.get(declared.secret_env, "")
            if not value:
                msg = "the environment variable that [portal.bi.semantic] client_secret_env names is not set"
                raise SemanticError(msg)
            return value
        client = workspace_client(ctx)
        found = client.secrets.get_secret(declared.secret_scope, declared.secret_key).value or ""
        return base64.b64decode(found).decode()

    key = ("powerbi", declared, ctx.config.profile, ctx.token and hashlib.sha256(ctx.token.encode()).hexdigest())
    return _bounded(
        key,
        lambda: PowerBI(
            workspace_id=declared.workspace_id, model_ids=list(declared.models), tenant_id=declared.tenant_id,
            client_id=declared.client_id, secret=secret,
        ),
    )  # fmt: skip


class BI(Panel):
    """The project's dashboards and semantic models."""

    id = "bi"
    title = "BI"
    section = "bi"
    order = 10
    icon = "chart"
    links = (Link("", "Dashboards", "chart"), Link("models", "Model refresh", "refresh"))
    screen = Path(__file__).parent.parent / "static" / "screens" / "bi.js"
    source = (
        "AI/BI dashboards and Unity Catalog table updates of the workspace; the semantic model provider's refreshes"
    )
    cli = "databricks lakeview list --profile <profile>"

    def __init__(self, workspace: WorkspaceFactory | None = None, semantic: SemanticFactory | None = None) -> None:
        """Take the factories of the workspace client and the provider (tests pass fakes)."""
        self._workspace = workspace or workspace_client
        self._semantic = semantic or semantic_provider

    def available(self, ctx: PortalContext) -> str | None:
        """Say why when nothing is declared, or dashboards are declared with no profile and no provider is."""
        try:
            settings = settings_of(ctx)
        except ConfigError as error:
            return WrongSetting(error)
        if not settings.dashboards and settings.semantic is None:
            return "nothing declared: list dashboards in [portal.bi] dashboards or declare [portal.bi.semantic]"
        if not (settings.dashboards and (ctx.config.profile or ctx.token)) and settings.semantic is None:
            return "no profile: set [portal] profile to an explicit Databricks profile"
        return None

    def _dashboards(self, ctx: PortalContext, settings: Settings) -> dict[str, Any]:
        if not settings.dashboards:
            return {"reason": "no dashboards declared in [portal.bi] dashboards", "dashboards": [], "missing": []}
        if not (ctx.config.profile or ctx.token):
            return {"reason": "no profile: set [portal] profile", "dashboards": [], "missing": []}
        found = catalog(self._workspace(ctx), list(settings.dashboards), stale_hours=settings.stale_hours)
        # Nothing in the workspace has that name, so it may be a paste: tell the entry and never its text.
        gone = set(found["missing"])
        missing = [f"entry {n} of [portal.bi] dashboards" for n, d in enumerate(settings.dashboards, 1) if d in gone]
        return {"reason": "", **found, "missing": missing}

    def _models(self, ctx: PortalContext, settings: Settings) -> dict[str, Any]:
        if settings.semantic is None:
            return {"reason": "no [portal.bi.semantic] declared", "provider": "", "models": []}
        provider = self._semantic(ctx, settings)
        rows: list[dict[str, Any]] = []
        places = {model: place for place, model in _places(settings.semantic).items()}
        for model in provider.models():
            # a model the provider did not name may be a paste: tell the entry and never its text
            named = model.name != model.id
            place = places.get(model.id, "a model that is not declared")
            try:
                history = [h.payload() for h in provider.history(model.id)]
                error = ""
            except SemanticError as failure:
                history, error = [], str(failure)
            latest = history[0]["status"] if history else "unknown"
            state = {"completed": "fresh", "running": "running", "failed": "failed"}.get(latest, "unknown")
            rows.append({
                "id": model.id if named else place, "name": model.name if named else place, "state": state,
                "latest": latest, "history": history, "error": error,
            })  # fmt: skip
        return {"reason": "", "provider": provider.name, "models": rows}

    def _read(self, ctx: PortalContext) -> tuple[dict[str, Any], dict[str, Any]]:
        settings = settings_of(ctx)
        return self._dashboards(ctx, settings), self._models(ctx, settings)

    def summary(self, ctx: PortalContext) -> Summary:
        """Attention when a source table is stale or the latest refresh failed; running while a refresh runs.

        ``unknown`` when neither holds but a declared dashboard was not found or not asked for, or a source or a refresh
        history could not be read. A dashboard that was not found and a model whose history could not be read are named
        and wait for a person: the first may be stale and the second may have failed.
        """
        dashboards, models = self._read(ctx)
        stale = [d for d in dashboards["dashboards"] if d["state"] == "stale"]
        failed = [m for m in models["models"] if m["state"] == "failed"]
        running = [m for m in models["models"] if m["state"] == "running"]
        unread = [m["name"] for m in models["models"] if m["error"]]
        silent = [m for m in models["models"] if m["state"] == "unknown" and not m["error"]]
        unsure = [d for d in dashboards["dashboards"] if d["state"] == "unknown"]
        missing = dashboards["missing"]
        unset = dashboards["reason"] if settings_of(ctx).dashboards else ""
        partial = unread or silent or unsure or missing or unset
        states = ["attention" if stale or failed else "unknown" if partial else "ok"]
        states += ["running"] if running else []
        text = (
            f"{len(dashboards['dashboards'])} dashboards ({len(stale)} with stale data"
            f"{f', {len(unsure)} with a source that could not be read' if unsure else ''}"
            f"{f', {len(missing)} declared but not found: ' + ', '.join(missing) if missing else ''}"
            f"{f', the declared ones not read: {unset}' if unset else ''}), "
            f"{len(models['models'])} semantic models ({len(failed)} failed"
            f"{f', {len(unread)} could not be read: ' + ', '.join(unread) if unread else ''}"
            f"{f', {len(silent)} with no known latest refresh' if silent else ''})"
        )
        waiting = len(stale) + len(missing) + len(failed) + len(unread)
        return Summary(heaviest(states), waiting=waiting, text=text, source=self.source, partial=bool(unread or unsure))

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """Dashboards that are stale or were not found, and models whose latest refresh failed or could not be read."""
        dashboards, models = self._read(ctx)
        items = [
            InboxItem(
                self.id, f"dashboard:{d['id']}", f"{d['name']}: source data is stale", "attention", "#/bi", kind="stale"
            )
            for d in dashboards["dashboards"]
            if d["state"] == "stale"
        ]
        items += [
            InboxItem(self.id, f"missing:{name}", f"{name}: declared but not found", "unknown", "#/bi", "", "missing")
            for name in dashboards["missing"]
        ]
        items += [
            InboxItem(self.id, f"model:{m['id']}", f"{m['name']}: refresh failed", "attention", "#/bi", "", "failed")
            for m in models["models"]
            if m["state"] == "failed"
        ]
        items += [
            InboxItem(
                self.id, f"unread:{m['id']}", f"{m['name']}: refresh history could not be read", "unknown",
                "#/bi/models", "", "unread",
            )
            for m in models["models"]
            if m["error"]
        ]  # fmt: skip
        return items

    def reads(self) -> Mapping[str, Read]:
        """``catalog`` (dashboards) and ``semantic`` (models with history)."""
        return {
            "catalog": lambda ctx, _query: self._dashboards(ctx, settings_of(ctx)),
            "semantic": lambda ctx, _query: self._models(ctx, settings_of(ctx)),
        }

    def writes(self) -> Mapping[str, Action]:
        """``refresh``: ask the provider to refresh one declared model (operator)."""
        return {"refresh": Action(self._refresh, role="operator")}

    def _refresh(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        settings = settings_of(ctx)
        model = body.get("model")
        declared = settings.semantic.models if settings.semantic else ()
        chosen = _places(settings.semantic).get(model, model) if isinstance(model, str) else None
        if chosen is None or chosen not in declared:
            raise Refused(422, "model must be one of the declared semantic models")
        try:
            self._semantic(ctx, settings).trigger(chosen)
        except AlreadyRunning:
            return {"ok": True, "model": model, "warning": "a refresh is already running"}
        except SemanticError as error:
            raise Refused(502, str(error)) from None
        return {"ok": True, "model": model, "accepted": True}


PANEL = BI()
