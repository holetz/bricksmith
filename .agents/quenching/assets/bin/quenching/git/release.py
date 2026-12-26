"""`cq git release draft|tag|publish|status` — the changelog entry travels with the tag, and the tag
reaches the provider's own release surface (spec 2630).

* `draft` builds the `## <version>` entry from what accumulated since the previous tag: the body of
  `## Unreleased`, when the repository keeps one, the `changelog.d/<id>.md` fragments `<to>` has and
  `<from>` lacks, and one line per merge of `<from>..<to>` with its PR number and spec id. Without `--write` it only prints; with it, it writes `CHANGELOG.md`.
* `tag` commits `CHANGELOG.md` alone on the primary branch (`QUENCHING_RELEASE=1`, the only direct
  write the branch-protection githooks let through) and creates the annotated tag whose message is
  the entry. It never pushes: publishing is `push`'s.
* `push` sends the primary branch and that tag in one `--atomic` push (spec 2872): only from the
  clean primary, the entry present, the tag annotated and on HEAD, the version artifacts in lockstep
  and the remote a fast-forward. It reads the one resolved push URL and pushes by the remote's name, so the
  `pre-push` gates judge it as any push; the URL is resolved again right before. `QUENCHING_RELEASE=1`, set for that one git call. A second run has
  nothing to push. An agent's call publishes only on a person's accept in that moment, asked by the
  MCP server; declined, or with nobody to ask (the CLI), nothing is pushed.
* `status` says which stages of the release are on, which are done and what comes next
  (`release_status.py`, spec 2701).
* The push command handed to a person runs from any directory: it enters the checkout that holds the
  primary branch and calls that checkout's own `cq` (spec 2891).
* `publish` reads the entry back and publishes it where the provider has a surface: a GitHub
  Release (`gh release create --verify-tag`, or `gh release edit` when it already exists), and on
  Azure DevOps, whose repositories have no release object, the annotated tag on `origin` and its
  web link. A provider neither host names is refused, never guessed.

Exit 0 ok · 1 the provider's tool refused · 2 refusal, nothing written."""
from __future__ import annotations

import os
import re
import sys
from urllib.parse import quote

from quenching.common.changelog import entry_body, has_entry, insert_entry, tag_message, unreleased_body
from quenching.common.config import infer_release_branch, load_config
from quenching.common.git import _git, _git_run, origin_head_branch, status_records
from quenching.common.io import read_text, write_text
from quenching.common.output import FINDINGS, OK, REFUSAL, emit, emit_err, shell_line
from quenching.common.remote import azure_target, without_credentials
from quenching.common.workref import branch_spec, merged_spec
from quenching.mcp.server import confirm
from quenching.specs.roles import is_agent_run

