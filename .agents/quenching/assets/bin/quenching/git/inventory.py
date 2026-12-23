"""`cq git inventory` — the specs the integration branch carries and the primary does not yet
(spec 2696), read from git alone.

The range is `<remote>/<release>..<remote>/<integration>` on the integration's first parent. Each
merge there is one spec's entry, identified in a chain: the branch its subject names
(`Merge pull request [#]N from [owner/]<branch>[ into <target>]`, `Merge branch '<branch>'`), read by
`workref.branch_spec`; then `Related work items: #<id>` in its body (Azure DevOps); then the anchor
of its commits' subjects (`workref.is_own_subject`). A merge none of them names, and a commit of one
parent on the integration's own line, go to `unowned` — never dropped, never applied.

A commit is already on the primary when a commit there carries `(cherry picked from commit <sha>)`
with its sha (the trailer first: a resolved conflict or a regeneration changes the patch), else when
`git cherry` finds an equivalent patch.

A spec with a revert in its history is never promoted by the verb (spec 2734): it goes to `reverted`,
with each revert, what is still to promote and the way to do it by hand. `This reverts commit <sha>`,
in the range or on the primary, reaches the spec that brought the revert and the specs of what it
undoes (`_reverts`), known by the commits' subjects, by their sources or by the merges that brought
them to either branch (`_bringers`). There only the trailer of a copy still standing proves a commit
promoted. A trailer inherited from the message of what was copied proves nothing (`copied_from`).

The store is never read: `dependsOn` and the recorded decisions are joined by whoever consumes the
payload. Nothing is fetched: the caller fetches `<remote>` first.

Exit 0 ok · 2 refusal (a flow that cannot resolve, a remote ref missing)."""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from quenching.common.config import GitFlowRefusal, load_config, resolve_promotion
from quenching.common.git import _git, _git_run
from quenching.common.output import OK, REFUSAL, emit, emit_err
from quenching.common.workref import branch_spec, is_own_subject

TRAILER_RE = re.compile(r"\(cherry picked from commit ([0-9a-f]{40})\)")
_REVERTS_RE = re.compile(r"^This reverts commit ([0-9a-f]{7,40})\b", re.M)   # `revert.reference` abbreviates
_PR_FROM_RE = re.compile(r"^Merge pull request #?(\d+) from (\S+?)(?: into \S+)?\s*$")
_MERGE_BRANCH_RE = re.compile(r"^Merge (?:remote-tracking )?branch '([^']+)'")
_AZURE_PR_RE = re.compile(r"^Merged PR (\d+):")
_WORK_ITEMS_RE = re.compile(r"Related work items:\s*#(\d+)")
_SQUASH_REMEDY = ("merge the spec's PR into the integration branch with a merge commit; "
                  "a commit of one parent is never promoted")
_UNKNOWN_REMEDY = ("name the spec in the merged branch (`plan/<id>-…`), in `Related work items: "
                   "#<id>` or in the commits' subjects")
_REVERTED_REMEDY = ("a spec with a revert in its history is promoted by hand: on a branch cut from the "
                    "primary, bring what the integration branch has of it, with one `(cherry picked "
                    "from commit <sha>)` line per sha in `commits`, and open its PR")


class InventoryRefusal(Exception):
    def __init__(self, err: dict) -> None:
        super().__init__(err["message"])
        self.err = err


def _refusal(code: str, message: str, **extra) -> InventoryRefusal:
    return InventoryRefusal({"code": code, "exit": REFUSAL, "message": message, **extra})


def _read(repo: str, *argv: str, stdin: str | None = None) -> str:
    """Stdout of one git read; a failure refuses, because an empty list here means "promoted"."""
    code, out, err = _git_run(repo, *argv, stdin=stdin)
    if code != 0:
        raise _refusal("git-inventory-git-failed",
                       f"git {argv[0]} failed: {(err or out).strip() or f'exit {code}'}")
    return out


