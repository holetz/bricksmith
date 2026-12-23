"""The body of the shipped `pre-commit` and `pre-push` githooks that keeps the long-lived branches
moving only by pull request, where the repository declares `shared.git.protectBranches: true`.
Absent, nothing is judged.

`pre-commit` refuses (exit 1) a commit on the integration branch, the release branch and the spec
store branch `quenching`. `pre-push` refuses a ref line that updates (or deletes)
`refs/heads/<integration>`, `refs/heads/<release>` or `refs/heads/<store>`; tags pass. `QUENCHING_RELEASE=1`, which
`cq specs release` exports to its git commands, lets the release branch through, and no other.
`cq` writes the store with `commit-tree` and `push --no-verify`, so its own writes reach no hook.

The checked-out branch and the default release branch are read from the git directory's files,
without a process. A malformed value is warned and protects nothing; any error of the hook itself
lets the operation through.

Runs as `python3 -I protect-branches.py pre-commit|pre-push` from the worktree root, as git runs
the hook (`pre-push` reads git's ref lines on stdin), and imports nothing of `cq`.
"""
import importlib.util
import os
import sys

KEY = "shared.git.protectBranches"
HEADS = "refs/heads/"


def warn(text: str) -> None:
    sys.stderr.write(f"protect-branches: warning: {text}\n")


def _rules():
    """`_rules.py` beside this body, loaded once per process by path."""
    module = sys.modules.get("quenching_hook_rules")
    if module is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_rules.py")
        spec = importlib.util.spec_from_file_location("quenching_hook_rules", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules["quenching_hook_rules"] = module
    return module


def declared(root: str) -> dict | None:
    """The repository's `shared.git` block, as `rules.json` resolved it, where it turns protection
    on."""
    block = _rules().git(root)
    if _rules().unreadable():
        warn("rules.json is unreadable; the branches were not judged")
    value = block.get("protectBranches")
    if value is None or value is False:
        return None
    if value is not True:
        warn(f"{KEY} is not a boolean; no branch is protected")
        return None
    return block


def first_line(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.readline().strip()
    except OSError:
        return ""


def git_dir(root: str) -> str:
    """`.git`, or the directory a linked worktree's `.git` file names."""
    git = os.path.join(root, ".git")
    if os.path.isfile(git):
        git = os.path.join(root, first_line(git).partition("gitdir:")[2].strip())
    return git


def symref(path: str, prefix: str) -> str | None:
    head = first_line(path)
    wanted = f"ref: {prefix}"
    return head[len(wanted):] if head.startswith(wanted) else None


def branches(root: str, block: dict) -> tuple[str | None, str]:
    """`(integration, release)`; the release defaults to `origin/HEAD`, else `main`."""
    def pick(key: str) -> str | None:
        value = block.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    release = pick("releaseBranch")
    if release is None:
        common = git_dir(root)
        shared = first_line(os.path.join(common, "commondir"))
        if shared:
            common = os.path.join(common, shared)
        release = symref(os.path.join(common, "refs", "remotes", "origin", "HEAD"),
                         "refs/remotes/origin/") or "main"
    return pick("integrationBranch"), release


def refused(branch: str, integration: str | None, release: str, exempt: str) -> str | None:
    """Why `branch` takes no direct write, or None when it does."""
    if branch == integration:
        return f"{branch!r} is the integration branch: it moves only by pull request"
    if branch == release and os.environ.get(exempt) != "1":
        return (f"{branch!r} is the release branch: it moves only by pull request "
                f"(a release sets {exempt}=1)")
    return None


def judge(root: str, mode: str, lines: str) -> list[str]:
    block = declared(root)
    if block is None:
        return []
    integration, release = branches(root, block)
    constants = _rules().constants(root)
    store, exempt = constants["storeBranch"], constants["releaseExempt"]
    if mode == "pre-commit":
        branch = symref(os.path.join(git_dir(root), "HEAD"), HEADS)
        if branch is None:
            return []  # detached: a rebase or a bisect writes no branch
        if branch == store:
            return [f"{branch!r} is the spec store branch: only cq writes it"]
        found = refused(branch, integration, release, exempt)
        return [found] if found else []
    found = []
    for line in lines.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2].startswith(HEADS):
            branch = parts[2][len(HEADS):]
            if branch == store:
                found.append(f"{branch!r} is the spec store branch: only cq writes it "
                             "(an update or a delete from git is refused)")
                continue
            why = refused(branch, integration, release, exempt)
            if why:
                found.append(why)
    return found


def main(argv: list[str]) -> int:
    try:
        mode = argv[0]
        found = judge(os.getcwd(), mode, sys.stdin.read() if mode == "pre-push" else "")
    except Exception as exc:
        warn(f"the branches were not judged: {exc}")
        return 0
    for text in found:
        sys.stderr.write(f"protect-branches: refused: {text}\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
