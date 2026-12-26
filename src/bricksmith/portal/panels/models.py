"""The ``models`` panel (data): Unity Catalog registered models, their versions, aliases and review records.

Read-only over the registry: the screen never retrains, promotes or moves an alias. The one write, ``review``, captures
a spec asking a person to review a model. Settings: ``[portal.models] scopes`` (a list of ``catalog.schema``) and the
explicit ``[portal] profile``; the monitoring state per model is joined from the model-monitoring panel's operations
when ``[portal.monitoring]`` is configured, and reads ``not configured`` otherwise.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.portal import models
from bricksmith.portal.panel import Action, Panel, Summary, WrongSetting
from bricksmith.portal.shown import clean
from bricksmith.portal.work.forms import Forms

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.models import Registry
    from bricksmith.portal.panel import PortalContext, Read
    from bricksmith.portal.work.source import WorkSource

MAX_REASON = 2_000


def _build_registry(ctx: PortalContext) -> Registry:
    """Return the registry of the explicit profile (MLflow loads here, never at import)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.context import ExecutionContext  # noqa: PLC0415
    from bricksmith.mlops.store import ModelStore  # noqa: PLC0415

    return models.StoreRegistry(
        ModelStore.from_clients(Clients(ExecutionContext("portal", profile=ctx.config.profile)))
    )


def _build_sdk_registry(ctx: PortalContext) -> Registry:
    """Return the registry of the caller's forwarded token, read through the SDK (MLflow cannot carry it)."""
    from bricksmith.mlops.store import ModelStore  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.portal.models_sdk import SdkRegistryClient  # noqa: PLC0415
    from bricksmith.portal.panels.bi import workspace_client  # noqa: PLC0415

    return models.StoreRegistry(ModelStore(SdkRegistryClient(workspace_client(ctx))))


def _monitoring_states(ctx: PortalContext) -> dict[str, str] | None:
    """Return the model-monitoring state per model, or ``None`` when monitoring is not configured.

    A monitoring read that fails or a wrong monitoring table answers no state at all, so every model reads ``unknown``
    and none is hidden.
    """
    from bricksmith.portal import monitoring  # noqa: PLC0415 - kept off the import path of the root

    reason = monitoring.unavailable(ctx.config, on_behalf_of_ok=ctx.token is not None)
    if reason is not None:
        return {} if isinstance(reason, WrongSetting) else None
    try:
        return models.monitoring_states(monitoring.entities("model", monitoring.operations(ctx, "model").status()))
    except Exception:  # noqa: BLE001 - monitoring being down never hides the registry
        return {}