def _branch_of(subject: str) -> str | None:
    found = _PR_FROM_RE.match(subject)
    if found:
        return found[2]
    found = _MERGE_BRANCH_RE.match(subject)
    return found[1] if found else None


def _spec_of_branch(branch: str | None) -> str | None:
    if not branch:
        return None
    # GitHub writes `owner/branch`; a branch name may itself hold a slash.
    return branch_spec(branch) or branch_spec(branch.partition("/")[2])


def _spec_of_subjects(commits: list[dict]) -> str | None:
    for commit in commits:
        candidate = branch_spec(commit["subject"].partition(": ")[0])
        if candidate and is_own_subject(commit["subject"], candidate):
            return candidate
    return None


def identify(subject: str, body: str, commits: list[dict]) -> tuple[str | None, str | None]:
    """`(spec id, how)` of one merge, `how` in `branch`, `workItem`, `subject`; `(None, None)`."""
    spec = _spec_of_branch(_branch_of(subject))
    if spec:
        return spec, "branch"
    found = _WORK_ITEMS_RE.search(body or "")
    if found:
        return found[1], "workItem"
    spec = _spec_of_subjects(commits)
    return (spec, "subject") if spec else (None, None)


def _pr_number(subject: str) -> int | None:
    found = _PR_FROM_RE.match(subject) or _AZURE_PR_RE.match(subject)
    if found:
        return int(found[1])
    found = re.search(r"\(#(\d+)\)\s*$", subject)
    return int(found[1]) if found else None


def _in_clone(repo: str, name: str) -> bool:
    """Whether this clone holds `name` and its first parent; a revert may name a commit it lacks."""
    code, _out, err = _git_run(repo, "rev-parse", "--verify", "--quiet", f"{name}^1")
    if code not in (0, 1):
        raise _refusal("git-inventory-git-failed", f"git rev-parse failed: {err.strip() or f'exit {code}'}")
    return code == 0


def _commits(repo: str, *revs: str) -> tuple[list[dict], list[str]]:
    """`(non-merge commits, merge shas)` of `revs`, a parent before its child; each commit with its
    paths."""
    out = _read(repo, "log", "--reverse", "--topo-order", "--name-only",
                "--format=%x1e%H%x1f%P%x1f%s%x1d", *revs, "--")
    rows, merges = [], []
    for record in out.split("\x1e"):
        if not record.strip():
            continue
        head, _, names = record.partition("\x1d")
        fields = head.split("\x1f")
        if len(fields) < 3 or not fields[0]:
            continue
        if len(fields[1].split()) > 1:
            merges.append(fields[0])
            continue
        rows.append({"sha": fields[0], "subject": fields[2],
                     "paths": [n for n in names.splitlines() if n.strip()]})
    return rows, merges


def _messages(repo: str, *revs: str) -> list[tuple[str, str]]:
    """`(sha, message)` of `revs`, a child before its parent."""
    out = _read(repo, "log", "--topo-order", "--format=%x1e%H%x1f%B", *revs, "--")
    return [(sha, body) for sha, _, body in (r.partition("\x1f") for r in out.split("\x1e")[1:])]


def copied_from(repo: str, body: str) -> set[str]:
    """The shas the message `body` says its commit copies, by trailer. A trailer already in the
    message of another of those sources says where *that* one came from; under a source this clone
    lacks nobody can tell, so the trailers above it are not counted either."""
    found = TRAILER_RE.findall(body)
    own = set(found)
    for at, source in enumerate(found if len(found) > 1 else []):
        code, text, _ = _git_run(repo, "log", "-1", "--format=%B", source, "--")
        own -= set(TRAILER_RE.findall(text) if code == 0 else found[:at])
    return own


