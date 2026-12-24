"""The line a write of `## Outcome` answers to an agent whose spec still owes its contribution to the
active objectives (`specs-conclude/contribution.md`). It refuses nothing, and carries no text of
the store: counts, the spec id and fixed words."""
from __future__ import annotations

import json

from quenching.specs.backends.base import BackendRefusal
from quenching.specs.config import load_config
from quenching.specs.roles import is_agent_run
from quenching.specs.schema import is_abandoned

RULE = ".agents/skills/quenching-specs/references/specs-conclude/contribution.md"


def _planned(backend, spec: str) -> int | None:
    """How many contributions of `spec` are still `planned`, 0 with none recorded at all, or
    None when every one is settled or the artifact cannot be read."""
    from quenching.specs.okrs import ARTIFACT, contributions
    try:
        text = backend.read_artifact(spec, ARTIFACT)
    except BackendRefusal as refused:
        if refused.err.get("code") != "sp-artifact-unknown":
            return None
        text = None
    held = contributions(text)
    if held is None:
        return None
    rows = held["contributions"]
    planned = sum(r.get("status") == "planned" for r in rows)
    return planned if planned or not rows else None


def _root_of_call(args) -> str | None:
    """The `root` the call itself gave: the MCP's, else the CLI's `--root`."""
    try:
        from quenching.mcp.server import CALLER_ROOT   # a module a deploy may leave out
    except ImportError:
        return args.root
    return CALLER_ROOT.get(args.root)


def okr_hint(args, backend, root: str, info: dict) -> dict:
    """`{"okrHint": …}` for the answer of a write of `## Outcome`, or `{}`. The write already
    landed, so nothing here may fail it."""
    try:
        # Only the git store holds contributions.
        if backend.name != "git" or not is_agent_run():
            return {}
        from quenching.specs.okrs import with_elements   # only an agent's close pays for it
        held, _ = backend.read_elements("okr")
        objectives = with_elements(load_config(root)["okrs"], held)
        active = sum(o["state"] == "active" for o in objectives)
        if not active:
            return {}
        spec = str(info["id"])
        planned = _planned(backend, spec)
        abandoned = is_abandoned(info.get("phase"), (info.get("frontmatter") or {}).get("outcome"))
        if planned is None or (abandoned and not planned):
            return {}
        caller = _root_of_call(args)
        where = f", root={json.dumps(caller, ensure_ascii=False)}" if caller else ""
    except Exception:  # noqa: BLE001
        return {}
    link = f'specs_write(verb="okr_link", spec="{spec}", okr="<objective>", kr="<result>"'
    if abandoned:
        return {"okrHint": f"`## Outcome` is saved, and abandoned spec {spec} still holds {planned} "
                           f'`planned` contribution(s), NOT retired: read specs_read(verb='
                           f'"artifact_read", spec="{spec}", name="okr.json"{where}) and retire each '
                           f'with {link}, remove=true, why="<why>"{where}). Rule: {RULE}.'}
    left = f" ({planned} `planned`)" if planned else ""
    return {"okrHint": f"`## Outcome` is saved, and the contribution of spec {spec} to {active} "
                       f"active objective{'s' if active > 1 else ''} is NOT settled{left}: read "
                       f'specs_read(verb="okrs"{where}), compare each key result\'s `when` with the '
                       f'delivery, and write {link}, why="<its share>"{where}) for each one it '
                       "serves, with its value, unit, basis and evidence, or "
                       'status="pending" on a measure only when neither the spec\'s own sections '
                       'nor this run holds a number. "None" only after that comparison, and the '
                       "report says why. If abandoning it, only retire `planned` ones "
                       f"(remove=true). Rule: {RULE}."}


def okr_line(hint: dict) -> str:
    """The human rendering of `okr_hint`'s answer."""
    return f"\n{hint['okrHint']}" if hint else ""