VERSION_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
CHANGELOG = "CHANGELOG.md"
FRAGMENTS = "changelog.d"
# `<id>.md` or `<id>-<slug>.md` only: a target's towncrier (`12.feature.md`) or scriv fragments are not ours.
_FRAGMENT_RE = re.compile(rf"^{re.escape(FRAGMENTS)}/(\d+)(?:-[\w-]+)?\.md$")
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
    the spec id its work branch carries, and the title (GitHub keeps it in the body)."""
    pr = next((int(m.group(1)) for r in _PR_RES for m in [r.search(subject)] if m), None)
    spec = merged_spec(subject) or next(
        (m.group(1) for m in [_SPEC_RE.search(subject) or _SPEC_RE.search(body)] if m), None)
    title = subject
    if subject.startswith("Merge pull request #"):
        title = next((ln.strip() for ln in body.splitlines() if ln.strip()), subject)
    else:
        title = re.sub(r"^Merged PR \d+:\s*", "", subject)
        title = re.sub(r"\s*\(#\d+\)\s*$", "", title)
    title = re.sub(r"^plan/\d+(?:-[\w.-]+)?:\s*", "", title)
    prefix, _, rest = title.partition(": ")
    title = rest if branch_spec(prefix) else title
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


def _version_tags(repo: str, end: str) -> dict[str, str]:
    """`{tag: commit}` of the version tags (`VERSION_RE`) that `end` reaches."""
    code, out, _ = _git_run(repo, "for-each-ref", f"--merged={end}",
                            "--format=%(refname:strip=2) %(objectname) %(*objectname)", "refs/tags")
    rows = [line.split() for line in out.splitlines()] if code == 0 else []
    return {row[0]: row[-1] for row in rows if VERSION_RE.match(row[0])}


def previous_tag(repo: str, end: str) -> str | None:
    """The version tag nearest to `end`, None when it reaches none: any other tag (`deploy-prod`)
    says nothing about where the previous release was."""
    from quenching.git.release_status import _last_tag   # it imports this module
    tags = _version_tags(repo, end)
    return _last_tag(repo, end, tags)[0] if tags else None


def fragments(repo: str, start: str | None, end: str, skip_released: bool) -> list[tuple[str, str, str]]:
    """`(path, id, text)` of each changelog fragment `end` added since `start`, in id order. Read from
    git's trees and never deleted. `skip_released`, for a `start` found here and never one a person
    named: one in the tree of any version tag `end` reaches was released, even where `start` is an
    older maintenance tag."""
    args = (("diff", "--name-only", "-z", "--no-renames", "--diff-filter=A", start, end) if start
            else ("ls-tree", "-r", "--name-only", "-z", end))
    code, out, _ = _git_run(repo, *args, "--", FRAGMENTS, raw=True)
    found = [(int(m.group(1)), m.group(0), m.group(1)) for path in (out.split("\0") if code == 0 else [])
             for m in [_FRAGMENT_RE.match(path)] if m]
    released = {path for commit in set(_version_tags(repo, end).values()) if skip_released
                for path in _git(repo, "ls-tree", "-r", "--name-only", commit, "--", FRAGMENTS).splitlines()}
    found = [row for row in found if row[1] not in released]
    texts = ((path, key, _git(repo, "show", f"{end}:{path}").strip()) for _, path, key in sorted(found))
    return [row for row in texts if row[2]]


def uncited_fragments(repo: str, body: str) -> list[str]:
    """The fragments new since the previous version tag that `body` does not carry. A person may
    reword one, so its whole text (whitespace aside) or its spec id as a number counts."""
    said = " ".join(body.split())
    return [path for path, key, text in fragments(repo, previous_tag(repo, "HEAD"), "HEAD", True)
            if " ".join(text.split()) not in said
            and not re.search(rf"(?<![\w.])(?<!\d-){key}(?![\w]|[.-]\d)", said)]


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
        start = previous_tag(repo, end)
    path = os.path.join(repo, CHANGELOG)
    text = read_text(path) or ""
    exists = has_entry(text, version)
    rows = merges(repo, start, end)
    pending = [unreleased_body(text), *(t for _, _, t in fragments(repo, start, end, args.since is None))]
    body = entry_body(text, version) if exists else draft_body("\n".join(filter(None, pending)), rows)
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


def _primary_checkout(repo: str, primary: str) -> str | None:
    for block in _git(repo, "worktree", "list", "--porcelain").split("\n\n"):
        lines = block.splitlines()
        if f"branch refs/heads/{primary}" in lines:
            path = lines[0].removeprefix("worktree ")
            if os.path.isdir(path):
                return path
    return None


def person_push(repo: str, primary: str, version: str, remote: str, action: str = "push") -> str | None:
    """The line a person pastes, from any directory, to send the release (or to `tag` it again):
    None when no checkout is on `primary`, where either would only be refused."""
    checkout = _primary_checkout(repo, primary)
    if checkout is None:
        return None
    own = (os.path.join(checkout, *parts, "bin", "cq")
           for parts in (("quenching", "assets"), (".agents", "quenching")))
    running = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "cq")
    cq = next((path for path in own if os.path.isfile(path)), running)
    enter = ["cd", "/d", checkout] if os.name == "nt" else ["cd", checkout]
    push = [sys.executable, cq, "git", "release", action, version,
            *([] if remote == "origin" else ["--remote", remote])]
    return f"{shell_line(enter)} && {shell_line(push)}"


def no_primary_checkout(primary: str) -> str:
    return (f"no checkout is on the primary branch '{primary}': check it out, or add a worktree of it, "
            "then read the release status again")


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
                       remedy=shell_line(["cq", "git", "release", "draft", version, "--write"]))
    if not entry_body(text, version):
        return _refuse(args.json, "git-release-empty-entry",
                       f"CHANGELOG.md ## {version} has no body: write what the release carries")
    if _git_run(repo, "rev-parse", "-q", "--verify", f"refs/tags/{version}")[0] == 0:
        return _refuse(args.json, "git-release-tag-exists", f"the tag {version} already exists")
    body = entry_body(text, version)
    missing = [] if args.allow_missing_fragments else uncited_fragments(repo, body)
    if missing:
        return _refuse(args.json, "git-release-fragment-missing",
                       f"CHANGELOG.md ## {version} does not carry {', '.join(missing)}: add their lines "
                       "to the entry and run this again, or pass --allow-missing-fragments where the "
                       "entry already says it in other words",
                       paths=missing, remedy=shell_line(["cq", "git", "release", "tag", version]))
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
    code, _, err = _git_run(repo, "tag", "-a", version, "--cleanup=verbatim", "-F", "-",
                            stdin=tag_message(subject, body), env=env)
    if code != 0:
        undone = committed and _git_run(repo, "reset", "--soft", "HEAD~1")[0] == 0
        return _refuse(args.json, "git-release-git-failed", f"git tag failed: {err.strip()}",
                       step="tag", partial=committed and not undone, commit=commit)
    emit(args.json, {"ok": True, "version": version, "tag": version, "branch": primary,
                     "commit": commit, "committed": committed, "notes": body},
         f"tagged {version} on {primary} ({commit[:7]}); `{shell_line(['cq', 'git', 'release', 'push', version])}`, then "
         f"`{shell_line(['cq', 'git', 'release', 'publish', version])}`")
    return OK


def _push_target(repo: str, remote: str) -> tuple[str, str | None]:
    """`(url, None)`, the one URL `git push <remote>` writes to, else `("", code)`. A URL handed
    back to git is rewritten by `url.*.insteadOf` again, so one a rule would still match is refused."""
    code, out, _ = _git_run(repo, "remote", "get-url", "--push", "--all", remote)
    urls = out.splitlines()
    if code != 0 or not urls:
        return "", "git-release-remote-unreadable"
    if len(urls) > 1:
        return "", "git-release-many-urls"
    _, rules, _ = _git_run(repo, "config", "--get-regexp", r"^url\..*\.(insteadof|pushinsteadof)$")
    prefixes = [line.partition(" ")[2] for line in rules.splitlines()]
    if any(prefix and urls[0].startswith(prefix) for prefix in prefixes):
        return "", "git-release-url-rewritten"
    if urls[0] in _git_run(repo, "remote")[1].split():
        return "", "git-release-url-is-a-remote"  # `ls-remote` would read that remote instead
    return urls[0], None


def _shown(text: str) -> str:
    """A URL, or git's message quoting one, with no credential and no query."""
    return re.sub(r"\?[^\s'\"]+", "?***", without_credentials(text))


