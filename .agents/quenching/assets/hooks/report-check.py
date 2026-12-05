"""SubagentStop hook: check the fixed report of the spec runner and the spec verifier.

The runner returns `SPEC`/`WORKTREE`/`STATE`/… lines and the verifier `SPEC`/`VERDICT`/`1 …`; both
formats are fixed, and the orchestrator only reads them. When the event carries the subagent's
last message (`last_assistant_message`), this body asks it, once, to redo a report that lacks
lines. `stop_hook_active` (the redo itself) answers `{}`, so the check never loops. An event
without the message, any other agent and any failure print `{}`: the part is not delivered, never
a block.
"""
import json
import re

RUNNER = ("SPEC", "WORKTREE", "STATE", "SHAS", "TASKS", "GATE", "GATE_EXIT", "PR", "DISCOVERIES",
          "HOOKS", "GIT AUDIT")
VERIFIER = ("SPEC", "VERDICT")
STATES = {"done", "continue", "blocked", "failed"}


def _missing(kind: str, text: str) -> list[str]:
    names = RUNNER if kind == "runner" else VERIFIER
    missing = [name for name in names if not re.search(rf"^{re.escape(name)}:", text, re.M)]
    if kind == "runner":
        state = re.search(r"^STATE:\s*(\S+)", text, re.M)
        if state and state.group(1) not in STATES:
            missing.append("STATE (done|continue|blocked|failed)")
        elif state and state.group(1) != "done" and not re.search(r"^NOTE:", text, re.M):
            missing.append("NOTE")
    else:
        verdict = re.search(r"^VERDICT:\s*(\S+)", text, re.M)
        if verdict and verdict.group(1) not in {"PASS", "FAIL"}:
            missing.append("VERDICT (PASS|FAIL)")
    return missing


def decide(raw: str) -> dict:
    try:
        event = json.loads(raw)
        text = event.get("last_assistant_message")
        agent = str(event.get("agent_type") or "")
        if event.get("stop_hook_active") or not isinstance(text, str):
            return {}
        kind = "runner" if "runner" in agent else "verifier" if "verifier" in agent else None
        if kind is None:
            return {}
        missing = _missing(kind, text)
        if not missing:
            return {}
        return {"decision": "block",
                "reason": f"The {kind} report is missing: {', '.join(missing)}. Return the whole "
                          "report in the fixed format of your agent, with no prose around it."}
    except Exception:
        return {}
