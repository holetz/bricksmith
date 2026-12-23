"""`cq git hotfix-checks` — the commands a hotfix announces before its PR (spec 2699).

`shared.git.hotfix.preflight` is a list of `{paths, run}`: `paths` are globs, `run` the command the
target wants run when the hotfix touches one of them. This verb diffs the checkout against the
primary and lists the `run` of every entry that matches. It executes nothing: the conclude shows the
commands to the agent, which runs them under its own permissions.

The payload also says what the checkout is: `branchType` (`hotfix` for a `hotfix/<id>-…` branch) and
`carriesIntegration`, whether HEAD holds a commit only the integration branch has. A hotfix cut from
the wrong base reads `true` there, and its PR would take the whole integration to the primary.

Exit 0 answered (an empty list included) · 2 refusal."""
from __future__ import annotations

import os

from quenching.common.config import GitFlowRefusal, declared_hotfix_preflight, load_config
from quenching.common.git import _git, _git_run
from quenching.common.output import OK, REFUSAL, emit, emit_err
from quenching.common.workref import branch_type
from quenching.specs.areas import glob_match


def carries_integration(repo: str, integration: str, release: str) -> bool | None:
    """Whether HEAD holds a commit `integration` has and `release` lacks: some merge base of HEAD
    with the integration is outside the primary. None when git cannot answer."""
    code, out, _ = _git_run(repo, "merge-base", "--all", integration, "HEAD")
    bases = out.split()
    if code != 0 or not bases:
        return None
    code, out, _ = _git_run(repo, "rev-list", "--max-count=1", *bases, "--not", release)
    return bool(out.strip()) if code == 0 else None


def matching(entries: list[dict], paths: list[str]) -> list[dict]:
    """The entries with a glob matching one of `paths`, each with the paths it matched."""
    rows = []
    for entry in entries:
        matched = [p for p in paths if any(glob_match(g, p) for g in entry["paths"])]
        if matched:
            rows.append({"run": entry["run"], "paths": entry["paths"], "matched": matched})
    return rows


def cmd_hotfix_checks(args) -> int:
    from quenching.git.base import branch_flow

    cwd = os.getcwd()
    repo = _git(cwd, "rev-parse", "--show-toplevel").strip()
    if not repo:
        return emit_err(args.json, {"code": "git-hotfix-no-repo", "exit": REFUSAL,
                                    "message": "not inside a git repository"})
    cfg = load_config(repo, detect_provider_info=False)
    try:
        flow = branch_flow(repo, cfg)
    except GitFlowRefusal as exc:
        return emit_err(args.json, exc.err)
    base = args.base or f"origin/{flow['releaseBranch']}"
    code, out, err = _git_run(repo, "diff", "--name-only", "--no-renames", "-z", "--end-of-options",
                              f"{base}...HEAD")
    if code != 0:
        return emit_err(args.json, {"code": "git-hotfix-diff-failed", "exit": REFUSAL, "base": base,
                                    "message": f"no diff against `{base}`: {err.strip()}",
                                    "remedy": "fetch the primary, or pass --base <ref>"})
    entries, malformed = declared_hotfix_preflight(cfg)
    checks = matching(entries, [p for p in out.split("\0") if p])
    branch = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").strip() or None
    carries = (carries_integration(repo, f"origin/{flow['base']}", f"origin/{flow['releaseBranch']}")
               if flow["flow"] == "integration" else None)
    lines = [f"run: {row['run']}  ({', '.join(row['matched'][:3])}"
             f"{', …' if len(row['matched']) > 3 else ''})" for row in checks]
    lines += [f"malformed: {item}" for item in malformed]
    if carries:
        lines.append(f"HEAD carries commits only `{flow['base']}` has: cut the hotfix from "
                     f"origin/{flow['releaseBranch']}")
    emit(args.json, {"ok": True, "base": base, "branch": branch, "branchType": branch_type(branch),
                     "carriesIntegration": carries, "checks": checks, "malformed": malformed},
         "\n".join(lines) or "no preflight command matches this diff")
    return OK