def _patches(repo: str, *revs: str) -> list[list[str]]:
    """`[patch id, sha]` of each commit of `revs`."""
    diffs = _read(repo, "log", "-p", "--no-merges", "--no-ext-diff", *revs, "--")
    return [line.split() for line in _read(repo, "patch-id", "--stable", stdin=diffs).splitlines()]


def _reverts(repo: str, release: str, integration: str) -> tuple[set[str], list[dict]]:
    """`(standing, reverts)`: the shas whose copy, by trailer, the primary still has, and every
    revert on either branch, each with the shas and the specs it `hits`.

    What a revert undoes is the commit it names, or all that a merge brought, plus the sources of
    the copies among them; a copy made without the trailer is known by its patch or its subject. A
    revert that is itself a copy follows the integration branch: it takes out only what it names."""
    standing, copies, sources, reverts = set(), set(), set(), []
    span = f"{release}..{integration}"
    ahead: list[list[str]] | None = None
    for on, revs in ((release, release), (integration, span)):
        for sha, body in _messages(repo, "--grep=cherry picked from commit",
                                   "--grep=This reverts commit", revs):
            names, mine = _REVERTS_RE.findall(body), TRAILER_RE.findall(body)
            here = [name for name in names if _in_clone(repo, name)]
            undone = [m for name in here for m in _messages(repo, name, f"^{name}^1")]
            hits = {s for s, _ in undone}
            if on == release and sha not in copies and not sources.intersection(mine):
                standing |= copied_from(repo, body)
                copies |= hits
                sources |= set() if mine else hits
            if not names:
                continue
            hits = hits.union(*(copied_from(repo, text) for _, text in undone))
            if on == release and not all(TRAILER_RE.search(text) for _, text in undone):
                ahead = _patches(repo, span) if ahead is None else ahead
                same = {patch for name in here for patch, _ in _patches(repo, name, f"^{name}^1")}
                hits |= {commit for patch, commit in ahead if patch in same}
            reverts.append({"sha": sha, "subject": body.partition("\n")[0], "on": on,
                            "undoes": names, "hits": hits,
                            "specs": {_spec_of_subjects([{"subject": text.partition("\n")[0]}])
                                      for _, text in undone}})
    return standing, reverts


def _bringers(repo: str, tips: tuple[str, str], shas: set[str]) -> dict[str, set[str]]:
    """Of each of `shas`, the specs named by the merges that brought it to either tip: on each line of
    history the first one that names a spec, read as `identify` reads the integration's own merges; by
    its commits' subjects only when they agree."""
    bit = {sha: 1 << at for at, sha in enumerate(sorted(shas))}
    holds: dict[str, tuple[int, int]] = {}   # which of `shas` a commit reaches, and which no merge named yet
    found: dict[str, set[str]] = {sha: set() for sha in shas}
    for line in _read(repo, "rev-list", "--topo-order", "--reverse", "--parents", *tips, "--").splitlines():
        sha, *parents = line.split()
        reached = unnamed = bit.get(sha, 0)
        for parent in parents:
            reached |= holds[parent][0]
            unnamed |= holds[parent][1]
        brought = unnamed & ~holds[parents[0]][0] if len(parents) > 1 else 0
        if brought:
            subject, _, body = _read(repo, "log", "-1", "--format=%s%x1f%b", sha, "--").partition("\x1f")
            commits, _ = _commits(repo, sha, f"^{parents[0]}")
            agree = len({_spec_of_subjects([c]) for c in commits} - {None}) == 1
            spec, _ = identify(subject, body, commits if agree else [])
            if spec:
                unnamed &= ~brought
                for hit in shas:
                    if bit[hit] & brought:
                        found[hit].add(spec)
        holds[sha] = reached, unnamed
    return found


def _age_days(iso: str, now: datetime) -> int | None:
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return max(0, (now - when).days)


