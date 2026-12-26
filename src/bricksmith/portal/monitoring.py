"""The monitoring panels' shared work: settings, the monitors' operations, the mounted API, the summary and the inbox.

The monitoring app (:mod:`bricksmith.app`) already serves stability and model monitoring; the portal reuses it
instead of forking it. :func:`mount` returns the app's routes as a sub-application for ``/api/monitoring`` (the same
``register_routes`` the standalone app serves at ``/api``), built over the portal's access rules, so decisions, marks
and parameter proposals stay append-only rows signed by the caller with the roles of decision 0027. The screens call
that API; ``summary()`` and ``inbox()`` of the two panels read the same operations through :func:`status` and
:func:`waiting`.

Settings come from ``[portal.monitoring]`` (``scope``, ``stability_prefix``, ``model_prefix``, ``serving``,
``settings_table``, ``job``) beside ``[portal]`` ``profile`` and ``warehouse``. A missing key is a panel that is not
set up and a wrong one a panel that is not known, whatever else is missing; nothing here talks to a workspace until a
panel is asked something.

FastAPI loads inside :func:`mount`; the module imports without the ``portal`` extra.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import logging
import math
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bricksmith.errors import AuthConflictError, ConfigError, MissingExtraError, PlatformAuthError, ValidationError
from bricksmith.portal.config import wrong_profile
from bricksmith.portal.panel import NOT_READ, InboxItem, Summary, WrongSetting

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from bricksmith.monitor.operations import Operations
    from bricksmith.portal.config import PortalConfig
    from bricksmith.portal.panel import PortalContext
    from bricksmith.portal.server import Portal

TABLE = "monitoring"
API_PATH = "/api/monitoring"
KEYS = ("scope", "stability_prefix", "model_prefix", "serving", "settings_table", "job")
SOURCE = {"stability": "stability monitoring tables", "model": "model monitoring tables"}
ENTITY = {"stability": "dataset", "model": "model"}
NAME = {"stability": "Stability", "model": "Model monitoring"}
RED = ("red", "critical")
YELLOW = ("yellow", "warning")
GREEN = "green"  # the one light that says a rule judged the entity and found it well
OPEN = ("", "open")
_BAD = ("critical", "red")  # an alert of this severity waits for a person
LOG = logging.getLogger("bricksmith.portal")


class Misconfigured(RuntimeError):  # noqa: N818 - carries the reason the panels report as ``unknown``
    """The monitoring settings are missing or wrong."""


@dataclass(frozen=True)
class Settings:
    """The ``[portal.monitoring]`` table, checked."""

    scope: str
    stability_prefix: str = "stability_"
    model_prefix: str = "model_monitoring_"
    serving: bool = False
    settings_table: str | None = None
    job: str | None = None


def _wrong(table: Mapping[str, Any]) -> WrongSetting | None:
    """Return the first wrong value of the table, checked as the monitors check it, or ``None``."""
    from bricksmith.monitor.errors import MonitorError  # noqa: PLC0415 - loaded where used
    from bricksmith.monitor.settings_ops import settings_table  # noqa: PLC0415
    from bricksmith.monitor.stability.tables import table_name  # noqa: PLC0415

    for key in ("scope", "stability_prefix", "model_prefix", "settings_table", "job"):
        if key in table and not (isinstance(table[key], str) and table[key].strip()):
            return WrongSetting(f"[portal.monitoring] {key} must be a non-empty string")
    if "serving" in table and not isinstance(table["serving"], bool):
        return WrongSetting("[portal.monitoring] serving must be true or false")
    checks = {
        "scope": ("catalog.schema, in plain names", lambda v: table_name(v.strip(), "", "")),
        "stability_prefix": ("letters, digits and _", lambda v: table_name("a.b", v, "")),
        "model_prefix": ("letters, digits and _", lambda v: table_name("a.b", v, "")),
        "settings_table": ("catalog.schema.table", settings_table),
    }
    for key, (form, check) in checks.items():
        try:
            if key in table:
                check(table[key])
        except MonitorError:
            return WrongSetting(f"[portal.monitoring] {key} must be {form}")
    return None


def settings_of(config: PortalConfig) -> Settings | str:
    """Return the checked settings, or the reason the monitoring panels cannot work in this project."""
    table = config.tables.get(TABLE, {})
    unknown = sorted(set(table) - set(KEYS))
    if unknown:
        return WrongSetting(f"[portal.monitoring] has unknown keys: {', '.join(unknown)} (known: {', '.join(KEYS)})")
    wrong = _wrong(table)
    if wrong is not None:
        return wrong
    if not config.warehouse:
        return "no warehouse: set [portal] warehouse (or --warehouse)"
    if "scope" not in table:
        return "no scope: set [portal.monitoring] scope to the catalog.schema of the monitoring tables"
    scope = table["scope"].strip()
    return Settings(
        scope, table.get("stability_prefix", "stability_"), table.get("model_prefix", "model_monitoring_"),
        table.get("serving", False), table.get("settings_table"), table.get("job"),
    )  # fmt: skip


def unavailable(config: PortalConfig, *, on_behalf_of_ok: bool = False) -> str | None:
    """Return why the panels cannot work (``None`` when they can); locally a profile is also required."""
    found = settings_of(config)
    if isinstance(found, str):
        hidden = None
        if not isinstance(found, WrongSetting) and "scope" in config.tables.get(TABLE, {}) and not on_behalf_of_ok:
            hidden = wrong_profile(config)
        return hidden or found
    if not config.profile and not on_behalf_of_ok:
        return "no profile: set [portal] profile to an explicit Databricks profile"
    return None


_LOCAL: dict[tuple[Any, ...], Any] = {}
_MAX_CACHED = 64  # clients per caller token: a small bound, cleared whole when it is passed


@contextmanager
def _named(config: PortalConfig, token: str | None) -> Iterator[None]:
    """Say which setting stops the monitors from being built, in fixed words.

    The factories are the command line's: their errors quote the profile, the path of the configuration file or a
    variable for the person at the terminal, and the mounted API answers with the text of a ``ConfigError``. A missing
    extra names only a package, and the refusal of the workspace has its own fixed words there.
    """
    try:
        yield
    except (MissingExtraError, PlatformAuthError):
        raise
    except AuthConflictError:
        msg = "an exported DATABRICKS_ variable conflicts with [portal] profile: unset it"
        raise ConfigError(msg) from None
    except (ConfigError, ValidationError):
        reason = unavailable(config, on_behalf_of_ok=token is not None) or wrong_profile(config)
        raise ConfigError(reason or "a BRICKSMITH_ variable of this machine has a wrong value") from None


def build_ops(config: PortalConfig, settings: Settings, token: str | None) -> Mapping[str, Operations]:
    """Build both monitors' operations: the explicit profile locally, the caller's own token on behalf of the user."""
    from bricksmith.app.cli import monitors_for  # noqa: PLC0415 - heavy integration, loaded where used

    key = ("ops", config.profile, config.warehouse, settings, token and hashlib.sha256(token.encode()).hexdigest())
    if key not in _LOCAL:
        if len(_LOCAL) >= _MAX_CACHED:
            _LOCAL.clear()
        with _named(config, token):
            _LOCAL[key] = monitors_for(_args(config, settings, token))(token)
    return _LOCAL[key]


def build_settings(config: PortalConfig, settings: Settings, token: str | None) -> Any:  # noqa: ANN401 - SettingsOperations
    """Build the settings table's operations, or ``None`` without ``settings_table``."""
    if settings.settings_table is None:
        return None
    from bricksmith.app.cli import settings_for  # noqa: PLC0415 - heavy integration, loaded where used

    key = ("settings", config.profile, config.warehouse, settings, token and hashlib.sha256(token.encode()).hexdigest())
    if key not in _LOCAL:
        if len(_LOCAL) >= _MAX_CACHED:
            _LOCAL.clear()
        with _named(config, token):
            found = settings_for(_args(config, settings, token))
            _LOCAL[key] = found(token) if found else None
    return _LOCAL[key]


