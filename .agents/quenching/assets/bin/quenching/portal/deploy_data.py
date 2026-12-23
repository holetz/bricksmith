"""The data behind the portal's Deploy panel.

Moved from `specs/portal_modules.py` (spec 2694), which spec 2695 removed with the old portal.

The page shows which modules the source offers and the target installs, the installed version
against the source's, and what `cq deploy` would change. The plan is `deploy.cli.deploy_plan`, the
SAME carrier `cq deploy --json` prints, plus a `planId` that names it and the `versionJump` it
carries. `POST /api/deploy` (decision D4 of epic 732) writes only that plan: it recomputes it,
refuses when the `planId` the human confirmed no longer matches, and runs `cq deploy --write` one
deploy at a time per process. It never exposes `--force`, `--allow-regress`, `--prune-legacy` or
`--remove`: a refusal of the deploy comes back with its code, for the terminal.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shlex
import threading

# One deploy at a time in this process: the central server holds every project in one process,
# so this is also one project at a time.
_DEPLOY_LOCK = threading.Lock()
# The plan fields a `planId` covers; `warnings` stay out, they carry probes of the environment.
PLAN_ID_FIELDS = ("version", "installedVersion", "modules", "profiles", "harnesses", "runtime",
                  "changes", "conflicts")


def major_of(version) -> int | None:
    """The major part of `X.Y.Z`, or None when it is not one."""
    if not isinstance(version, str):
        return None
    head = version.strip().split(".", 1)[0]
    return int(head) if head.isdigit() else None


def plan_id(plan: dict) -> str:
    """The name of a plan: what the human confirmed is what is written."""
    canonical = json.dumps({k: plan.get(k) for k in PLAN_ID_FIELDS}, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def version_jump(installed, version) -> dict:
    """`{from, to, major}`: `major` is true when the major parts differ (decision D14)."""
    a, b = major_of(installed), major_of(version)
    return {"from": installed if isinstance(installed, str) else None, "to": version,
            "major": a is not None and b is not None and a != b}


def _command(root: str, modules: list[str]) -> str:
    """The `cq deploy` a human runs to apply the plan from a terminal."""
    return " ".join(["cq", "deploy", "--target", shlex.quote(root),
                     "--modules", shlex.quote(",".join(modules) or "core"), "--write"])


def _registry_names() -> tuple[list[str] | None, dict | None]:
    from quenching.deploy import tree

    try:
        registry = tree.load_modules(tree.source_root())
    except (OSError, ValueError) as exc:
        return None, {"code": "sp-modules-source", "message": str(exc)}
    return [m["name"] for m in registry["modules"] if m.get("owned") is not None], None


def modules_payload(root: str) -> tuple[int, dict]:
    """`(status, body)` for `GET /api/modules`."""
    from quenching.common.deploy import read_manifest
    from quenching.common.version import VERSION
    from quenching.deploy import tree

    try:
        source = tree.source_root()
        registry = tree.load_modules(source)
    except (OSError, ValueError) as exc:
        return 503, {"ok": False, "code": "sp-modules-source", "message": str(exc)}
    manifest = read_manifest(root) or {}
    recorded = manifest.get("modules")
    installed = [name for name in recorded if isinstance(name, str)] if isinstance(recorded, list) else []
    rows = []
    for module in registry["modules"]:
        owned = module.get("owned")
        if owned is None:
            continue
        name = module["name"]
        rows.append({"name": name, "short": tree.MODULE_SHORT.get(name, name),
                     "installed": name in installed, "core": tree.MODULE_SHORT.get(name) in tree.CORE.split(","),
                     "packages": list(owned.get("packages", [])),
                     "skills": list(owned.get("skills", []))})
    installedVersion = manifest.get("version")
    installedVersion = installedVersion if isinstance(installedVersion, str) else None
    compatible = None if not manifest or major_of(installedVersion) is None else (
        major_of(installedVersion) == major_of(VERSION))
    return 200, {"ok": True, "target": root, "source": str(source), "version": VERSION,
                 "installedVersion": installedVersion, "compatible": compatible,
                 "deployed": bool(manifest), "modules": rows, "installed": installed,
                 "command": _command(root, installed)}


def _modules_arg(raw) -> tuple[list[str] | None, dict | None]:
    """`?modules=a,b` or a JSON list: registry names only; empty → what the manifest recorded."""
    if raw is None:
        return None, None
    values = raw.split(",") if isinstance(raw, str) else raw
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        return None, {"code": "sp-deploy-bad-modules", "message": "`modules` must be a list of names"}
    values = [v.strip() for v in values if v.strip()]
    names, err = _registry_names()
    if err:
        return None, err
    unknown = [v for v in values if v not in names]
    if unknown:
        return None, {"code": "sp-deploy-bad-modules", "unknown": unknown,
                      "message": f"unknown module(s): {', '.join(unknown)}"}
    return values or None, None


def _plan(root: str, modules: list[str] | None) -> tuple[int, dict]:
    from pathlib import Path

    from quenching.deploy.cli import deploy_plan

    refusal, plan = deploy_plan(Path(root), modules)
    if refusal:
        return 409, {"ok": False, **refusal}
    return 200, {**plan, "planId": plan_id(plan),
                 "versionJump": version_jump(plan.get("installedVersion"), plan.get("version"))}


def plan_payload(root: str, modules=None) -> tuple[int, dict]:
    """`(status, body)` for `GET /api/deploy-plan`: `cq deploy --json` plus `planId` and
    `versionJump`, minus any write."""
    chosen, err = _modules_arg(modules)
    if err:
        return (503 if err["code"] == "sp-modules-source" else 400), {"ok": False, **err}
    return _plan(root, chosen)


def deploy_payload(root: str, data: dict, stdio_lock, stale=lambda: None) -> tuple[int, dict]:
    """`(status, body)` for `POST /api/deploy` `{modules, planId}`: the confirmed plan, written.
    `stale` returns a refusal once the code this process holds is not the one on disk; it is asked
    first and again before the first byte, because the deploy builds its tree from that disk."""
    refused = stale()
    if refused:
        return 409, refused
    from quenching.deploy.cli import main as deploy_main

    given = data.get("planId")
    if not isinstance(given, str) or not given:
        return 400, {"ok": False, "code": "sp-deploy-bad-plan",
                     "message": "`planId` is required: confirm the plan GET /api/deploy-plan shows"}
    chosen, err = _modules_arg(data.get("modules", []))
    if err:
        return (503 if err["code"] == "sp-modules-source" else 400), {"ok": False, **err}
    if not _DEPLOY_LOCK.acquire(blocking=False):
        return 409, {"ok": False, "code": "sp-deploy-busy",
                     "message": "another deploy is running in this server; wait for it"}
    try:
        status, plan = _plan(root, chosen)
        if status != 200:
            return status, plan
        if plan["planId"] != given:
            return 409, {"ok": False, "code": "sp-deploy-plan-changed", "plan": plan,
                         "message": "the plan changed since it was shown; review it and confirm again"}
        if plan.get("conflicts"):
            return 409, {"ok": False, "code": "ct-deploy-unowned", "conflicts": plan["conflicts"],
                         "message": "the target holds files no deploy manifest owns; nothing was written"}
        argv = ["--target", root, "--modules", ",".join(plan["modules"]), "--write", "--json"]
        out, errs = io.StringIO(), io.StringIO()
        with stdio_lock:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errs):
                rc = deploy_main(argv, before_write=stale)
        try:
            result = json.loads(out.getvalue())
        except ValueError:
            result = {"ok": False, "code": "sp-deploy-output",
                      "message": (errs.getvalue() or out.getvalue()).strip()
                      or "the deploy produced no result"}
        if rc != 0 or not result.get("ok"):
            result["ok"] = False
            result.setdefault("code", "sp-deploy-refused")
            return 409, result
        return 200, {**result, "planId": given,
                     "versionJump": plan["versionJump"]}
    finally:
        _DEPLOY_LOCK.release()
