"""The citation form a body uses for a `cq` verb: the MCP tool, with named arguments.

`align/tool-resolution.md` §Citing a verb in a body owns the rule. Two findings hold it, inside the
bodies `ENFORCED` names:

* `sk-cq-cli-citation` — a `cq <pillar> <verb>` whose verb has a tool (a catalog row or a
  hand-written specs tool), on a line no `cli: <reason>` marker covers. A verb with no tool — an
  `EXCEPTIONS` entry of `mcp/coverage.py`, or one no row publishes — is the CLI's by right.
* `sk-mcp-hidden-citation` — with a named `shared.mcp.mount`, a `<pillar>_<class>(` citation of a
  pillar the mount leaves out that the deploy cannot render as its CLI line (`deploy/citations.py`):
  the installed text would still send the model to a tool the session lacks. Under that mount the
  CLI is the target's form, so `sk-cq-cli-citation` is not raised for the pillars it hides — in a
  deployed body only: quenching's source (`source=True`) stays written for the whole server.
* `sk-mcp-unknown-tool` — a `<pillar>_<…>(` citation that is no call of the published catalog: the
  tool is one `<pillar>_<class>` (`read`, `write`, `external`) and its first argument names the verb,
  `git_read(verb="state", …)`. A bare per-verb name (`git_state(`) is refused with the form to cite.

quenching's own source (`source=True`) is held to three more: a call that names one argument twice, a
false `cli: no MCP tool` marker, and a verb of another class in `CLI_HOMES`. A target is not: its
`agents/` and `references/` are the user's, and what the deploy installs was checked at the source.

`ENFORCED` is a ratchet: every quenching skill, every shared reference and every flow agent under
`agents/` is held to it, and the tuple stays as the one place a new body class would be added.
`skills/quenching-` keeps a target's own skills, which quenching does not author, out of it.
"""
from __future__ import annotations

import re

from quenching.common.output import finding
from quenching.mcp import catalog, coverage

# Path fragments, relative to the plugin root or to a target's `.agents/`, of the bodies held to
# the tool form. `agents/` is the flow agents' own folder; `references/` is the shared payload's: a skill's own `references/` is reached
# through its `skills/quenching-` folder, and a target's own skill never is.
ENFORCED = ("skills/quenching-", "references/", "agents/")

# The one body whose job is to spell the CLI: the fallback of the convention itself. In the source, a
# call there that names its `verb` is still checked; a bare name is its counter-example.
CLI_HOMES = ("references/align/tool-resolution.md",)

MARK = re.compile(r"(?:<!--\s*cli:\s*\S[^>]*-->|#\s*cli:\s*\S)")
MARK_LINE = re.compile(r"^\s*<!--\s*cli:\s*\S[^>]*-->\s*$")
# A marker claiming the verb has no tool at all ("no MCP tool", "no tool for the README") exempts
# nothing: the catalog answers that. A narrower reason ("no MCP tool publishes --table", "no tool in
# the default server") is not that claim, and stands.
_DENIES = (r"cli:\s*no (?:MCP )?tool"
           r"(?:\s+for\b(?:(?!--\w|\b(?:server|flag|option|argument)\b)[^>\n])*?)?\s*\.?\s*")
NO_TOOL = re.compile(rf"<!--\s*{_DENIES}-->|#\s*{_DENIES}$", re.IGNORECASE)
# How many lines one call may span before its argument list is left unread.
CALL_LINES = 40
FENCE = re.compile(r"^\s*(```|~~~)")


def mount_of(root: str) -> frozenset[str] | None:
    """The pillars the repository's `shared.mcp.mount` publishes, or None (`all`, absent, unreadable)."""
    from quenching.common.config import repository_document
    document, _info, _refusal = repository_document(root)
    shared = (document or {}).get("shared")
    raw = shared.get("mcp") if isinstance(shared, dict) else None
    value = raw.get("mount", "all") if isinstance(raw, dict) else "all"
    if not isinstance(value, str) or value == "all" or catalog.mount_refusal(value):
        return None
    return frozenset(catalog.mount_pillars(value))


def enforced(path: str) -> bool:
    path = path.replace("\\", "/")
    return any(path.startswith(frag) or f"/{frag}" in path if frag.startswith("skills/")
               else path.startswith(frag) or f"/quenching/{frag}" in path for frag in ENFORCED)


def cli_home(path: str) -> bool:
    return path.replace("\\", "/").endswith(CLI_HOMES)


def tool_paths() -> dict[tuple[str, ...], str]:
    """`(pillar, *verb) -> logical tool name` for every verb a tool covers."""
    from quenching.specs import mcp as specs_mcp
    out = {(row.pillar, *row.path): name for name, row in catalog.CATALOG.items()}
    for name, path in specs_mcp.COVERS.items():
        out.setdefault(("specs", *path), name)
    return out


def tool_names() -> set[str]:
    """The logical names `<pillar>_<verb>` the published tools serve."""
    from quenching.specs import mcp as specs_mcp
    return set(catalog.CATALOG) | set(specs_mcp.COVERS)


def cited_form(name: str) -> str:
    """How a body calls one logical tool: the published group with the verb named first."""
    from quenching.mcp import grouped
    pillar, verb = grouped.split(name)
    return f'{grouped.group_of(name)}(verb="{verb}", …)'


def _tool_call_re() -> re.Pattern:
    pillars = sorted({row.pillar for row in catalog.CATALOG.values()})
    return re.compile(r"(?<![\w.])((?:%s)_[a-z0-9_]+)\(" % "|".join(pillars))


