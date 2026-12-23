"""The `deploy` panel: which modules the source offers and the project installs, the version against the source's, and
what `cq deploy` would change; it applies only the plan the person confirmed.

The reads are `modules` and `plan` (the carrier `cq deploy --json` prints, plus a `planId` and the `versionJump`); the
write is `apply`, which recomputes the plan, refuses one that changed since it was shown and runs `cq deploy --write`
one deploy at a time. It never exposes `--force`, `--allow-regress`, `--prune-legacy` or `--remove`. The payloads are
`portal/deploy_data.py`, moved from the old portal (spec 2694)."""
from __future__ import annotations

from typing import Mapping

from quenching.portal.deploy_data import deploy_payload, modules_payload, plan_payload
from quenching.portal.panel import Action, InboxItem, Panel, PortalContext, Summary
from quenching.portal.panels import refused
from quenching.portal.settings_data import STDIO_LOCK


class Deploy(Panel):
    id = "deploy"
    title = "Deploy"
    section = "settings"
    icon = "deploy"
    order = 20
    screen = True
    source = "o manifesto do deploy deste projeto e o registro de módulos do quenching"
    cli = "cq deploy --json"

    def summary(self, ctx: PortalContext) -> Summary:
        status, body = modules_payload(ctx.root)
        if status != 200:
            return Summary("unknown", source=self.source, reason=body.get("message", "o registro não abriu"))
        if not body["deployed"]:
            return Summary("attention", waiting=1, text="sem deploy do quenching", source=self.source)
        if body["compatible"] is False:
            return Summary("critical", waiting=1, text=f"versão incompatível ({body['installedVersion']} → {body['version']})",
                           source=self.source)
        if body["installedVersion"] != body["version"]:
            return Summary("attention", waiting=1, text=f"há atualização ({body['installedVersion']} → {body['version']})",
                           source=self.source)
        return Summary("ok", text=f"{len(body['installed'])} módulos, versão {body['version']}", source=self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        summary = self.summary(ctx)
        if not summary.waiting:
            return []
        return [InboxItem(self.id, "deploy", summary.text, state=summary.state, href="#/deploy", kind="deploy")]

    def reads(self):
        return {"modules": self.modules, "plan": self.plan}

    def writes(self) -> Mapping[str, Action]:
        # The role policy does not cover the deploy (the old portal did not either): token, Origin and --read-only guard it.
        return {"apply": Action(self.apply, action="")}

    @staticmethod
    def modules(ctx: PortalContext, _query: Mapping[str, str]) -> dict:
        status, body = modules_payload(ctx.root)
        if status != 200:
            raise refused(status, body)
        return body

    @staticmethod
    def plan(ctx: PortalContext, query: Mapping[str, str]) -> dict:
        status, body = plan_payload(ctx.root, query.get("modules"))
        if status != 200:
            raise refused(status, body)
        return body

    @staticmethod
    def apply(ctx: PortalContext, data: Mapping) -> dict:
        status, body = deploy_payload(ctx.root, dict(data), STDIO_LOCK)
        if status != 200:
            raise refused(status, body)
        return body


PANEL = Deploy()