def build_inventory(repo: str, cfg: dict, flow: dict, remote: str = "origin",
                    now: datetime | None = None) -> dict:
    """The payload of `cq git inventory`; raises `GitFlowRefusal` or `InventoryRefusal`."""
    promotion = resolve_promotion(cfg, flow)
    payload = {"promotion": promotion, "flow": flow["flow"], "remote": remote,
               "integrationBranch": flow["base"] if flow["flow"] == "integration" else None,
               "releaseBranch": flow["releaseBranch"], "range": None,
               "specs": [], "unowned": [], "reverted": []}
    if flow["flow"] != "integration":
        return payload
    release, integration = f"{remote}/{flow['releaseBranch']}", f"{remote}/{flow['base']}"
    for ref in (release, integration):
        if not _git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{ref}").strip():
            raise _refusal("git-inventory-ref-missing", f"`{ref}` is not a fetched ref",
                           ref=ref, remedy=f"git fetch {remote}")
    now = now or datetime.now(timezone.utc)
    payload["range"] = f"{release}..{integration}"
    standing, reverts = _reverts(repo, release, integration)
    promoted = standing | {line[2:].strip() for line in _read(repo, "cherry", release, integration)
                           .splitlines() if line.startswith("- ")}
    out = _read(repo, "log", "--first-parent", "--reverse", "--format=%x1e%H%x1f%P%x1f%cI%x1f%s%x1f%b",
               f"{release}..{integration}")
    entries: list[dict] = []
    for record in out.split("\x1e"):
        fields = record.strip("\n").split("\x1f")
        if len(fields) < 5 or not fields[0]:
            continue
        sha, parents, date, subject, body = fields[0], fields[1].split(), fields[2], fields[3], fields[4]
        merge = sha if len(parents) > 1 else None
        commits, inner = _commits(repo, *((parents[1], f"^{parents[0]}", f"^{release}") if merge
                                          else ("--no-walk", sha)))
        spec, how = identify(subject, body, commits) if merge else (None, None)
        entries.append({"merge": merge, "date": date, "subject": subject, "commits": commits,
                        "inner": inner, "spec": spec, "how": how})
    owner = {sha: e["spec"] for e in entries
             for sha in (*(c["sha"] for c in e["commits"]), *e["inner"], e["merge"])}
    in_range = set(owner.values()) - {None}
    why: dict[str, list[dict]] = {}   # the reverts of each spec's history
    hit = {sha for revert in reverts for sha in revert["hits"]}
    named = _bringers(repo, (release, integration), hit) if hit else {}
    for revert in reverts:
        revert["undone"] = in_range & revert["specs"].union(
            (owner.get(sha) for sha in revert["hits"]), *(named[sha] for sha in revert["hits"]))
        revert["specs"] = revert["undone"] | in_range & {owner.get(revert["sha"])}
        for spec in revert["specs"]:
            why.setdefault(spec, []).append(revert)
    reached = {revert["sha"]: revert["specs"] for revert in reverts}
    specs: dict[str, dict] = {}
    carries: dict[str, list[dict]] = {}
    at = 0
    for entry in entries:
        spec = entry["spec"]
        if spec and spec not in specs:
            specs[spec] = {"spec": spec, "identifiedBy": entry["how"], "merge": entry["merge"],
                           "merges": [], "entered": entry["date"],
                           "ageDays": _age_days(entry["date"], now), "commits": [],
                           "promotedCommits": [], "paths": [], "probableDependencies": []}
        if spec:
            specs[spec]["merge"] = entry["merge"]
            specs[spec]["merges"].append({"sha": entry["merge"], "pr": _pr_number(entry["subject"]),
                                          "subject": entry["subject"], "date": entry["date"]})
        unknown = entry["merge"] and not spec
        for c in entry["commits"]:
            c["at"] = at = at + 1
            bearers = reached.get(c["sha"], set()) | ({spec} if spec else set())
            for bearer in bearers:
                carries.setdefault(bearer, []).append(c)
            if not bearers and c["sha"] not in promoted:
                payload["unowned"].append({
                    "sha": c["sha"], "subject": c["subject"], "merge": entry["merge"],
                    "reason": "unidentified" if unknown else "single-parent",
                    "remedy": _UNKNOWN_REMEDY if unknown else _SQUASH_REMEDY})
    listed, waiting = [], []
    for spec, row in specs.items():
        there = standing if spec in why else promoted
        mine = carries.get(spec, [])
        pending = [c for c in mine if c["sha"] not in there]
        if not pending:
            continue
        row["promotedCommits"] = [c["sha"] for c in mine
                                  if c["sha"] in there and owner[c["sha"]] == spec]
        row["commits"] = [{k: c[k] for k in ("sha", "at", "subject")} for c in pending]
        row["paths"] = sorted({p for c in pending for p in c["paths"]})
        waiting.append((row, pending))
        if spec in why:
            row["reverts"] = [{**{k: r[k] for k in ("sha", "subject", "on", "undoes")},
                               "undoesSpec": spec in r["undone"]} for r in why[spec]]
            row["remedy"] = _REVERTED_REMEDY
            payload["reverted"].append(row)
        else:
            listed.append(row)
    for row, mine in waiting:
        last = {p: c["at"] for c in mine for p in c["paths"]}
        for other, theirs in waiting:
            shared = {p for c in theirs for p in c["paths"] if c["at"] < last.get(p, 0)}
            if shared and other is not row:
                row["probableDependencies"].append({"spec": other["spec"], "paths": sorted(shared)})
    payload["specs"] = listed
    return payload


