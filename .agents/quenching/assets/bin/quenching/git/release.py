"""`cq git release draft|tag|publish|status` — the changelog entry travels with the tag, and the tag
reaches the provider's own release surface (spec 2630).

* `draft` builds the `## <version>` entry from what accumulated since the previous tag: the body of
  `## Unreleased`, when the repository keeps one, and one line per merge of `<from>..<to>` with its
  PR number and spec id. Without `--write` it only prints; with it, it writes `CHANGELOG.md`.
* `tag` commits `CHANGELOG.md` alone on the primary branch (`QUENCHING_RELEASE=1`, the only direct
  write the branch-protection githooks let through) and creates the annotated tag whose message is
  the entry. It never pushes: publishing is the caller's, after it.
* `status` says which stages of the release are on, which are done and what comes next
  (`release_status.py`, spec 2701).
* `publish` reads the entry back and publishes it where the provider has a surface: a GitHub
  Release (`gh release create --verify-tag`, or `gh release edit` when it already exists), and on
  Azure DevOps, whose repositories have no release object, the annotated tag on `origin` and its
  web link. A provider neither host names is refused, never guessed.

Exit 0 ok · 1 the provider's tool refused · 2 refusal, nothing written."""
from __future__ import annotations

import os
import re
from urllib.parse import quote

from quenching.common.changelog import entry_body, has_entry, insert_entry, tag_message, unreleased_body
from quenching.common.config import infer_release_branch, load_config
from quenching.common.git import _git, _git_run, origin_head_branch, status_records
from quenching.common.io import read_text, write_text
from quenching.common.output import FINDINGS, OK, REFUSAL, emit, emit_err
from quenching.common.remote import azure_target

VERSION_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
CHANGELOG = "CHANGELOG.md"
_PR_RES = (re.compile(r"^Merge pull request #(\d+)"), re.compile(r"^Merged PR (\d+):"),
           re.compile(r"\(#(\d+)\)\s*$"))
_SPEC_RE = re.compile(r"(?:^|[\s/:])plan/(\d+)[-:]")
_SYNC_RE = re.compile(r"^Merge (?:remote-tracking )?branch ")


def _repo(cwd: str) -> str:
    return _git(cwd, "rev-parse", "--show-toplevel").strip()


def _refuse(as_json: bool, code: str, message: str, **extra) -> int:
    return emit_err(as_json, {"code": code, "exit": REFUSAL, "message": message, **extra})


def _version_ok(args) -> str | None:
    return args.release_version if VERSION_RE.match(args.release_version) else None


def merge_line(subject: str, body: str) -> dict:
    """One merge commit as `{pr, spec, title}`: the PR number the provider wrote into the subject,
    the spec id its `plan/<id>-` branch carries, and the title (GitHub keeps it in the body)."""
    pr = next((int(m.group(1)) for r in _PR_RES for m in [r.search(subject)] if m), None)
    spec = next((m.group(1) for m in [_SPEC_RE.search(subject) or _SPEC_RE.search(body)] if m), None)
    title = subject
    if subject.startswith("Merge pull request #"):
        title = next((ln.strip() for ln in body.splitlines() if ln.strip()), subject)
    else:
        title = re.sub(r"^Merged PR \d+:\s*", "", subject)
        title = re.sub(r"\s*\(#\d+\)\s*$", "", title)
    title = re.sub(r"^plan/\d+(?:-[\w.-]+)?:\s*", "", title)
    return {"pr": pr, "spec": spec, "title": title}


def merges(repo: str, start: str | None, end: str) -> list[dict]:
    """The merges the tip's own line received in `start..end`, sync merges of a branch left out."""
    rng = f"{start}..{end}" if start else end
    out = _git(repo, "log", "--merges", "--first-parent", "--format=%H%x1f%s%x1f%b%x1e", rng)
    rows = []
    for record in out.split("\x1e"):
        fields = record.strip("\n").split("\x1f")
        if len(fields) < 3 or not fields[0] or _SYNC_RE.match(fields[1]):
            continue
        rows.append({"sha": fields[0], **merge_line(fields[1], fields[2])})
    return rows


def _render(rows: list[dict]) -> str:
    lines = []
    for row in rows:
        refs = [f"#{row['pr']}" if row["pr"] else None, f"spec {row['spec']}" if row["spec"] else None]
        refs = [r for r in refs if r]
        lines.append(f"- {row['title']}" + (f" ({', '.join(refs)})" if refs else ""))
    return "\n".join(lines)


def draft_body(unreleased: str, rows: list[dict]) -> str:
    listed = _render(rows)
    if unreleased and listed:
        return f"{unreleased}\n\n### Pull requests\n\n{listed}"
    return unreleased or listed