def cmd_push(args) -> int:
    from quenching.git.push import PUBLISH, remote_ok
    from quenching.specs.release import lockstep_error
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
    if status.strip("\0"):
        paths = [record[1] for record in status_records(status)]
        return _refuse(args.json, "git-release-dirty", "the tree is not clean: " + ", ".join(paths), paths=paths)
    bare = version.removeprefix("v")
    text = read_text(os.path.join(repo, CHANGELOG)) or ""
    if not (has_entry(text, version) or has_entry(text, bare)):
        return _refuse(args.json, "git-release-no-entry", f"CHANGELOG.md has no entry ## {version}")
    drift = lockstep_error(repo, bare)
    if drift:
        return _refuse(args.json, "git-release-lockstep", drift)
    head = _git(repo, "rev-parse", "HEAD").strip()
    branch_ref, tag_ref = f"refs/heads/{primary}", f"refs/tags/{version}"
    if _git_run(repo, "cat-file", "-t", tag_ref)[1].strip() != "tag":
        return _refuse(args.json, "git-release-tag-missing", f"there is no annotated tag {version}",
                       remedy=shell_line(["cq", "git", "release", "tag", version]))
    if _git(repo, "rev-parse", f"{tag_ref}^{{commit}}").strip() != head:
        return _refuse(args.json, "git-release-tag-not-head", f"the tag {version} is not on HEAD")
    if not remote_ok(repo, args.remote):
        return _refuse(args.json, "git-release-remote-unreadable", f"not a configured remote: {args.remote}")
    url, refused = _push_target(repo, args.remote)
    if refused:
        return _refuse(args.json, refused, f"{args.remote} has no single push URL git will use as it is")
    shown = _shown(url)
    code, out, err = _git_run(repo, "ls-remote", "--", url, branch_ref, tag_ref)
    if code != 0:
        return _refuse(args.json, "git-release-remote-unreadable", f"git could not read {args.remote}: {_shown(err.strip())}")
    held = dict(line.split("\t")[::-1] for line in out.splitlines() if "\t" in line)
    wanted = {branch_ref: head, tag_ref: _git(repo, "rev-parse", tag_ref).strip()}
    if tag_ref in held and held[tag_ref] != wanted[tag_ref]:
        return _refuse(args.json, "git-release-tag-conflict", f"{args.remote} holds another tag {version}")
    if branch_ref in held and _git_run(repo, "merge-base", "--is-ancestor", held[branch_ref], head)[0] != 0:
        return _refuse(args.json, "git-release-not-fast-forward",
                       f"{args.remote}'s {primary} has commits this checkout does not: bring them in first")
    missing = [ref for ref, sha in wanted.items() if held.get(ref) != sha]
    base = {"ok": True, "version": version, "remote": args.remote, "url": shown, "commit": head,
            "pushed": missing}
    if not missing:
        message = f"nothing to push: {args.remote} already has {primary} at {head[:7]} and the tag {version}"
        emit(args.json, {**base, "message": message}, message)
        return OK
    if is_agent_run():
        span = f"{held[branch_ref]}..{head}" if branch_ref in held else head
        commits = int(_git(repo, "rev-list", "--count", span).strip())
        what = (f"version {version}, tag {version}, branch {primary} at {head[:7]}, "
                f"{commits} commit{'' if commits == 1 else 's'}, to {args.remote} ({shown})")
        if confirm(f"Publish the release? {what}.") is not True:
            command = person_push(repo, primary, version, args.remote)   # this checkout is on it
            return _refuse(args.json, "git-release-unconfirmed",
                           f"nothing was pushed: publishing ({what}) takes a person's confirmation, "
                           f"and none was given. A person runs `{command}` in their own terminal.",
                           version=version, tag=version, branch=primary, commits=commits,
                           remote=args.remote, url=shown, remedy=command)
    if _push_target(repo, args.remote)[0] != url:
        return _refuse(args.json, "git-release-remote-changed",
                       f"nothing was pushed: {args.remote} no longer points at {shown}, the URL "
                       "that was confirmed")
    # By sha: what was confirmed, whatever the branch does while the person reads.
    code, _, err = _git_run(repo, *PUBLISH, "push", "--atomic", "--porcelain", "--no-follow-tags", "--",
                            args.remote, f"{head}:{branch_ref}", f"{wanted[tag_ref]}:{tag_ref}",
                            env={**os.environ, "QUENCHING_RELEASE": "1"})
    if code != 0:
        return emit_err(args.json, {"code": "git-release-push-refused", "exit": FINDINGS,
                                    "message": f"push refused, nothing published: {_shown(err.strip())}"})
    message = f"pushed {', '.join(missing)} to {args.remote} ({shown})"
    emit(args.json, {**base, "message": message}, message)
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


