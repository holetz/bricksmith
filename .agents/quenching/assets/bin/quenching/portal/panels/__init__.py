"""The panels the portal mounts, in navigation order. A child spec adds its panel here."""
from __future__ import annotations

from typing import Any

from quenching.portal.panel import Panel, Refused


def refused(status: int, body: dict[str, Any]) -> Refused:
    """The `Refused` of a payload `(status, body)` a verb's payload module answered with a refusal: its code and
    message, and everything else (`remedy`, `plan`, `conflicts`) rides in the error body."""
    extra = {k: v for k, v in body.items() if k not in ("ok", "code", "message", "error")}
    return Refused(status, body.get("code", "sp-portal-refused"), body.get("message", "refused"), extra)


def all_panels() -> list[Panel]:
    from quenching.portal.panels import configuracao, deploy, inicio, okrs, portfolio, revisao, sobre, tarefas
    return [inicio.PANEL, tarefas.PANEL, okrs.PANEL, revisao.PANEL, portfolio.PANEL, configuracao.PANEL, deploy.PANEL,
            sobre.PANEL]
