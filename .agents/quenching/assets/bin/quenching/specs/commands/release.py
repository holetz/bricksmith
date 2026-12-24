"""`release` — the mechanical half of a release: bump, commit, tag."""
from __future__ import annotations

import os
from pathlib import Path

from quenching.common.changelog import entry_body, tag_message
from quenching.common.git import _git, _git_run, origin_head_branch, path_text
from quenching.common.config import GitFlowRefusal, infer_release_branch, load_config
from quenching.common.modules import distribution_findings, load_manifest
from quenching.git.ignored import declared_regenerable
from quenching.specs.backends.base import stamp_refusal
from quenching.specs.commands.output import Emitter
from quenching.specs.release import (
    SEMVER_RE, bump_release_artifacts, dirty_paths, newly_tracked, regenerate_copies, repo_release_artifacts,
    rollback_release, stamp_released_version, untracked_files,
)


def _stamp_version(root: str, version: str) -> dict:
    """After the tag: `released.version` on every spec the promotes carried since the previous
    tag (spec 2613). Best effort — the tag already stands, so a store that cannot be opened or a
    write that refuses is reported in the payload, never an exit code."""
    try:
        from quenching.specs.backends import open_backend
        backend, err = open_backend(root)
        if err:
            return {"version": version, "stamped": [], "failed": [],
                    "skipped": err.get("message") or err.get("code") or "no spec store"}
        return stamp_released_version(backend, version)
    except Exception as exc:  # noqa: BLE001 — never undo a published tag over the stamp
        return {"version": version, "stamped": [], "failed": [], "skipped": str(exc)}