def _provider_of(repo: str) -> str | None:
    return load_config(repo).get("provider")


def provider_release(repo: str, tag: str) -> tuple[str, str | None]:
    """`(state, gh's message)`: `present`, `missing`, `unknown` when gh could not answer, or `none`
    where the provider has no release object and the tag is the release."""
    if _provider_of(repo) != "github":
        return "none", None
    code, _, err = _gh("release", "view", tag, "--json", "url", "--jq", ".url")
    if code == 0:
        return "present", None
    return ("missing", None) if "release not found" in err.lower() else ("unknown", err.strip())


def cmd_publish(args) -> int:
    tag = _version_ok(args)
    if not tag:
        return _refuse(args.json, "git-release-bad-version", f"'{args.release_version}' is not shaped X.Y.Z")
    repo = _repo(os.getcwd())
    if not repo:
        return _refuse(args.json, "git-release-no-repo", "not inside a git repository")
    provider = _provider_of(repo)
    if provider not in ("github", "azure-boards"):
        return _refuse(args.json, "git-release-no-provider",
                       "origin names neither GitHub nor Azure DevOps; the release stays the tag",
                       remedy="declare `backend` for an SSH alias, or publish the release by hand")
    notes = notes_for(repo, tag)
    if not notes:
        return _refuse(args.json, "git-release-no-notes",
                       f"neither CHANGELOG.md ## {tag} nor the tag message carries notes",
                       remedy=shell_line(["cq", "git", "release", "draft", tag, "--write"]))
    present, annotated = _remote_tag(repo, args.remote, tag)
    if present is None:
        return _refuse(args.json, "git-release-remote-unreadable", f"git could not read the tags of {args.remote}")
    if not present:
        primary = _primary(repo)
        return _refuse(args.json, "git-release-tag-unpushed", f"{args.remote} has no tag {tag}",
                       remedy=person_push(repo, primary, tag, args.remote) or no_primary_checkout(primary))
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