class Models(Panel):
    """The registered models of the project's scopes."""

    id = "models"
    title = "Models"
    section = "mlops"
    order = 10
    icon = "cube"
    screen = Path(__file__).parent.parent / "static" / "screens" / "models.js"
    source = "Unity Catalog model registry (MLflow) and bricksmith promotion records"
    cli = "bricksmith model --help  (registry views: aliases, versions, promotion plans)"

    def __init__(
        self,
        registry: Registry | None = None,
        states: Callable[[PortalContext], dict[str, str] | None] = _monitoring_states,
        work: Callable[[PortalContext], WorkSource] | None = None,
    ) -> None:
        """Use ``registry`` (tests) or build the profile's own on first use; ``states`` and ``work`` are injectable."""
        self._registry = registry
        self._states = states
        self._work = work
        self._forms = Forms()

    def registry(self, ctx: PortalContext) -> Registry:
        """Return the registry: the caller's own SDK reads on behalf of a user, else the profile's, built once."""
        if self._registry is not None:
            return self._registry
        if ctx.token is not None:  # a process-wide cache here would serve the first caller's permissions to all
            return _build_sdk_registry(ctx)
        self._registry = _build_registry(ctx)
        return self._registry

    def work(self, ctx: PortalContext) -> WorkSource:
        """Return the work source of the project."""
        if self._work is not None:
            return self._work(ctx)
        from bricksmith.portal.work.factory import open_work_source  # noqa: PLC0415 - loaded where used

        return open_work_source(ctx.project)

    def available(self, ctx: PortalContext) -> str | None:
        """Return the missing setting, or ``None``; an injected registry needs only the scopes."""
        if self._registry is not None:
            found = models.settings_of(ctx.config)
            return found if isinstance(found, str) else None
        return models.unavailable(ctx.config, on_behalf_of_ok=ctx.token is not None)

    def _scopes(self, ctx: PortalContext) -> tuple[str, ...]:
        found = models.settings_of(ctx.config)
        if isinstance(found, str):
            raise Refused(422, found)
        return found.scopes

    def _listing(self, ctx: PortalContext) -> tuple[list[dict[str, Any]], bool]:
        rows, cut = self.registry(ctx).models(self._scopes(ctx))
        return models.with_monitoring(rows, self._states(ctx)), cut

    def summary(self, ctx: PortalContext) -> Summary:
        """Critical when a model's monitoring is red, attention when yellow, else ok.

        ``unknown`` when none is judged, or when the list was cut and what was read holds no alert: a model outside it
        may have one. Without monitoring the registry is all there is to read, and the text says so. A count over part
        of the models is a floor, and a floor of none is left out.
        """
        rows, cut = self._listing(ctx)
        words = [r["monitoring"] for r in rows if r["monitoring"] != models.NOT_CONFIGURED]
        unjudged = words.count("unknown")
        red = sum(r["monitoring"] == "critical" for r in rows)
        yellow = sum(r["monitoring"] == "attention" for r in rows)
        quiet = "unknown" if cut or (words and unjudged == len(words)) else "ok"
        state = "critical" if red else "attention" if yellow else quiet
        versions = sum(r["versions"] for r in rows)
        text = f"{f'only {len(rows)} models are listed' if cut else f'{len(rows)} models'}, {versions} versions"
        if words:
            floor = "at least " if cut or unjudged else ""
            counts = [f"{floor}{n} {word}" for n, word in ((red, "red"), (yellow, "yellow")) if n or not floor]
            counts += [f"{unjudged} with no judged monitoring state"] if unjudged else []
            text += f": {', '.join(counts) or 'no alert among them'}"
        elif rows:
            text += ": monitoring not configured"
        return Summary(state, 0, text, self.source)

    def reads(self) -> Mapping[str, Read]:
        """Two reads: ``list`` and ``detail`` (``?name=``)."""
        return {"list": self.list, "detail": self.detail}

    def list(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the models with aliases, version counts and the monitoring state; ``truncated`` when capped."""
        from bricksmith.portal.work.refusals import writes_off  # noqa: PLC0415 - loaded where used

        rows, cut = self._listing(ctx)
        off = writes_off(ctx)
        return {
            **({"writes_off": off} if off else {}),
            "models": rows,
            "truncated": cut,
            "scopes": clean(self._scopes(ctx)),
            "monitoring": any(r["monitoring"] != models.NOT_CONFIGURED for r in rows),
        }

    def detail(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return one model's versions, review events and alias history (404 for a name outside the scopes)."""
        name = query.get("name", "").strip()
        scopes = self._scopes(ctx)
        if not name.startswith(tuple(f"{s}." for s in scopes)):
            raise Refused(404, "that model is outside the configured scopes")
        found = self.registry(ctx).detail(name)
        if found is None:
            raise Refused(404, "no such registered model")
        states = self._states(ctx)
        return {**found, "monitoring": models.monitoring_for(name, states)}

    def describe(self, ctx: PortalContext) -> dict[str, Any]:
        """Return the declaration; in a Databricks App this panel offers no write."""
        from bricksmith.portal.work.refusals import writes_off  # noqa: PLC0415 - loaded where used

        found = super().describe(ctx)
        if writes_off(ctx):
            found["writes"] = []
        return found

    def writes(self) -> Mapping[str, Action]:
        """``review`` needs an operator; a form sent twice is written once."""
        return {"review": Action(self._forms.keyed("review", self.review))}

    def review(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Capture a spec asking for a review of ``name``; nothing in the registry changes."""
        from bricksmith.portal.work.refusals import refuse_in_app, refuse_write  # noqa: PLC0415 - loaded where used

        refuse_in_app(ctx)
        name = body.get("name")
        reason = body.get("reason", "")
        if not isinstance(name, str) or not name.strip():
            raise Refused(422, "name is required")
        if not isinstance(reason, str) or len(reason) > MAX_REASON:
            raise Refused(422, f"reason must be text of at most {MAX_REASON} characters")
        if ctx.extras.get("read_only") or ctx.role == "viewer":
            raise Refused(403, "writes are unavailable here")
        name = name.strip()
        found = self.detail(ctx, {"name": name})
        title, problem = models.review_text(name, found, " ".join(reason.split()))
        try:
            done = self.work(ctx).capture(title, problem)
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_write(error)
        return {"ok": done.ok, "spec": done.spec_id}


PANEL = Models()
