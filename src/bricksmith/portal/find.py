"""What the top bar asks the server: the names the palette searches and who is signed in.

:func:`search` answers from what the panels kept for the caller (:mod:`bricksmith.portal.answers`) and reads no source:
the open specs of Tasks, the jobs of Jobs and the monitored datasets of Stability. The page filters what arrived, so
typing sends nothing. Each kind says how far it was read: ``no`` (no read has ended yet), ``failed``, ``unset`` (not set
up), ``wrong`` (a wrong setting, whose value is never repeated) or ``yes``, with ``behind`` when a later read failed and
``cap`` when the list was cut. A panel that is not enabled has no screen to link to and no kind.

:func:`account` says who the caller is, to that caller only.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from bricksmith.portal.config import profile_state
from bricksmith.portal.jobsource import job_link
from bricksmith.portal.panel import WrongSetting
from bricksmith.portal.registry import Broken

if TYPE_CHECKING:
    from collections.abc import Callable

    from bricksmith.app.access import Identity
    from bricksmith.portal.config import PortalConfig
    from bricksmith.portal.panel import Panel, PortalContext
    from bricksmith.portal.registry import Registry

LOG = logging.getLogger("bricksmith.portal")


def _specs(value: Any) -> dict[str, Any]:  # noqa: ANN401 - what Tasks kept
    return {"items": [{"id": s.id, "name": s.title} for s in value if s.phase == "plans"]}


def _jobs(value: Any) -> dict[str, Any]:  # noqa: ANN401 - what Jobs kept
    items = [{"id": job["job_id"], "name": job["name"], "href": job_link(job["job_id"])} for job in value["jobs"]]
    return {"items": items, "cap": value["cap"] if value["capped"] else 0}


def _datasets(value: Any) -> dict[str, Any]:  # noqa: ANN401 - what Stability kept
    return {"items": [{"id": d["name"], "name": d["name"], "note": d["domain"]} for d in value["datasets"]]}


#: The kinds, in the order the palette shows them: the kind, the panel that keeps it and how its answer is listed.
KINDS: tuple[tuple[str, str, Callable[[Any], dict[str, Any]]], ...] = (
    ("specs", "tasks", _specs),
    ("jobs", "jobs", _jobs),
    ("datasets", "stability", _datasets),
)


def _part(panel: Panel, ctx: PortalContext, listed: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """Return one kind's part; anything that goes wrong is a kind that could not be read, and only that one."""
    try:
        reason = panel.available(ctx)
        if reason:
            if isinstance(panel, Broken):
                return {"read": "failed"}
            return {"read": "wrong" if isinstance(reason, WrongSetting) else "unset"}
        answer = ctx.answers.peek(panel.id, ctx.identity)
        if answer is None:
            return {"read": "no"}
        if answer.at is None:
            return {"read": "failed"}
        return {"read": "yes", "behind": answer.failed, **listed(answer.value)}
    except Exception as error:  # noqa: BLE001 - one kind's failure never takes the others away
        # the kind of error only: its text can quote an address or a setting
        LOG.warning("search: %s could not be listed (%s)", panel.id, type(error).__name__)
        return {"read": "failed"}


def search(registry: Registry, ctx: PortalContext) -> dict[str, Any]:
    """Return every enabled kind as the server holds it for the caller of ``ctx``."""
    kinds = []
    for kind, panel_id, listed in KINDS:
        panel = registry.get(panel_id)
        if panel is not None:
            kinds.append({"kind": kind, "panel": panel_id, "title": panel.title, **_part(panel, ctx, listed)})
    return {"kinds": kinds}


def account(who: Identity, config: PortalConfig, *, on_behalf_of: bool) -> dict[str, Any]:
    """Return the caller's name and login, the CLI profile (a wrong one without its value) and how the portal reads."""
    profile = {"state": profile_state(config)}
    if profile["state"] == "set" and config.profile:
        profile["name"] = config.profile
    return {"name": who.name, "login": who.email, "profile": profile, "on_behalf_of": on_behalf_of}


__all__ = ["KINDS", "account", "search"]
