"""The ``settings`` panel: the effective ``[portal]`` and ``[ai]`` settings, with a validated, previewed save.

``current`` reads the file, the brand in effect and what can be chosen (registered panels, configured providers).
``save`` edits only the keys it is given, validates the result the way the portal and the AI client will load it, and
returns the change as a unified diff; ``dry_run`` stops there, a real save writes the file atomically. Keys the body
leaves out are untouched and ``null`` removes one. A refusal is a 422 naming the problem and nothing is written.

The file can hold a secret by mistake, so its text as it is goes only to a caller who may save. Anybody else gets
every value with what looks like a secret hidden (``hidden``), and a read made for a language model gets no text of the
file at all, whoever asks.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.access import Identity, require
from bricksmith.app.guards import Refused
from bricksmith.errors import ConfigError
from bricksmith.portal import brand, tomledit
from bricksmith.portal.config import profile_state, shown_profile
from bricksmith.portal.panel import Action, Panel, Summary
from bricksmith.portal.shown import clean

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.portal.panel import PortalContext, Read

PROJECT_FILE = "bricksmith.toml"
#: The least role that saves, and so the one that reads the file as it is.
SAVE_ROLE = "approver"
_PORTAL_KEYS = {"profile": str, "warehouse": str, "panels": list, "refresh_seconds": int, "notifications": bool}
_KNOWN = {*_PORTAL_KEYS, "ai_default", "ai_model", "dry_run"}


def _may_save(ctx: PortalContext) -> bool:
    """Tell whether the caller's role is enough to save; with roles off everybody's is."""
    try:
        require(Identity(ctx.identity, ctx.role), SAVE_ROLE)
    except Refused:
        return False
    return True


def _registered() -> list[dict[str, str]]:
    """Return ``{id, title}`` of every panel the registry loads (project panels included)."""
    from bricksmith.portal.registry import Broken, Registry  # noqa: PLC0415 - the registry imports the panels

    return [{"id": p.id, "title": p.title} for p in Registry.load().panels if not isinstance(p, Broken)]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _check(key: str, value: object) -> None:
    """Refuse a value of the wrong type for a managed key (``None`` removes the key and is always fine)."""
    if value is None:
        return
    kind = _PORTAL_KEYS.get(key) or str
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        msg = f"{key} must be a {kind.__name__}"
        raise Refused(422, msg)
    if isinstance(value, list) and not all(isinstance(v, str) and v for v in value):
        msg = f"{key} must be a list of panel ids"
        raise Refused(422, msg)


def _plan(body: Mapping[str, Any]) -> tuple[list[tuple[str, str, object | None]], bool]:
    """Check the body's keys and types and return the editor's changes and the ``dry_run`` flag."""
    unknown = sorted(set(body) - _KNOWN)
    if unknown:
        raise Refused(422, f"unknown settings: {', '.join(unknown)}")
    changes: list[tuple[str, str, object | None]] = []
    for key in (*_PORTAL_KEYS, "ai_default"):
        if key in body:
            _check(key, body[key])
            changes.append(("ai", "default", body[key]) if key == "ai_default" else ("portal", key, body[key]))
    if "ai_model" in body:
        _check("ai_model", body["ai_model"])
    dry = body.get("dry_run", False)
    if not isinstance(dry, bool):
        raise Refused(422, "dry_run must be true or false")
    panels = body.get("panels")
    if panels:
        known = {p["id"] for p in _registered()}
        missing = [f"#{n}" for n, p in enumerate(panels, 1) if p not in known]
        if missing:
            raise Refused(422, f"panels must be ids of registered panels: entry {', '.join(missing)} is not one")
    return changes, dry


class Settings(Panel):
    """Where the portal's settings are read and written."""

    id = "settings"
    title = "Settings"
    section = "support"
    of_portal = True
    order = 20
    icon = "gear"
    screen = Path(__file__).parent.parent / "static" / "screens" / "settings.js"
    source = PROJECT_FILE
    cli = "bricksmith portal serve --project {project}  (flags override [portal] in bricksmith.toml)"

    def summary(self, ctx: PortalContext) -> Summary:
        """Report ``ok`` with the profile and the refresh interval in effect."""
        state = profile_state(ctx.config)
        said = {"set": ctx.config.profile, "wrong": "is a wrong setting", "unread": "not checked"}.get(state, "not set")
        text = f"profile {said} · refresh every {ctx.config.refresh_seconds} s"
        return Summary("ok", text=text, source=self.source)

    def reads(self) -> Mapping[str, Read]:
        """One read, ``current``."""
        return {"current": self.current}

    def writes(self) -> Mapping[str, Action]:
        """One write, ``save``, for an approver."""
        return {"save": Action(self.save, role=SAVE_ROLE)}

    @staticmethod
    def current(ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the file's settings (``restart`` when they differ from what runs), the choices and the text.

        ``hidden`` says that the caller may not save, so the values and the text have what looks like a secret hidden.
        """
        from bricksmith.ai.config import AIConfig, parse_ai_config  # noqa: PLC0415 - loaded where used
        from bricksmith.portal.config import from_data  # noqa: PLC0415

        path = ctx.project / PROJECT_FILE
        text = _read(path)
        try:
            data = tomledit.validate(text) if text else {}
            ai, saved, problem = parse_ai_config(data), from_data(data), ""
        except ConfigError as error:
            ai, saved, problem = AIConfig(), ctx.config, str(error)
        if saved.brand.logo is not None:
            try:
                brand.read_logo(ctx.project, saved.brand.logo)
            except ConfigError as error:
                problem = problem or str(error)
        default = ai.default or (next(iter(ai.providers)) if len(ai.providers) == 1 else None)
        found: dict[str, Any] = {
            "exists": path.is_file(),
            "path": str(path),
            "text": text,
            "problem": problem,
            "read_only": bool(ctx.extras.get("read_only")),
            "portal": saved.payload(),
            "brand": {
                "name": ctx.config.brand.name or ctx.project.name,
                "accent": ctx.config.brand.accent,
                "logo": "/brand/logo" if ctx.config.logo else None,
                "file": ctx.config.brand.logo,
            },
            "restart": saved.payload() != ctx.config.payload(),
            "panels": _registered(),
            "ai": {
                "default": ai.default,
                "providers": [
                    {"name": p.name, "kind": p.kind, "model": p.settings.get("model", "")}
                    for p in ai.providers.values()
                ],
                "model": ai.providers[default].settings.get("model", "")
                if default is not None and default in ai.providers
                else "",
            },
        }
        model = bool(ctx.extras.get("for_model"))
        if model:  # neither the text of the file nor a diff of it goes to a provider, whatever the caller's role
            del found["text"]
            found["left_out"] = f"the text of {PROJECT_FILE} is never given to the assistant"
        if model or not _may_save(ctx):
            # a profile this machine does not have may be any text: its state stands for it
            found["portal"] = {
                **found["portal"],
                "profile": shown_profile(saved),
                "profile_state": profile_state(saved),
            }
            return {**clean(found), "hidden": True}
        return {**found, "hidden": False}

    @staticmethod
    def save(ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Validate the change, return its diff and, unless ``dry_run``, write it."""
        changes, dry = _plan(body)
        path = ctx.project / PROJECT_FILE
        before = _read(path)
        try:
            after = tomledit.apply(before, changes)
            if "ai_model" in body:
                after = Settings._set_model(after, body["ai_model"])
            tomledit.validate(after)
        except ConfigError as error:
            raise Refused(422, str(error)) from None
        patch = tomledit.diff(before, after)
        if patch and not dry:
            tomledit.write_atomic(path, after)
        return {"changed": bool(patch), "written": bool(patch) and not dry, "diff": patch, "dry_run": dry}

    @staticmethod
    def _set_model(text: str, model: object) -> str:
        """Set ``model`` on the provider that is the default once the other changes are applied."""
        from bricksmith.ai.config import parse_ai_config  # noqa: PLC0415 - loaded where used

        ai = parse_ai_config(tomledit.validate(text))
        chosen = ai.default or (next(iter(ai.providers)) if len(ai.providers) == 1 else None)
        if chosen is None:
            msg = "no default AI provider: set [ai] default before choosing a model"
            raise ConfigError(msg)
        return tomledit.set_key(text, f"ai.providers.{chosen}", "model", model)


PANEL = Settings()
