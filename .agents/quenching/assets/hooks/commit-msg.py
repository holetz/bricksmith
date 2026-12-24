"""The body of the shipped `commit-msg` githook: judges a commit message against the patterns the
repository declares in `shared.git.subjectPatterns`, as the deploy resolved them into `rules.json`
(which also carries this body's constants). Absent, nothing is judged.

Refuses (exit 1) a subject matching none of the patterns, a `plan/` subject naming another branch
than the `plan/<id>-<handle>` one checked out, or, on any spec's branch, a subject prefixed with the
branch of another spec (unless the message carries the `cherry-pick -x`
trailer, `(cherry picked from commit <40 hex>)`: a selective promotion's copy), and a message carrying an AI coding agent's
co-authorship (the `attribution` of `deny-claude-coauthor.py`, with its opt-outs). A subject above
72 characters is only warned. A pattern that does not compile or a malformed value is warned and
skips the pattern check; any error of the hook itself lets the commit through.

Runs as `python3 -I commit-msg.py <message file>` from the worktree root, as git runs the hook, and
imports nothing of `cq`: it runs on every commit.
"""
import importlib.util
import os
import re
import sys

KEY = "shared.git.subjectPatterns"
# The `cherry-pick -x` trailer: a copy keeps its own spec's subject on a promotion branch.
CHERRY_PICKED = re.compile(r"^\(cherry picked from commit [0-9a-f]{40}\)$", re.MULTILINE)

SPEC_ID = re.compile(r"(?<=/)\d+")


def warn(text: str) -> None:
    sys.stderr.write(f"commit-msg: warning: {text}\n")


def _load(name: str):
    """A sibling body or `_rules.py`, loaded once per process by path."""
    key = "quenching_hook_" + name.strip("_").replace("-", "_")
    module = sys.modules.get(key)
    if module is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
        spec = importlib.util.spec_from_file_location(key, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[key] = module
    return module


def compiled(value) -> list | None:
    """The patterns, or None (warned) when the declaration cannot judge a subject."""
    if not (isinstance(value, list) and value and all(isinstance(item, str) for item in value)):
        warn(f"{KEY} is not a non-empty list of strings; the subject was not judged")
        return None
    patterns = []
    for item in value:
        try:
            patterns.append(re.compile(item))
        except re.error as exc:
            warn(f"{KEY} holds an invalid regex {item!r} ({exc}); the subject was not judged")
            return None
    return patterns


def message_lines(text: str) -> list[str]:
    """The message as the author wrote it: no comment line, nothing past the scissors line (the
    diff `git commit --verbose` appends)."""
    lines = []
    for line in text.splitlines():
        if line.startswith("#"):
            if ">8" in line:
                break
            continue
        lines.append(line)
    return lines


def current_branch(root: str) -> str | None:
    """The checked-out branch read from `HEAD`, following a linked worktree's `gitdir:` file."""
    git = os.path.join(root, ".git")
    if os.path.isfile(git):
        with open(git, encoding="utf-8") as handle:
            git = os.path.join(root, handle.read().partition("gitdir:")[2].strip())
    try:
        with open(os.path.join(git, "HEAD"), encoding="utf-8") as handle:
            head = handle.read().strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    return head[len(prefix):] if head.startswith(prefix) else None


def judge(root: str, message: str) -> list[str]:
    """The refusals of one message; warnings go to stderr."""
    rules = _load("_rules")
    value = rules.git(root).get("subjectPatterns")
    constants = rules.constants(root)
    if rules.unreadable():
        warn("rules.json is unreadable; the message was not judged")
    if value is None or not constants:
        return []
    lines = message_lines(message)
    subject = next((line.strip() for line in lines if line.strip()), "")
    if not subject:
        return []  # git itself refuses an empty message
    found = []
    patterns = compiled(value)
    if patterns is not None and not any(p.search(subject) for p in patterns):
        found.append(f"the subject matches none of {KEY}: {subject!r}")
    branch = current_branch(root)
    copied = CHERRY_PICKED.search("\n".join(lines)) is not None
    if branch and not copied:
        prefix = subject.partition(":")[0]
        # A `rules.json` of an older deploy carries no `workBranch`.
        work = constants.get("workBranch") or constants["planBranch"]
        # `-x` completes a prefix with no handle (`plan/99: …`), which names a spec all the same.
        foreign = bool(re.fullmatch(work, branch) and re.fullmatch(work, prefix + "-x")) \
            and SPEC_ID.search(prefix)[0] != SPEC_ID.search(branch)[0]
        if subject.startswith("plan/") and re.fullmatch(constants["planBranch"], branch):
            foreign = prefix != branch
        if foreign:
            found.append(f"the subject is prefixed {prefix!r} on branch {branch!r}")
    if not any(os.environ.get(name) == "1" for name in constants["optOuts"]):
        pattern = _load("deny-claude-coauthor").attribution(constants)
        if pattern.search("\n".join(lines)):
            found.append("the message carries an AI coding agent's co-authorship; remove the "
                         "`Co-Authored-By:` trailer and any `Generated with`/`Generated by` line")
    limit = constants["subjectLimit"]
    if len(subject) > limit:
        warn(f"the subject has {len(subject)} characters, above {limit}")
    return found


def main(argv: list[str]) -> int:
    try:
        with open(argv[0], encoding="utf-8", errors="replace") as handle:
            found = judge(os.getcwd(), handle.read())
    except Exception as exc:
        warn(f"the message was not judged: {exc}")
        return 0
    for text in found:
        sys.stderr.write(f"commit-msg: refused: {text}\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
