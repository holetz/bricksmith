"""The `configuracao` panel: every key of `cq config` with its effective value, edited on the project and local layers.

The read is the carrier `cq config schema --values` prints; the write runs `cq config set|unset` in process, so the
registry's validation, the scope rule and the layer files are the CLI's own. Without `confirm: true` it answers the
preview and writes nothing. The payloads are `portal/settings_data.py`, moved from the old portal (spec 2694)."""
from __future__ import annotations

import json
from typing import Mapping

from quenching.portal.panel import Action, Panel, PortalContext, Summary
from quenching.portal.panels import refused
from quenching.portal.settings_data import STDIO_LOCK, settings_payload, write_payload


class Configuracao(Panel):
    id = "configuracao"
    title = "Configuração"
    section = "settings"
    order = 10
    icon = "settings"
    screen = True
    source = "as camadas do `cq config` (projeto, local, usuário e padrão)"
    cli = "cq config schema --values"

    def summary(self, ctx: PortalContext) -> Summary:
        status, body = settings_payload(ctx.root, {})
        if status != 200:
            return Summary("unknown", source=self.source, reason=body.get("message", "o esquema não abriu"))
        return Summary("ok", text=f"{len(body['keys'])} chaves", source=self.source)

    def reads(self):
        return {"schema": self.schema}

    def writes(self) -> Mapping[str, Action]:
        # The role policy does not cover configuration (the old portal did not either): token, Origin and --read-only guard it.
        return {"set": Action(self.set, action="")}

    @staticmethod
    def schema(ctx: PortalContext, query: Mapping[str, str]) -> dict:
        status, body = settings_payload(ctx.root, {k: [v] for k, v in query.items()})
        if status != 200:
            raise refused(status, body)
        return body

    @staticmethod
    def set(ctx: PortalContext, data: Mapping) -> dict:
        status, body = write_payload(ctx.root, dict(data), STDIO_LOCK)
        if body.get("code") == "sp-settings-version-missing":
            body["message"] = "esta tela não informa o valor que mostrou, e nada foi gravado: recarregue a página"
        if body.get("code") == "cq-config-changed":
            now = json.dumps(body.get("previous"), ensure_ascii=False)
            body["message"] = (f"o valor mudou depois da prévia (agora: {now}), e nada foi gravado. "
                               "Veja a prévia de novo.")
            body.pop("remedy", None)
        if status != 200:
            raise refused(status, body)
        return body


PANEL = Configuracao()
