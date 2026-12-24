"""The one process the quenching hooks of a `.claude/settings.json` handler run in.

The deploy wires, per `(event, matcher)` pair, one handler for the bodies with no `if` and one per
distinct `if` rule, and passes the body names as arguments:
`<python> -I -c "<load this file>" --deadline=25 deny-claude-coauthor warn-git-add-all`.
This file reads stdin once, hands it to each body's `decide(raw) -> dict` in the order given, and
prints one combined answer, so a handler pays one interpreter start however many bodies it runs.

A body is a quenching name (`[A-Za-z0-9_-]+`, looked up beside this file) or a `.py` path relative
to the project root that the repository declared in `shared.dispatch.bodies`; a path that resolves
outside the root is skipped.

Combining: the first `permissionDecision: deny` wins and every deny reason is kept; without one, an
`ask` is forwarded with every ask reason; the
`systemMessage` of each body is joined with "; " and its `additionalContext` with " ". A body that
answers `{"decision": "block", "reason": ...}` (`Stop`, `SubagentStop`, `PostToolUse`) blocks the
event, and the reasons of every blocking body are joined with " ". A body that
is not installed, has no `decide`, raises or calls `sys.exit` is skipped. Fails open: any error of
its own prints `{}`, and it always exits 0 — exit 2 is what Claude Code reads as a block.

`--deadline=<seconds>` bounds the whole run, the stdin read included: past it the process prints
`{}` and ends itself with `os._exit(0)`, so it never outlives the harness timeout as an orphan.
"""
import importlib.util
import json
import os
import re
import sys
import threading

NAME = re.compile(r"[A-Za-z0-9_-]+")
PATH = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*\.py")
DEADLINE = re.compile(r"--deadline=(\d+(?:\.\d+)?)")
HOOKS_DIR = os.path.join(".agents", "quenching", "assets", "hooks")


def project_root(directory: str) -> str:
    """The repository this dispatcher is installed in: four levels above
    `.agents/quenching/assets/hooks/`, else the working directory."""
    if os.path.normcase(directory).endswith(os.path.normcase(HOOKS_DIR)):
        return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(directory))))
    return os.getcwd()


def _body_path(directory: str, name: str) -> str | None:
    """The file a body argument names, or None when it is unsafe."""
    if NAME.fullmatch(name):
        return None if name == "dispatch" else os.path.join(directory, name + ".py")
    if not PATH.fullmatch(name) or ".." in name.split("/"):
        return None
    root = os.path.realpath(project_root(directory))
    path = os.path.realpath(os.path.join(root, *name.split("/")))
    return path if os.path.commonpath([root, path]) == root else None


def _decide(directory: str, name: str):
    """The body's `decide`, or None when it is not installed or has none."""
    path = _body_path(directory, name)
    if path is None or not os.path.isfile(path):
        return None
    module_name = "quenching_hook_" + re.sub(r"[^A-Za-z0-9_]", "_", name)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, "decide", None)


def combine(outputs: list[dict]) -> dict:
    messages, contexts, denies, asks, blocks, specific = [], [], [], [], [], {}
    for out in outputs:
        if not isinstance(out, dict) or not out:
            continue
        if isinstance(out.get("systemMessage"), str):
            messages.append(out["systemMessage"])
        if out.get("decision") == "block":  # Stop, SubagentStop and PostToolUse
            blocks.append(out.get("reason") if isinstance(out.get("reason"), str) else "")
        inner = out.get("hookSpecificOutput")
        if not isinstance(inner, dict):
            continue
        specific.setdefault("hookEventName", inner.get("hookEventName"))
        if inner.get("permissionDecision") == "deny":
            denies.append(inner.get("permissionDecisionReason") or "")
        elif inner.get("permissionDecision") == "ask":
            asks.append(inner.get("permissionDecisionReason") or "")
        if isinstance(inner.get("additionalContext"), str):
            contexts.append(inner["additionalContext"])
    if not (messages or contexts or denies or asks or blocks):
        return {}
    result: dict = {}
    if messages:
        result["systemMessage"] = "; ".join(messages)
    if blocks:
        result["decision"] = "block"
        result["reason"] = " ".join(reason for reason in blocks if reason)
    if denies or asks:
        specific["permissionDecision"] = "deny" if denies else "ask"
        specific["permissionDecisionReason"] = " ".join(reason for reason in denies or asks if reason)
    if contexts:
        specific["additionalContext"] = " ".join(contexts)
    if denies or asks or contexts:
        result["hookSpecificOutput"] = {key: value for key, value in specific.items()
                                        if value is not None}
    return result


def run(raw: str, names: list[str], directory: str) -> dict:
    outputs = []
    for name in names:
        try:
            decide = _decide(directory, name)
            if decide is not None:
                outputs.append(decide(raw))
        except KeyboardInterrupt:
            raise
        except BaseException:  # a body's `sys.exit` skips that body, never the others
            continue
    return combine(outputs)


def _split(argv: list[str]) -> tuple[float | None, list[str]]:
    deadline, names = None, []
    for arg in argv:
        found = DEADLINE.fullmatch(arg)
        if found:
            deadline = float(found.group(1))
        else:
            names.append(arg)
    return deadline, names


def main() -> None:
    deadline, names = _split(sys.argv[1:])
    directory = os.path.dirname(os.path.abspath(__file__))
    answer: list[dict] = []

    def work() -> None:
        try:
            answer.append(run(sys.stdin.read(), names, directory))
        except BaseException:
            answer.append({})

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(deadline)
    out = answer[0] if answer else {}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    if worker.is_alive():
        os._exit(0)  # past the deadline: a body or the stdin read is stuck, and nothing waits on it
    sys.exit(0)


if __name__ == "__main__":
    main()
