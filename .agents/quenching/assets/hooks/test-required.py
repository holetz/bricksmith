"""The body that asks a spec task's commit to carry a test beside its code, where the repository
declares `shared.git.testRequired` (`code` and `tests` glob lists, `mode` `warn` | `block`). Absent,
nothing is judged.

Run by the shipped `commit-msg` githook after `commit-msg.py`, because only that hook has the subject
and the staged files together. A commit is a task's when the checked-out branch is a `plan/<id>-…`
or `<type>/<id>-…` branch and the subject is that branch, or on the latter `<type>(<scope>)`, a colon
and a task id (`1.2`): `record`, `conclude` and
`merge` subjects are not judged. A staged set touching a `code` glob and no `tests` glob is warned
about (`warn`, the default) or refused with exit 1 (`block`); a staged file matching `tests` is a
test even when it also matches `code`. A value that cannot judge is warned about and judges nothing;
any error of the hook itself lets the commit through.

Runs as `python3 -I test-required.py <message file>` from the worktree root, as git runs the hook,
and imports nothing of `cq`.
"""
import importlib.util
import os
import re
import subprocess
import sys

KEY = "shared.git.testRequired"
MODES = ("warn", "block")
TASK_ID = re.compile(r"\d+(?:\.\d+)*\s")
SEMANTIC = re.compile(r"[a-z]+(?:\([^)]*\))?!?")


def warn(text: str) -> None:
    sys.stderr.write(f"test-required: warning: {text}\n")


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


def glob_regex(glob: str) -> re.Pattern:
    """`*` and `?` stay inside a path segment, `**` crosses them, `**/` also matches no directory."""
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def declared(value) -> tuple[list, list, str] | None:
    """`(code, tests, mode)` compiled, or None (warned) when the declaration cannot judge."""
    if not isinstance(value, dict):
        warn(f"{KEY} is not an object; nothing was judged")
        return None
    lists = []
    for name in ("code", "tests"):
        item = value.get(name)
        if not (isinstance(item, list) and item and all(isinstance(g, str) and g for g in item)):
            warn(f"{KEY}.{name} is not a non-empty list of globs; nothing was judged")
            return None
        lists.append([glob_regex(g) for g in item])
    mode = value.get("mode", "warn")
    if mode not in MODES:
        warn(f"{KEY}.mode is not one of {', '.join(MODES)}; nothing was judged")
        return None
    return lists[0], lists[1], mode


def is_task_commit(root: str, subject: str) -> bool:
    branch = _load("commit-msg").current_branch(root)
    constants = _load("_rules").constants(root)
    # A `rules.json` of an older deploy carries no `workBranch`.
    pattern = constants.get("workBranch") or constants["planBranch"]
    if not branch or not re.fullmatch(pattern, branch):
        return False
    prefix, _, text = subject.partition(": ")
    named = prefix == branch or (not branch.startswith("plan/") and bool(SEMANTIC.fullmatch(prefix)))
    return named and bool(TASK_ID.match(text))


def staged(root: str) -> list[str]:
    # `-z`: a newline-separated list quotes a name with an accent, which then matches no glob
    done = subprocess.run(["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"],
                          cwd=root, capture_output=True, check=True)
    return [name for name in done.stdout.decode("utf-8", errors="replace").split("\0") if name]


def judge(root: str, message: str) -> tuple[str, str] | None:
    """`(mode, why)` when the commit breaks the rule, else None; warnings go to stderr."""
    rules = _load("_rules")
    value = rules.git(root).get(KEY.rpartition(".")[2])
    if rules.unreadable():
        warn("rules.json is unreadable; the commit was not judged")
    if value is None:
        return None
    parsed = declared(value)
    if parsed is None:
        return None
    code, tests, mode = parsed
    lines = _load("commit-msg").message_lines(message)
    subject = next((line.strip() for line in lines if line.strip()), "")
    if not is_task_commit(root, subject):
        return None
    files = staged(root)
    if any(r.match(f) for f in files for r in tests):
        return None
    touched = [f for f in files if any(r.match(f) for r in code)]
    if not touched:
        return None
    patterns = ", ".join(value["tests"])
    return mode, (f"a task commit changes code ({', '.join(touched[:3])}"
                  f"{', …' if len(touched) > 3 else ''}) with no test beside it: stage a file "
                  f"matching one of {KEY}.tests ({patterns})")


def main(argv: list[str]) -> int:
    try:
        with open(argv[0], encoding="utf-8", errors="replace") as handle:
            found = judge(os.getcwd(), handle.read())
    except Exception as exc:
        warn(f"the commit was not judged: {exc}")
        return 0
    if found is None:
        return 0
    mode, why = found
    if mode == "block":
        sys.stderr.write(f"test-required: refused: {why}\n")
        return 1
    warn(why)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