def reverted_text(row: dict) -> str:
    """Why a row of `reverted` is refused and how to promote it, with the shas its copy must name."""
    said = [f"{verb} " + ", ".join(f"{r['sha'][:9]} on {r['on']}" for r in row["reverts"]
                                   if r["undoesSpec"] is undone)
            for undone, verb in ((True, "was reverted by"), (False, "brought the revert"))
            if any(r["undoesSpec"] is undone for r in row["reverts"])]
    return (f"spec {row['spec']} {' and '.join(said)}: {row['remedy']}; `commits` of spec {row['spec']}: "
            + " ".join(c["sha"] for c in row["commits"]))


def _human(payload: dict) -> str:
    lines = [f"promotion: {payload['promotion']}", f"range: {payload['range'] or '-'}"]
    for row in payload["specs"]:
        deps = ", ".join(d["spec"] for d in row["probableDependencies"]) or "-"
        lines.append(f"spec {row['spec']}  entered {row['entered'][:10]}  age {row['ageDays']}d  "
                     f"commits {len(row['commits'])}  depends-on? {deps}")
    for row in payload["reverted"]:
        lines.append(f"reverted: {reverted_text(row)}")
    for row in payload["unowned"]:
        lines.append(f"unowned: {row['sha'][:7]} {row['subject']} ({row['reason']})")
    if not payload["specs"] and not payload["unowned"] and not payload["reverted"]:
        lines.append("nothing on the integration branch is missing from the primary")
    return "\n".join(lines)


def cmd_inventory(args) -> int:
    from quenching.git.base import branch_flow
    cwd = os.getcwd()
    code, top, _err = _git_run(cwd, "rev-parse", "--show-toplevel")
    if code != 0 or not top.strip():
        return emit_err(args.json, {"code": "git-inventory-no-repo", "exit": REFUSAL,
                                    "message": "not inside a git repository"})
    repo = top.strip()
    cfg = load_config(repo, detect_provider_info=False)
    remote = getattr(args, "remote", None) or "origin"
    try:
        flow = branch_flow(repo, cfg, remote=remote)
        payload = build_inventory(repo, cfg, flow, remote)
    except (GitFlowRefusal, InventoryRefusal) as exc:
        return emit_err(args.json, exc.err)
    emit(args.json, {"ok": True, **payload}, _human(payload))
    return OK