def _args(config: PortalConfig, settings: Settings, token: str | None) -> argparse.Namespace:
    """Return the options the app's factories read, from the portal's settings."""
    return argparse.Namespace(
        monitor=None, warehouse=config.warehouse, scope=settings.scope, stability_prefix=settings.stability_prefix,
        model_prefix=settings.model_prefix, serving=settings.serving, settings_table=settings.settings_table,
        on_behalf_of=token is not None, env=None, env_file=None, profile=config.profile, target=None,
    )  # fmt: skip


def _need(ctx: PortalContext) -> Settings:
    found = settings_of(ctx.config)
    if isinstance(found, str):
        raise Misconfigured(found)
    return found


def operations(ctx: PortalContext, kind: str) -> Operations:
    """Return the operations of one monitor for the caller of ``ctx``."""
    monitors = build_ops(ctx.config, _need(ctx), ctx.token)
    if kind not in monitors:
        msg = f"monitor not configured: {kind}"
        raise RuntimeError(msg)
    return monitors[kind]


def _number(value: object) -> int | float | None:
    """Return a count as a number (the warehouse answers it as text), or ``None`` when it is none."""
    try:
        found = float(str(value))
    except ValueError:
        return None
    if not math.isfinite(found):
        return None
    return int(found) if found.is_integer() else found