# The verb a grouped call names, as its first argument.
VERB_ARG = re.compile(r'\s*verb\s*=\s*"([a-z0-9_]+)"')


def call_finding(name: str, rest: str) -> str | None:
    """Why one `<name>(<rest>` citation is not a call of the published catalog, or None when it is:
    a `<pillar>_<class>` tool whose first argument names a verb that tool serves."""
    from quenching.mcp import grouped
    groups = {grouped.group_of(logical) for logical in tool_names()}
    if name not in groups:
        if name in tool_names():
            return f"`{name}(` names a verb, not a published tool: cite `{cited_form(name)}`"
        return f"`{name}(` is no tool of the catalog"
    verb = VERB_ARG.match(rest)
    if verb is None:
        return f"`{name}(` names no `verb` as its first argument"
    if verb.group(1) != grouped.HELP and grouped.logical(name, verb.group(1)) not in tool_names():
        return f"`{name}(verb=\"{verb.group(1)}\"` is no verb of `{name}`"
    return None


def repeated_argument(rest: str) -> str | None:
    """The first argument named twice in the call whose text after `(` is `rest`, or None. Names
    nested in a list, an object or a string are values; a call that never closes is not read. A `'`
    opens a string only where a value starts, so the apostrophe of `<the task's id>` is text."""
    seen: set[str] = set()
    repeated, depth, quote, start, i = None, 0, "", 0, 0
    while i < len(rest):
        char = rest[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = ""
        elif char == '"' or char == "'" and rest[:i].rstrip()[-1:] in tuple("=,:([{"):
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return repeated
            depth -= 1
        elif depth == 0 and char == ",":
            start = i + 1
        elif depth == 0 and char == "=":
            name = rest[start:i].strip()
            if name in seen and repeated is None:
                repeated = name
            seen.add(name)
            start = i + 1
        i += 1
    return None


def exempt_lines(lines: list[str]) -> set[int]:
    """0-based indexes of the lines a `cli:` marker covers: its own line, or — a marker alone on
    its line — the paragraph or fenced block that follows it."""
    out: set[int] = set()
    i = 0
    while i < len(lines):
        line = lines[i]
        if MARK_LINE.match(line):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines) and FENCE.match(lines[j]):
                out.add(j)
                j += 1
                while j < len(lines) and not FENCE.match(lines[j]):
                    out.add(j)
                    j += 1
                out.add(j)
            else:
                while j < len(lines) and lines[j].strip():
                    out.add(j)
                    j += 1
            out.add(i)
            i = j
            continue
        if MARK.search(line):
            out.add(i)
        i += 1
    return out


def findings(body: str, where: dict, source: bool = False,
             mount: frozenset[str] | None = None, logical: str | None = None) -> list[dict]:
    """The citation-form findings of one body; `logical` — the body's place in the surface, where
    the reported `where["path"]` is not it — else `where["path"]` decides whether it is enforced, and
    `source` whether it is quenching's own source, held to the stricter checks. `mount` is the
    named mount of the repository being linted (None: the whole server)."""
    path = logical or str(where.get("path", ""))
    home = cli_home(path)
    if not enforced(path) or home and not source:
        return []
    tools, call_re = tool_paths(), _tool_call_re()
    lines = body.splitlines()
    if source:
        lines = [NO_TOOL.sub("", line) for line in lines]
    skip = exempt_lines(lines)
    # The source is written for the whole server: the checkout's mount exempts only a deployed body.
    hidden = None if source else mount
    out: list[dict] = []
    if mount is not None and not home:
        from quenching.deploy import citations
        for number, head, why in citations.unrewritable("\n".join(lines), mount):
            if number - 1 in skip:
                continue
            out.append(finding(
                "sk-mcp-hidden-citation", "error",
                f"`{head}(` cites a pillar the mount `{','.join(sorted(mount))}` does not publish "
                f"and the deploy cannot render it as a CLI line: {why} (body line {number})",
                remedy="write the call as `<pillar>_<class>(verb=\"<v>\", flag=value, …)` with arguments "
                       "the verb's parser has, or mark the line `cli: <reason>`",
                invocation=head, line=number, **where))
    for index, line in enumerate(lines):
        number = index + 1
        if index not in skip and not home:
            for match in coverage.CITE.finditer(line):
                try:
                    cli = coverage.verb_path(match.group(1).split())
                except ImportError:
                    # A pillar this install does not ship (a core-only target citing
                    # `cq security`) publishes no tool here, so the CLI form stands.
                    cli = None
                if cli is None or cli not in tools or hidden is not None and cli[0] not in hidden:
                    continue
                cited = "cq " + " ".join(cli)
                out.append(finding(
                    "sk-cq-cli-citation", "error",
                    f"`{cited}` at body line {number}: cite the tool, `{cited_form(tools[cli])}` "
                    "(align/tool-resolution.md §Citing a verb in a body), or mark the line "
                    "`cli: <flag|fallback>`",
                    invocation=cited, line=number, **where))
        for match in call_re.finditer(line):
            rest = line[match.end():]
            if home and VERB_ARG.match(rest) is None:
                continue
            why = call_finding(match.group(1), rest)
            if why is None and source:
                name = repeated_argument("\n".join([rest, *lines[index + 1:index + CALL_LINES]]))
                why = name and f"`{match.group(1)}(` names the argument `{name}` twice"
            if why:
                out.append(finding(
                    "sk-mcp-unknown-tool", "error", f"{why} (body line {number})",
                    invocation=match.group(1), line=number, **where))
    return out
