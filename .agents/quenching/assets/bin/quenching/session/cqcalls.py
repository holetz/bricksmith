"""Which `cq` calls of a session went through the shell and which through the MCP server.

Both are read off the transcript, never recalled: a `Bash` whose command runs `cq <verb>` is a shell
call, and a call to a `quenching` MCP tool — `mcp__quenching__<tool>` in Claude Code,
`quenching_<tool>` in OpenCode, `tools.quenching.<tool>(` inside a Code Mode `execute` — is an MCP
call. A shell call is reduced to the verb path the catalog coverage scan uses
(`quenching.mcp.coverage.verb_path`), so `cq git worktree acquire` is one verb and a bare `cq specs`
in prose is none. A heredoc body is data, not commands, unless a shell reads it
or, its delimiter unquoted, it holds a `$(...)` or backtick substitution. A published `<pillar>_<class>` tool is counted under the logical name its `verb`
argument names (`git_read` with `verb="state"` is `git_state`), so the tally keeps one entry per verb.

"Connected" is the one fact a transcript proves: the session made at least one MCP call to the
server. `connected: false` therefore means no MCP call was seen, not that the server was absent, and
only a connected session reports `fellToShell` — the verbs that have a tool and ran as `cq` anyway.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

# `cq` as a word, optionally behind a path (`.agents/quenching/bin/cq`) and the global `--root`,
# followed by the lowercase words a verb path is made of.
SHELL_CQ = re.compile(
    r"(?:^|[\s;&|(`'\"=/])cq(?:\.cmd)?(?:[ \t]+--root[ \t]+\S+)?((?:[ \t]+[a-z][a-z0-9-]*)+)")
MCP_NAME = re.compile(r"^(?:mcp__quenching__|quenching_)(?P<tool>[A-Za-z0-9_]+)$")
TOOL_ACCESS = r"(?:\.([A-Za-z_]\w*)|\[\s*[\"']([\w-]+)[\"']\s*\])"
CODE_MODE = re.compile(r"tools\.quenching" + TOOL_ACCESS)
# `const q = tools.quenching;` — the alias's own `q.<tool>(` calls count as Code Mode calls too.
CODE_MODE_ALIAS = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*tools\.quenching\b(?!\s*[.\[])")
# The `verb` of a Code Mode call, read from the object literal that opens its arguments.
CODE_MODE_VERB = re.compile(r"\s*\(\s*\{[^{}]*?\bverb[\"']?\s*:\s*[\"'](\w+)[\"']")
CLASSES = ("read", "write", "external")
# The `<<WORD` of a shell that reads its script from stdin: no `-c` and no script operand.
FED_SHELL = re.compile(
    r"((?:^|[;&|(\n])[ \t]*(?:(?:sudo|env|exec|time|nohup|then|do|else|\w+=[^\s;&|]*"
    r"|timeout(?:[ \t]+(?:-[ks][ \t]+\w+|-[^\s;&|<>]+))*[ \t]+\d+(?:\.\d+)?[smhd]?)[ \t]+)*"
    r"(?:[^\s;&|<>]*/)?(?:ba|z|da)?sh"
    r"(?:[ \t]+-[abd-np-zA-Z]*o[ \t]+\w+|[ \t]+-[abd-zA-Z]+|[ \t]+--[a-z][a-z-]*"
    r"|[ \t]+\d*(?:>&|&>>?|>>?)[ \t]*[^\s;&|<>()]+)*[ \t]*)"
    r"<<(?!<)-?[ \t]*\\?['\"]?[^\s;&|<>()'\"]+['\"]?")
# A heredoc opener; groups 1 and 2 hold what quotes the delimiter, which keeps the body unexpanded.
OPENER = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(\\?)(['\"]?)([A-Za-z_]\w*)\2")
SUBSTITUTION = re.compile(r"(?<!\\)(?:\$\((?!\()|`([^`]*)(?<!\\)`)")


def logical(tool: str, verb: object) -> str:
    """The logical name one call serves: `<pillar>_<verb>` for a published `<pillar>_<class>` tool
    called with a `verb`, else the tool name itself (a per-verb name, or `verb="help"`)."""
    pillar, _, cls = tool.rpartition("_")
    if pillar and cls in CLASSES and isinstance(verb, str) and verb and verb != "help":
        return f"{pillar}_{verb}"
    return tool


def shell_verbs(command: str | None) -> list[tuple[str, ...]]:
    """The `(pillar, *verb)` of every `cq` call in one shell command line."""
    if not isinstance(command, str):
        return []
    out = []
    for match in SHELL_CQ.finditer(_executed(command)):
        words = match.group(1).split()
        path = _verb_path(words)
        if path:
            out.append(path)
    return out


@lru_cache(maxsize=None)
def _heredoc_reader():
    """The `guard-shell` hook, whose `strip_noise` is the repository's one reader of shell text, loaded by
    path because the hook imports nothing of `cq`; None where the hook is not installed."""
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "hooks" / "guard-shell.py"  # `assets/`, deployed too
    try:
        spec = importlib.util.spec_from_file_location("quenching_guard_shell", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (Exception, SystemExit):
        return None


def _executed(command: str) -> str:
    """The command without the heredoc bodies no shell runs; as written when it cannot be read."""
    hook = _heredoc_reader() if "<<" in command else None
    if hook is None:
        return command
    try:
        # Without its operator, a shell's heredoc is not one to the reader and its lines stay.
        fed = FED_SHELL.sub(r"\1", command)
        read = hook.strip_noise(fed)
        return "\n".join((read, *_substitutions(fed, hook))) if isinstance(read, str) else command
    except (Exception, SystemExit):
        return command


def _substitutions(command: str, hook) -> list[str]:
    """What bash runs inside the heredoc bodies the reader drops: the substitutions of each body
    whose delimiter is unquoted."""
    found, position = [], 0
    while opener := OPENER.search(command, position):
        position = opener.end()
        start = command.find("\n", position) + 1
        closer = re.compile(rf"^[ \t]*{opener[3]}[ \t]*$", re.M).search(command, start) if start else None
        if closer is None:
            continue
        position = closer.end()
        if opener[1] or opener[2]:
            continue
        body = command[start:closer.start()]
        index = 0       # past the last one taken: a nested one is already inside its text
        while match := SUBSTITUTION.search(body, index):
            index = match.end() if match[1] is not None else hook.substitution_end(body, match.end())
            found.append(match[1] if match[1] is not None else body[match.end():index])
    return found


def _verb_path(words: list[str]) -> tuple[str, ...] | None:
    try:
        from quenching.mcp import coverage
        return coverage.verb_path(words)
    except Exception:       # the router cannot load here: the first two words still name the verb
        return tuple(words[:2]) if len(words) >= 2 else None


def code_mode_tools(code: str | None) -> list[str]:
    """The `quenching` tools a Code Mode script calls, in order."""
    if not isinstance(code, str):
        return []
    matches = list(CODE_MODE.finditer(code))
    for alias in {m.group(1) for m in CODE_MODE_ALIAS.finditer(code)}:
        matches += re.finditer(rf"(?<![\w$.]){re.escape(alias)}{TOOL_ACCESS}", code)
    out = []
    for match in sorted(matches, key=lambda m: m.start()):
        verb = CODE_MODE_VERB.match(code, match.end())
        out.append(logical((match.group(1) or match.group(2)).replace("-", "_"),
                           verb.group(1) if verb else None))
    return out


def mcp_tools(name: str | None, inp: dict | None) -> list[str]:
    """The `quenching` MCP tools one `tool_use` block calls."""
    found = MCP_NAME.match(name or "")
    if found:
        return [logical(found.group("tool"), (inp or {}).get("verb"))]
    return code_mode_tools((inp or {}).get("code"))


def tally(into: dict, key: str, count: int = 1) -> None:
    into[key] = into.get(key, 0) + count


FLOW_WORD = re.compile(r"^[a-z][a-z0-9-]*$")


def skill_route(name: str, args: str | None) -> tuple[str, str | None]:
    """`(skill, flow)` one invocation served: the skill's own name and, when its arguments open with
    a word a flow is written as, that word. A route a spec retired counts for the route that
    replaced it (`RETIRED_ROUTES`), so the usage history survives a rename."""
    skill = name.strip().lstrip("/").strip()
    if skill.count(":") == 1:                       # `plugin:skill`
        skill = skill.split(":", 1)[1]
    first = (args or "").split(None, 1)[0] if (args or "").strip() else ""
    flow = first if FLOW_WORD.match(first) else None
    try:
        from quenching.components.commands.lint import RETIRED_ROUTES
    except Exception:       # the lint module cannot load here: the names count as they were written
        return skill, flow
    for old in (f"/{skill} {flow}" if flow else None, f"/{skill}"):
        new = RETIRED_ROUTES.get(old) if old else None
        if new:
            head, _, tail = new.lstrip("/").partition(" ")
            return head, (tail.split()[0] if tail.split() else None)
    return skill, flow


def record_skill_use(into: dict, name: str, args: str | None, timestamp: str | None) -> None:
    """Count one invocation of a skill — and of its flow — with the last time it was seen.

    `into` is `{skill: {"count", "last", "flows": {flow: {"count", "last"}}}}`; a typed `/skill`
    and a `Skill` tool call are the same use, so both land here."""
    skill, flow = skill_route(name, args)
    if not skill:
        return
    entry = into.setdefault(skill, {"count": 0, "last": None, "flows": {}})
    scopes = [entry] + ([entry["flows"].setdefault(flow, {"count": 0, "last": None})] if flow else [])
    for scope in scopes:
        scope["count"] += 1
        if timestamp and (scope["last"] is None or timestamp > scope["last"]):
            scope["last"] = timestamp


def _served() -> set:
    """The verb paths an MCP tool serves, the by-decision exceptions left out."""
    try:
        from quenching.mcp import coverage
        return coverage.covered() - set(coverage.EXCEPTIONS)
    except Exception:
        return set()


def summarize(shell: dict, mcp: dict, connected: bool | None = None) -> dict:
    """One scope's report: counts, the connected reading and the verbs that fell to the shell.

    `connected` is the session's reading when the scope is one command of it; left out, the scope's
    own MCP calls decide."""
    served = _served()
    if connected is None:
        connected = sum(mcp.values()) > 0
    fell, kept = {}, {}
    for verb, count in shell.items():
        path = tuple(verb.split())
        if connected and path in served:
            fell[verb] = count
        elif path not in served:
            kept[verb] = count
    shell_calls, mcp_calls = sum(shell.values()), sum(mcp.values())
    total = shell_calls + mcp_calls
    order = lambda d: dict(sorted(d.items(), key=lambda kv: (-kv[1], kv[0])))  # noqa: E731
    return {
        "shellCalls": shell_calls, "mcpCalls": mcp_calls,
        "shellRatio": round(shell_calls / total, 3) if total else None,
        "connected": connected,
        "shell": order(shell), "mcp": order(mcp),
        "fellToShell": order(fell), "cliByDesign": order(kept),
        "connectedBy": "an MCP call to the quenching server was seen in this scope",
    }