def _uncounted(row: Mapping[str, Any]) -> bool:
    """Tell whether the row came with an errors count that is no number."""
    return row.get("errors") is not None and _number(row["errors"]) is None


def entities(kind: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one row per dataset, or per model version (its latest period), with a ``state`` word for the portal.

    Only a green light is ``ok``: no rule, no light and a word this code does not know are ``unknown``, and so is a
    green light beside an errors count that is no number.
    """
    if kind == "stability":
        shown = [
            {"name": r.get("dataset"), "status": r.get("status"), "open_alerts": r.get("open_alerts")} for r in rows
        ]
    else:
        latest: dict[tuple[Any, Any], dict[str, Any]] = {}
        for r in rows:
            key = (r.get("model"), r.get("model_version"))
            seen = latest.get(key)
            if seen is None or str(r.get("monitoring_period")) > str(seen.get("monitoring_period")):
                latest[key] = r
        shown = [{"name": r.get("model"), "status": r.get("light"), "errors": r.get("errors")} for r in latest.values()]
    for row in shown:
        word = str(row["status"] or "").lower()
        errors = _number(row.get("errors"))
        if errors is not None:
            row["errors"] = errors
        failing = errors is not None and errors > 0
        judged = "ok" if word == GREEN and not _uncounted(row) else "unknown"
        row["state"] = "critical" if word in RED else "attention" if word in YELLOW or failing else judged
    return shown


def waiting(ctx: PortalContext, kind: str, panel: str) -> list[InboxItem]:
    """Return what waits for a person: critical open alerts and limit proposals awaiting an approver.

    Alerts or proposals that cannot be read are one ``unread`` item each, with the reason, beside what was read.
    """
    from bricksmith.monitor.operations import read_failure  # noqa: PLC0415 - kept off the import path of the root

    items: list[InboxItem] = []
    ops = operations(ctx, kind)
    try:
        items.extend(_alerts(ops, kind, panel))
    except Exception as error:  # noqa: BLE001 - a failed read removes only its own part (read-outcomes.md)
        # The kind of error only: its text can quote the statement, an address or a setting.
        LOG.warning("panel %s: the alerts could not be read (%s)", panel, type(error).__name__)
        title = f"{NAME[kind]}: alerts could not be read: {read_failure(error)}"
        items.append(InboxItem(panel, "unread:alerts", title, "unknown", f"#/{panel}", "", NOT_READ))
    try:
        found, since = _proposals(ctx, kind, panel)
        items.extend(found)
        if since:  # an older proposal may still wait: the list is a part, and says so
            title = f"{NAME[kind]}: only the limit proposals written since {since[:10]} were read"
            items.append(InboxItem(panel, "unread:older-proposals", title, "unknown", f"#/{panel}", "", NOT_READ))
    except Exception as error:  # noqa: BLE001 - the same, and the same words: the text of the error stays out
        LOG.warning("panel %s: the limit proposals could not be read (%s)", panel, type(error).__name__)
        title = f"{NAME[kind]}: limit proposals could not be read: {read_failure(error)}"
        items.append(InboxItem(panel, "unread:proposals", title, "unknown", f"#/{panel}", "", NOT_READ))
    return items


def _alerts(ops: Operations, kind: str, panel: str) -> list[InboxItem]:
    """Return the critical alerts still open."""
    items: list[InboxItem] = []
    name = ENTITY[kind]
    for alert in ops.alerts():
        severity, state = str(alert.get("severity") or "").lower(), str(alert.get("state") or "").lower()
        if severity not in _BAD or state not in OPEN:
            continue
        entity, ident = str(alert.get(name) or ""), str(alert.get("alert_id") or "")
        title = f"{entity}: {alert.get('message') or ident}"
        since = str(alert.get("updated_at") or alert.get("created_at") or alert.get("opened_period") or "")
        items.append(
            InboxItem(
                panel,
                f"alert:{entity}:{ident}",
                title,
                "critical",
                f"#/{panel}/{_view(entity, 'alerts')}",
                since,
                "alert",
            )
        )
    return items


def _proposals(ctx: PortalContext, kind: str, panel: str) -> tuple[list[InboxItem], str]:
    """Return the limit proposals awaiting an approver (none without a settings table).

    With them, the first ``created_at`` read when the table is longer than one read, else ``""``.
    """
    from bricksmith.monitor.settings import pending  # noqa: PLC0415 - kept off the import path of the root

    table = build_settings(ctx.config, _need(ctx), ctx.token)
    items: list[InboxItem] = []
    if table is None:
        return items, ""
    read = table.read()
    for row in pending(read.points, kind):
        entity, change = str(row.get("entity") or ""), str(row.get("change_id") or "")
        title = f"{entity}: limit proposal {row.get('kind')} {row.get('key') or ''}".strip()
        href = f"#/{panel}/{_view(entity, 'settings')}"
        since = str(row.get("created_at") or "")
        items.append(InboxItem(panel, f"proposal:{change}", title, "attention", href, since, "proposal"))
    return items, read.since


def _view(name: str, tab: str) -> str:
    """Return the shell's view of a detail: the name and the tab joined by ``~`` (not valid in an identifier)."""
    from urllib.parse import quote  # noqa: PLC0415

    return f"{quote(name, safe='')}~{tab}"


def renew(ctx: PortalContext, kind: str) -> None:
    """Drop the caller's cached reads of one monitor in the mounted API, and of the overview, which holds its status.

    Another caller's entries stay. Before the API is mounted there is nothing to drop.
    """
    app = ctx.extras.get("shared", {}).get("monitoring")
    if app is None:
        return
    mine = (kind, "*")  # "*" is the overview: the status rows of every monitor
    app.state.workspace.cache.invalidate(lambda k: k.identity == ctx.identity and k.monitor in mine, monitors=mine)


def status(ctx: PortalContext, kind: str, panel: str, source: str) -> Summary:
    """Return the summary: critical on a red entity or a critical alert, attention on a yellow one or a proposal.

    Else ``ok`` when some entity is green, and ``unknown`` when nothing was judged, the alerts or the
    proposals could not be read, or an errors count is no number. The entities no rule judged are counted in the text.
    """
    kept: list[Any] = []

    def read() -> dict[str, Any]:
        rows = operations(ctx, kind).status()
        kept.extend((entities(kind, rows), waiting(ctx, kind, panel)))
        return _health(rows, *kept) if kind == "stability" else {}

    ctx.answers.run(panel, ctx.identity, read)
    rows, items = kept
    red = sum(r["state"] == "critical" for r in rows)
    yellow = sum(r["state"] == "attention" for r in rows)
    proposals = sum(i.kind == "proposal" for i in items)
    alerts = sum(i.kind == "alert" for i in items)
    missing = {i.id for i in items if i.kind == NOT_READ}
    unread = bool(missing)
    uncounted = sum(_uncounted(r) for r in rows)
    unjudged = sum(r["state"] == "unknown" and str(r["status"] or "").lower() != GREEN for r in rows)
    quiet = "ok" if any(r["state"] == "ok" for r in rows) and not unread and not uncounted else "unknown"
    state = "critical" if red or alerts else "attention" if yellow or proposals else quiet
    noun = "datasets" if kind == "stability" else "model versions"
    text = f"{len(rows)} {noun}: {red} red, {yellow} yellow"
    text += f", {unjudged} not judged by a rule" if unjudged else ""
    text += f", {uncounted} with an errors count that is no number" if uncounted else ""
    text += f", {alerts} critical alert{'' if alerts == 1 else 's'}" if alerts else ""
    text += f", {proposals} proposal{'' if proposals == 1 else 's'} waiting" if proposals else ""
    text += ", alerts not read" if "unread:alerts" in missing else ""
    text += ", limit proposals not read" if "unread:proposals" in missing else ""
    text += ", older limit proposals not read" if "unread:older-proposals" in missing else ""
    return Summary(state, sum(i.kind != NOT_READ for i in items), text, source, partial=unread)


def _health(rows: list[dict[str, Any]], shown: list[dict[str, Any]], items: list[InboxItem]) -> dict[str, Any]:
    """Return what is kept of the datasets for Home and the search: name, domain, state and open alerts of each.

    The state is the one the summary counts: a critical alert that is open makes its dataset critical whatever its light
    says, and with the alerts not read no dataset is known to be well.
    """
    alerts = [i.id for i in items if i.kind == "alert"]
    unread = any(i.id == "unread:alerts" for i in items)
    datasets = []
    for row, seen in zip(rows, shown, strict=True):
        alerted = any(i.startswith(f"alert:{seen['name']}:") for i in alerts)
        state = "critical" if alerted else seen["state"]
        state = "unknown" if unread and state == "ok" else state
        opened = _number(row.get("open_alerts"))
        domain = str(row.get("domain") or "").strip()
        name = str(seen["name"] or "")
        datasets.append({"name": name, "domain": domain, "state": state, "open_alerts": opened})
    return {"datasets": datasets, "alerts_unread": unread}


def read_status(ctx: PortalContext, kind: str) -> dict[str, Any]:
    """Return the entities with their state words (the panel's ``status`` read)."""
    return {"entities": entities(kind, operations(ctx, kind).status())}


def scoped_css(text: str) -> str:
    """Return the app's stylesheet nested under ``.mon``: its ``:root`` and ``body`` rules become the wrapper's own.

    The page's content security policy forbids inline styles, so the screen links this stylesheet instead; the portal
    shell keeps its own tokens and the app's pages keep theirs, scoped to the element that wraps them.
    """
    plain = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    frames = re.findall(r"@keyframes[^{]+\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", plain)
    for frame in frames:
        plain = plain.replace(frame, "")
    plain = plain.replace(':root[data-theme="dark"]', '&[data-theme="dark"]')
    plain = plain.replace(':root:not([data-theme="light"])', '&:not([data-theme="light"])')
    plain = re.sub(r":root\s*\{", "& {", plain)
    plain = re.sub(r"(^|\n)body\s*\{", r"\1& {", plain, count=1)
    return "\n".join(frames) + "\n.mon {\n" + plain + "\n}\n"


def mount(portal: Portal) -> tuple[str, Any]:
    """Return ``(API_PATH, sub-application)`` serving the monitoring routes; one per portal."""
    if "monitoring" in portal.shared:
        return API_PATH, portal.shared["monitoring"]
    from fastapi import FastAPI  # noqa: PLC0415 - the portal extra, loaded where used
    from fastapi.responses import JSONResponse, Response  # noqa: PLC0415
    from starlette.exceptions import HTTPException  # noqa: PLC0415

    from bricksmith.app.cache import ReadCache  # noqa: PLC0415
    from bricksmith.app.server import Workspace, register_routes  # noqa: PLC0415

    config = portal.config
    on_behalf_of = portal.on_behalf_of

    def _settings() -> Settings:
        found = settings_of(config)
        if isinstance(found, str):
            raise Misconfigured(found)
        return found

    def ops_for(token: str | None) -> Mapping[str, Operations]:
        return build_ops(config, _settings(), token)

    def settings_for(token: str | None) -> Any:  # noqa: ANN401 - SettingsOperations
        found = build_settings(config, _settings(), token)
        if found is None:
            msg = "no settings table is configured: set [portal.monitoring] settings_table"
            raise RuntimeError(msg)
        return found

    access = portal.access
    if not on_behalf_of and not access.local_author:
        access = copy.copy(access)
        access.local_author = portal.local.email  # a local write is signed with the user the portal runs as
    found = settings_of(config)
    job = found.job if isinstance(found, Settings) else None
    work = Workspace(ops_for, job_id=job, on_behalf_of=on_behalf_of, access=access, cache=ReadCache())
    app = FastAPI(title="Monitoring API", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.workspace = work

    @app.exception_handler(HTTPException)
    async def not_found(_request: Any, error: HTTPException) -> JSONResponse:  # noqa: ANN401
        return JSONResponse({"error": str(error.detail).lower()}, error.status_code)

    @app.get("/app.css")
    def stylesheet() -> Response:
        from bricksmith.portal.server import APP_STATIC  # noqa: PLC0415

        text = scoped_css((APP_STATIC / "app.css").read_text(encoding="utf-8"))
        return Response(text, media_type="text/css; charset=utf-8")

    has_table = isinstance(found, Settings) and found.settings_table is not None
    register_routes(app, work, settings_for if has_table else None, prefix="")
    portal.shared["monitoring"] = app
    return API_PATH, app