def cmd_draft(args) -> int:
    version = _version_ok(args)
    if not version:
        return _refuse(args.json, "git-release-bad-version", f"'{args.release_version}' is not shaped X.Y.Z")
    repo = _repo(os.getcwd())
    if not repo:
        return _refuse(args.json, "git-release-no-repo", "not inside a git repository")
    end = args.to or "HEAD"
    start = args.since
    if start is None:
        code, out, _ = _git_run(repo, "describe", "--tags", "--abbrev=0", end)
        start = out.strip() if code == 0 else None
    path = os.path.join(repo, CHANGELOG)
    text = read_text(path) or ""
    exists = has_entry(text, version)
    rows = merges(repo, start, end)
    body = entry_body(text, version) if exists else draft_body(unreleased_body(text), rows)
    written = False
    if args.write and not exists:
        write_text(path, insert_entry(text, version, body))
        written = True
    payload = {"ok": True, "version": version, "since": start, "to": end, "merges": rows,
               "exists": exists, "written": written, "path": CHANGELOG, "body": body}
    human = f"## {version}\n\n{body}\n" + (f"\n(written to {CHANGELOG})" if written else "")
    emit(args.json, payload, human)
    return OK


def _primary(repo: str) -> str:
    cfg = load_config(repo)
    init_default = _git(repo, "config", "init.defaultBranch").strip() or None
    return infer_release_branch(cfg, origin_head_branch(repo), init_default)


def cmd_tag(args) -> int:
    version = _version_ok(args)
    if not version:
        return _refuse(args.json, "git-release-bad-version", f"'{args.release_version}' is not shaped X.Y.Z")
    repo = _repo(os.getcwd())
    if not repo:
        return _refuse(args.json, "git-release-no-repo", "not inside a git repository")
    primary = _primary(repo)
    current = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if current != primary:
        return _refuse(args.json, "git-release-wrong-branch",
                       f"this checkout is on '{current}', not the primary branch '{primary}'",
                       branch=current, primaryBranch=primary)
    code, status, err = _git_run(repo, "status", "--porcelain", "-z", "--untracked-files=all", raw=True)
    if code != 0:
        return _refuse(args.json, "git-release-git-failed", f"git status failed: {err.strip()}")
    changed = [rec[1] for rec in status_records(status)]
    dirty = [p for p in changed if p != CHANGELOG]
    if dirty:
        return _refuse(args.json, "git-release-dirty",
                       "the tree has changes besides CHANGELOG.md: " + ", ".join(dirty), paths=dirty)
    text = read_text(os.path.join(repo, CHANGELOG)) or ""
    if not has_entry(text, version):
        return _refuse(args.json, "git-release-no-entry", f"CHANGELOG.md has no entry ## {version}",
                       remedy=f"cq git release draft {version} --write")
    if _git_run(repo, "rev-parse", "-q", "--verify", f"refs/tags/{version}")[0] == 0:
        return _refuse(args.json, "git-release-tag-exists", f"the tag {version} already exists")
    env = {**os.environ, "QUENCHING_RELEASE": "1"}
    subject = f"release: {version}"
    committed = CHANGELOG in changed
    if committed:
        code, _, err = _git_run(repo, "add", "--", CHANGELOG)
        if code == 0:
            code, _, err = _git_run(repo, "commit", "-m", subject, "--", CHANGELOG, env=env)
        if code != 0:
            return _refuse(args.json, "git-release-git-failed", f"the release commit failed: {err.strip()}",
                           step="commit")
    commit = _git(repo, "rev-parse", "HEAD").strip()
    body = entry_body(text, version)
    code, _, err = _git_run(repo, "tag", "-a", version, "--cleanup=verbatim", "-F", "-",
                            stdin=tag_message(subject, body), env=env)
    if code != 0:
        undone = committed and _git_run(repo, "reset", "--soft", "HEAD~1")[0] == 0
        return _refuse(args.json, "git-release-git-failed", f"git tag failed: {err.strip()}",
                       step="tag", partial=committed and not undone, commit=commit)
    emit(args.json, {"ok": True, "version": version, "tag": version, "branch": primary,
                     "commit": commit, "committed": committed, "notes": body},
         f"tagged {version} on {primary} ({commit[:7]}); push it, then `cq git release publish {version}`")
    return OK


def notes_for(repo: str, tag: str) -> str:
    """The entry for `tag` in CHANGELOG.md (also as `X.Y.Z` for a `vX.Y.Z` tag), else the annotated
    tag's own body."""
    text = read_text(os.path.join(repo, CHANGELOG)) or ""
    for name in (tag, tag[1:] if tag.startswith("v") else None):
        body = entry_body(text, name) if name else None
        if body:
            return body
    return _git(repo, "tag", "-l", "--format=%(contents:body)", tag).strip()


def _remote_tag(repo: str, remote: str, tag: str) -> tuple[bool | None, bool]:
    """Whether `remote` holds the tag (None when git could not answer), and whether it is annotated."""
    code, out, _ = _git_run(repo, "ls-remote", "--tags", remote, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}")
    if code != 0:
        return None, False
    refs = {line.split("\t", 1)[1] for line in out.splitlines() if "\t" in line}
    return f"refs/tags/{tag}" in refs, f"refs/tags/{tag}^{{}}" in refs


