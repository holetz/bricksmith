"""Whether the git governance a repository declares actually runs in this clone, for `cq doctor`.

`shared.git.protectBranches`, `shared.git.subjectPatterns` and `shared.gitIdentity.allowedEmails`
are judged only by the githooks `cq deploy` ships, and the deploy writes no git configuration; the
OpenCode harness refuses nothing without the `quenching-guard` plugin. A declared control that
does not run here is a finding, one per control, each with the command that activates it. Report
only: nothing here writes."""
from __future__ import annotations

from quenching.common.config import load_config, namespace
from quenching.common.opencode_guard import (GITHOOKS, _hooks_path, _hooks_text, guard_report)

HOOKS_COMMAND = ".agents/quenching/bin/cq git hooks --write"
PLUGIN_COMMAND = "cq deploy --write"
HOOK_CONTROLS = (
    ("protectBranches", "shared.git.protectBranches (pre-commit and pre-push githooks)"),
    ("subjectPatterns", "shared.git.subjectPatterns (commit-msg githook)"),
    ("gitIdentity", "shared.gitIdentity.allowedEmails (pre-commit and pre-push githooks)"),
)


def declared_controls(root: str) -> dict:
    shared = namespace(load_config(root, detect_provider_info=False), "shared")
    git = shared.get("git") if isinstance(shared.get("git"), dict) else {}
    identity = shared.get("gitIdentity")
    return {"protectBranches": git.get("protectBranches") is True,
            "subjectPatterns": bool(git.get("subjectPatterns")),
            "gitIdentity": isinstance(identity, dict) and "allowedEmails" in identity}


def _hooks_command(githooks_report: dict) -> str:
    if githooks_report.get("hooksPath"):
        # A set core.hooksPath is never overwritten: name what its hooks must call.
        return (f"core.hooksPath {githooks_report['hooksPath']} holds no executable shipped hook; "
                f"its hooks must call {GITHOOKS}")
    return HOOKS_COMMAND


def report(root: str, env: dict | None = None, *, harnesses: list[str] | None = None) -> dict:
    """`{declared, active, findings}`: what the repository declares, what runs, what does not."""
    declared = declared_controls(root)
    guard = guard_report(root, env, harnesses=harnesses)
    githooks, hooks_path = _hooks_path(root)
    declared["opencode"] = guard is not None
    active = {"githooks": githooks, "hooksPath": hooks_path,
              "guardPlugin": None if guard is None else guard["installed"]}
    findings = []
    if githooks is False:
        command = _hooks_command({"hooksPath": hooks_path})
        findings = [{"control": key, "message": f"{label} is declared but its githook does not "
                                                 "run in this clone",
                     "command": command} for key, label in HOOK_CONTROLS if declared[key]]
    if guard is not None and not guard["installed"]:
        findings.append({"control": "opencode",
                         "message": "the opencode harness is deployed without the "
                                    "quenching-guard plugin; " + _hooks_text(guard),
                         "command": PLUGIN_COMMAND})
    return {"declared": declared, "active": active, "findings": findings}


def lines(governance: dict) -> list[str]:
    return [f"governance: {item['control']} inert — {item['message']}; run: {item['command']}"
            for item in governance["findings"]]