ACTIONS = {"draft": cmd_draft, "tag": cmd_tag, "push": cmd_push, "publish": cmd_publish, "status": _status}


def cmd_release(args) -> int:
    return ACTIONS[args.action](args)


def add_parser(sub) -> None:
    sp = sub.add_parser("release", help="the stages of a release: where it stands, the changelog entry, the "
                                          "annotated tag and the provider's release")
    rel = sp.add_subparsers(dest="action", required=True)
    pp = rel.add_parser("draft", help="the ## <version> entry from ## Unreleased, the changelog.d fragments and the "
                                      "merges since the previous tag; --write puts it in CHANGELOG.md")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the version the entry is for")
    pp.add_argument("--since", metavar="REF", help="the previous release (default: the last version tag before --to)")
    pp.add_argument("--to", metavar="REF", help="the tip to tag (default: HEAD)")
    pp.add_argument("--write", action="store_true", help="write the entry into CHANGELOG.md")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("tag", help="on the primary branch: commit CHANGELOG.md alone and create the "
                                    "annotated tag whose message is the entry; never pushes")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the tag to create")
    pp.add_argument("--allow-missing-fragments", action="store_true",
                    help="tag although the entry carries neither a new changelog.d fragment nor its id")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("push", help="from the clean primary branch: push it and the version's annotated "
                                     "tag in one atomic push; a second run has nothing to push")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the tag on HEAD")
    pp.add_argument("--remote", default="origin", metavar="NAME", help="default: origin")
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