def _remote_url(repo: str, remote: str) -> str:
    return _git(repo, "remote", "get-url", remote).strip()


def _gh(*argv: str, stdin: str | None = None) -> tuple[int, str, str]:
    from quenching.git.pull import _tool
    return _tool("gh", *argv, stdin=stdin)


def cmd_publish(args) -> int:
    tag = _version_ok(args)
    if not tag:
        return _refuse(args.json, "git-release-bad-version", f"'{args.release_version}' is not shaped X.Y.Z")
    repo = _repo(os.getcwd())
    if not repo:
        return _refuse(args.json, "git-release-no-repo", "not inside a git repository")
    provider = load_config(repo).get("provider")
    if provider not in ("github", "azure-boards"):
        return _refuse(args.json, "git-release-no-provider",
                       "origin names neither GitHub nor Azure DevOps; the release stays the tag",
                       remedy="declare `backend` for an SSH alias, or publish the release by hand")
    notes = notes_for(repo, tag)
    if not notes:
        return _refuse(args.json, "git-release-no-notes",
                       f"neither CHANGELOG.md ## {tag} nor the tag message carries notes",
                       remedy=f"cq git release draft {tag} --write")
    present, annotated = _remote_tag(repo, args.remote, tag)
    if present is None:
        return _refuse(args.json, "git-release-remote-unreadable", f"git could not read the tags of {args.remote}")
    if not present:
        return _refuse(args.json, "git-release-tag-unpushed", f"{args.remote} has no tag {tag}",
                       remedy=f"QUENCHING_RELEASE=1 git push {args.remote} <primary> {tag}")
    base = {"tag": tag, "provider": provider, "annotated": annotated, "notes": notes}
    if provider == "azure-boards":
        target = azure_target(_remote_url(repo, args.remote))
        url = (f"{target[0]}/{quote(target[1])}/_git/{quote(target[2])}?version=GT{quote(tag)}"
               if target else None)
        emit(args.json, {"ok": True, **base, "kind": "tag", "action": "none", "url": url},
             f"Azure DevOps has no release object: the annotated tag {tag} is the release"
             + (f" — {url}" if url else ""))
        return OK
    code, out, _ = _gh("release", "view", tag, "--json", "url", "--jq", ".url")
    if code == 0:
        action = "edit"
        code, _, err = _gh("release", "edit", tag, "--notes-file", "-", stdin=notes)
        url = out.strip()
    else:
        action = "create"
        argv = ["release", "create", tag, "--verify-tag", "--title", tag, "--notes-file", "-"]
        if args.draft:
            argv.append("--draft")
        code, out, err = _gh(*argv, stdin=notes)
        url = out.strip().splitlines()[-1] if out.strip() else None
    if code != 0:
        return emit_err(args.json, {"code": "git-release-gh-failed", "exit": FINDINGS, **base,
                                    "action": action, "message": f"gh release {action} failed: {err.strip()}"})
    emit(args.json, {"ok": True, **base, "kind": "release", "action": action, "url": url},
         f"GitHub Release {tag} {action}d" + (f" — {url}" if url else ""))
    return OK


def _status(args) -> int:
    from quenching.git.release_status import cmd_status
    return cmd_status(args)


ACTIONS = {"draft": cmd_draft, "tag": cmd_tag, "publish": cmd_publish, "status": _status}


def cmd_release(args) -> int:
    return ACTIONS[args.action](args)


def add_parser(sub) -> None:
    sp = sub.add_parser("release", help="the stages of a release: where it stands, the changelog entry, the "
                                          "annotated tag and the provider's release")
    rel = sp.add_subparsers(dest="action", required=True)
    pp = rel.add_parser("draft", help="the ## <version> entry from ## Unreleased and the merges since the "
                                      "previous tag; --write puts it in CHANGELOG.md")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the version the entry is for")
    pp.add_argument("--since", metavar="REF", help="the previous release (default: the last tag before --to)")
    pp.add_argument("--to", metavar="REF", help="the tip to tag (default: HEAD)")
    pp.add_argument("--write", action="store_true", help="write the entry into CHANGELOG.md")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("tag", help="on the primary branch: commit CHANGELOG.md alone and create the "
                                    "annotated tag whose message is the entry; never pushes")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the tag to create")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("publish", help="after the tag is pushed: a GitHub Release with the entry, or "
                                        "on Azure DevOps the tag's link")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the pushed tag")
    pp.add_argument("--remote", default="origin", metavar="NAME", help="default: origin")
    pp.add_argument("--draft", action="store_true", help="GitHub only: a draft release")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("status", help="the release's stages: which are on and why, the signal of each "
                                       "and the next one; writes nothing")
    pp.add_argument("--spec", metavar="ID", help="the conducting spec")
    pp.add_argument("--remote", default="origin", metavar="NAME", help="default: origin")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