def cmd_release(args, root: str, out: Emitter) -> int:
    """Move the plugin's version-carrying artifacts to ONE new version, commit them,
    and tag that commit — the MECHANICAL half of a release. Judging what the number should
    be, whether a lone PR on the primary branch is a release or a habit, and the
    publication itself all belong to the command that calls this; see
    /docs/standards/git/branching.md.

    Refuses (exit 2) rather than guessing: a version not shaped X.Y.Z, a repository that is
    not this plugin's own checkout, a lockstep already disagreeing with itself, or a
    version that changes nothing."""
    if locked := stamp_refusal("`released.version` on the released specs"):
        return out.emit_err(args.json, locked)
    new_version = args.new_version
    if not SEMVER_RE.match(new_version):
        return out.emit_err(args.json, {"code": "sp-release-bad-version", "exit": 2,
                                        "version": new_version,
                                        "message": f"'{new_version}' is not shaped X.Y.Z"})

    repo = _git(os.getcwd(), "rev-parse", "--show-toplevel").strip()
    if not repo:
        return out.emit_err(args.json, {"code": "sp-release-no-repo", "exit": 2,
                                        "message": "not inside a git repository"})

    try:
        artifacts = repo_release_artifacts(repo)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return out.emit_err(args.json, {"code": "sp-release-not-plugin-repo", "exit": 2,
                                      "message": f"module manifest refused: {exc}"})
    missing = [rel for rel, _ in artifacts
              if not os.path.isfile(os.path.join(repo, rel))]
    if missing:
        return out.emit_err(args.json, {"code": "sp-release-not-plugin-repo", "exit": 2,
                                        "missing": missing,
                                        "message": "this is not the plugin's own repository — "
                                                   "missing: " + ", ".join(missing)})

    # The bump must land on the PRIMARY branch: the release is a deliberate local act that
    # publishes from the branch the repository publishes to, so committing the bump from
    # any other checkout would tag a number the primary branch never received. The repo
    # above came from `os.getcwd()`; this guards which branch that checkout is on. The
    # primary is `shared.git.releaseBranch`, else `origin/HEAD`, `init.defaultBranch`,
    # `main` — never the integration branch a spec is cut from.
    cfg = load_config(root)
    init_default = _git(repo, "config", "init.defaultBranch").strip() or None
    try:
        primary = infer_release_branch(cfg, origin_head_branch(repo), init_default)
    except GitFlowRefusal as exc:
        return out.emit_err(args.json, exc.err)
    current = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if current != primary:
        return out.emit_err(args.json, {"code": "sp-release-wrong-branch", "exit": 2,
                                        "branch": current, "primaryBranch": primary,
                                        "message": f"this checkout is on '{current}', not the "
                                               f"primary branch '{primary}' — the "
                                               f"bump must be committed on the primary "
                                               f"branch so the release tag carries it"})

    rules = declared_regenerable(cfg)
    try:
        changed = dirty_paths(repo)
        dirty = [p for p in changed if p != "CHANGELOG.md"]
        before = untracked_files(repo, rules)
    except OSError as exc:
        return out.emit_err(args.json, {"code": "sp-release-git-failed", "exit": 2, "step": "status",
                                        "partial": False, "message": f"{exc}; nothing was written"})
    if dirty:
        return out.emit_err(args.json, {"code": "sp-release-dirty", "exit": 2, "paths": dirty,
                                        "message": "the tree has changes besides CHANGELOG.md "
                                                   "— the release commit carries only the "
                                                   "release: " + ", ".join(dirty)})

    try:
        with open(os.path.join(repo, "CHANGELOG.md"), "rb") as fh:
            changelog = fh.read()
    except OSError:
        changelog = None

    def refuse(code: str, message: str, **extra) -> int:
        """Exit 2 AFTER undoing what this run wrote, so a re-run starts from the entry state;
        when the undo itself fails the payload says `partial: true` and names what is left."""
        failures = rollback_release(repo, changelog, before, rules)
        if failures:
            extra.update(partial=True, rollbackFailures=failures)
            message += " — rollback incomplete, the tree is partially altered: " + "; ".join(failures)
        else:
            extra["partial"] = False
            message += " — everything this run wrote was undone; nothing was bumped"
        return out.emit_err(args.json, {"code": code, "exit": 2, "message": message, **extra})

    result = bump_release_artifacts(repo, new_version)
    if not result["ok"]:
        return out.emit_err(args.json, {"code": "sp-release-drift", "exit": 2,
                                        "message": result["error"]})

    failed = regenerate_copies(repo)
    if failed:
        return refuse("sp-release-regenerate-failed", f"regeneration failed at {failed}")

    # Generators must not remove a package's delivery route between the preflight and the tag.
    try:
        findings = distribution_findings(Path(repo), load_manifest(Path(repo)))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        findings = [str(exc)]
    if findings:
        return refuse("sp-release-distribution-failed", "; ".join(findings))

    # The tree was clean but for the CHANGELOG, so everything dirty now belongs to the release.
    code, _, err = _git_run(repo, "add", "-A")
    if code != 0:
        return refuse("sp-release-git-failed", f"git add failed: {err}", step="add")
    # Untracked at the start and yet not dirty means ignored: regeneration may have dropped the rule
    # that hid it, and the push would publish it.
    try:
        exposed = [path_text(p) for p in newly_tracked(repo, before)
                   if p != "CHANGELOG.md" or p not in changed]
    except OSError as exc:
        return refuse("sp-release-git-failed", str(exc), step="index")
    if exposed:
        return refuse("sp-release-git-failed",
                      "ignored before this run, these would enter the release commit: "
                      + ", ".join(exposed) + "; move them out of the repository or list them in "
                      ".git/info/exclude, then release again", step="ignored-file", paths=exposed)
    subject = f"release: {result['oldVersion']} -> {new_version}"
    # The branch protection githooks let only a release write the primary directly.
    env = {**os.environ, "QUENCHING_RELEASE": "1"}
    code, _, err = _git_run(repo, "commit", "-m", subject, env=env)
    if code != 0:
        return refuse("sp-release-git-failed", f"git commit failed: {err}", step="commit")
    # `git commit`'s own output is the summary, not a hash — report HEAD's bare hash so the
    # release command's self-check can compare it to `rev-parse <version>^{commit}`.
    commit_hash = _git(repo, "rev-parse", "HEAD").strip()
    # The tag carries the changelog entry, so the notes travel with it (spec 2630).
    try:
        with open(os.path.join(repo, "CHANGELOG.md"), encoding="utf-8") as fh:
            notes = entry_body(fh.read(), new_version) or ""
    except (OSError, UnicodeDecodeError):
        notes = ""
    code, _, err = _git_run(repo, "tag", "-a", new_version, "--cleanup=verbatim", "-F", "-",
                            stdin=tag_message(subject, notes), env=env)
    if code != 0:
        # The release commit is undone only while it is still HEAD and on no remote branch;
        # otherwise it may already be someone's base and is left for the release skill.
        head = _git(repo, "rev-parse", "HEAD").strip()
        published = _git(repo, "branch", "-r", "--contains", commit_hash).strip()
        if head == commit_hash and not published:
            code, _, soft_err = _git_run(repo, "reset", "--soft", "HEAD~1")
            if code == 0:
                return refuse("sp-release-git-failed", f"git tag failed: {err}", step="tag")
            err = f"{err} (and reset --soft failed: {soft_err.strip()})"
        return out.emit_err(args.json, {"code": "sp-release-git-failed", "exit": 2,
                                        "step": "tag", "partial": True, "commit": commit_hash,
                                        "message": f"git tag failed: {err} — the release commit "
                                                   f"{commit_hash[:7]} stays on {primary} untagged "
                                                   "(published or no longer HEAD); not undone"})

    released = _stamp_version(root, new_version)
    out.emit(args.json,
             {"ok": True, "oldVersion": result["oldVersion"], "newVersion": new_version,
              "branch": primary, "commit": commit_hash,
              "artifacts": result["artifacts"], "tag": new_version, "subject": subject, "notes": notes,
              "releasedVersion": released},
             f"release: {result['oldVersion']} -> {new_version}, tagged {new_version}; "
             f"released.version on {len(released['stamped'])} spec(s)")
    return 0
