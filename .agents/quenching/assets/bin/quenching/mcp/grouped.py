"""The published shape of the `quenching` server: one MCP tool per pillar and class.

The verb tables stay what they are — `catalog.CATALOG` and the specs adapter's `TOOLS`/`WRITES`,
keyed by the logical name `<pillar>_<verb>` (`git_state`, `specs_section_write`). This surface wraps
them and publishes only `<pillar>_<class>` (`git_read`, `specs_write`, `git_external`), each taking
`verb` — the logical name without its pillar — and that verb's own arguments beside it:

    git_state(root=X)            ->  git_read(verb="state", root=X)
    specs_section_write(...)     ->  specs_write(verb="section_write", ...)

* List: the tool's schema names `verb` (the enum of its class, described by each verb's compact
  signature) and `root`; each verb's own schema is validated by the wrapped table on every call, and
  returned with a refused argument or on `verb="help"`, so the list stays small while every call is
  still checked.
* Types: the list names no argument's type, so a client may hand any of them over as a string.
  `decode` reads it back off the verb's schema, only where the value leaves one reading.
* Annotations hold for the whole tool: read-only and idempotent only when every verb is, destructive
  and open-world when any verb is.
* Dispatch: the call goes to the wrapped surface under the logical name, so validation, the
  elicitation gate and the in-process run are the tables' own.
"""
from __future__ import annotations

import json
import re

from quenching.mcp import catalog, server

CLASSES = catalog.CLASSES
HELP = "help"
# The one line a description carries for a verb whose name and signature do not say when to pick it:
# a sibling answers to a near name, the name points elsewhere, or the effect is not in it. Every
# other verb is left to the signature and to `verb="help"`.
WHEN = {
    "components_read": "a markdown file by section; without `sections`, its heading index",
    "components_lint": "checks the command sources in the repo, not the install",
    "components_doctor": "checks the installed command surface, not the sources",
    "components_session_list": "the commands one session ran, not a list of sessions",
    "components_session_digest": "one command's evidence: counts, redundant reads, corrections",
    "components_session_cost": "what a session's subagents spent",
    "components_session_memory": "where the project memory folder is, not its contents",
    "components_status": "a summary of the command surface",
    "components_bridge": "copies .agents/skills into .claude/skills",
    "components_migrate": "moves a target onto the generic .agents/ layer",
    "git_audit": "the verifier's facts inside one registered worktree",
    "git_stale": "branches merged or gone and orphan worktrees, report only",
    "git_pr_probe": "is there an authenticated PR route at all",
    "git_builds": "local build folders and their sizes, not CI builds",
    "git_preflight": "store, push reach, gh auth and base CI availability",
    "git_hotfix_checks": "lists the hotfix checks matching the diff, never runs them",
    "git_inventory": "specs on the integration branch the primary does not have yet",
    "git_window_show": "the open release window and its declared commands",
    "git_window_check": "would the open release window hold this PR",
    "git_worktree_link": "links the declared shared paths",
    "git_worktree_add": "a one-off worktree; `worktree_acquire` takes a reusable slot",
    "git_worktree_release": "frees a slot, keeping it for reuse",
    "git_worktree_retire": "removes a merged spec's worktree and its branch",
    "git_specs": "the spec ids marked on a branch",
    "git_workarea": "creates and returns the folder for temporary files",
    "git_release_draft": "drafts the CHANGELOG entry, not a GitHub draft release",
    "git_refresh": "fast-forwards the local base branch",
    "git_pr_record": "records on a spec a PR opened elsewhere",
    "git_prune": "removes one item `stale` reported",
    "git_release_publish": "the GitHub Release, after `release_push`",
    "git_back_merge": "brings the primary back into the integration branch by PR",
    "specs_parallel": "proves a `[P]` task group's files are disjoint",
    "specs_estimate": "how much reading a build takes, per task section",
    "specs_roles": "which write verbs the current actor may run",
    "specs_steps": "human steps outside the build, not spec tasks",
    "specs_rank": "priority order of the open front; `next` says what to run",
    "specs_waiting": "what waits for each person",
    "specs_flow": "throughput and cycle time, with the specs aged against them",
    "specs_context": "one bounded read to open a chat about the backlog",
    "specs_doctor": "the workspace's shape",
    "specs_schedule": "derives dates and the critical path, runs nothing",
    "specs_status": "one spec's stage, sections, task progress, records and ready gate",
    "specs_show": "one spec's map, named tasks or whole document",
    "specs_next": "the next action of a spec, epic, milestone or the ranked front",
    "specs_milestone_set": "the milestone itself; `milestone` places one spec in it",
    "specs_okr_link": "what one spec gave one key result",
    "specs_place": "puts several specs into milestones and projects at once",
    "specs_note_read": "marks notes read; `notes` reads them",
    "specs_service": "class of service and due date",
    "specs_reconcile": "archives merged specs",
    "specs_agent_time": "measures build time from the sessions; `effort` sets it by hand",
    "specs_record": "merges fields into one frontmatter record",
    "specs_task": "check, uncheck, block, descope or `add-files`",
    "specs_epic_add": "old name of `link_add`",
    "specs_link_add": "lists a spec as a member of an epic",
    "specs_discover": "appends a finding to ## Discoveries, searches nothing",
    "specs_promote": "moves a spec between plans/ and archive/, no git promotion",
    "specs_claim_acquire": "takes the lease that reserves a spec",
    "specs_test_cost": "the test-cost gate before a release",
    "specs_push": "publishes pending spec-store writes, not a git branch",
    "knowledge_project": "writes the bundle's deterministic projection",
    "knowledge_listing": "the generated listing rows of standards/index.md",
    "config_check": "the seeded keys the file lacks, not a validation",
    "config_host": "the work host and its dispatch plan",
    "proof_doctor": "static checks, without running the suite",
    "proof_ratchet": "coverage floors, from an existing artifact",
    "design_build": "emits every deterministic projection",
    "design_import": "folds DESIGN.md into tokens.json",
    "security_leak": "scans for secrets and private data: staged files or the whole tree",
    "opensource_readiness": "tree and history, before going public",
}
# Arguments a signature leaves to `verb="help"`, unless the verb requires one.
PLUMBING = frozenset({"root", "contract", "as_role", "reason", "opencode_db", "copilot_home",
                      "usd", "remote", "allow_no_checks", "gate_exit"})


_CONTAINERS = {"array": list, "object": dict}
# What a text sent where a list is asked may mean. It is never the words of a command (it would name
# a program after the whole line); with whitespace it is one item only in a list of free text, since
# a list of paths, ids or revisions would take `a b` as one name. `decode` wraps the rest.
COMMAND_WORDS = frozenset({("config_host", "command")})
TEXT_LISTS = frozenset({("components_read", "sections"), ("design_genre_new", "field"),
                        ("opensource_apply", "var"), ("specs_milestone_set", "done_when")})
# A word a shell reads as written: only a line of these is offered back split.
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_./:=@%+,-]+")

def _unique(pairs: list) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a repeated key has two readings")
    return out


def _not_json(constant: str):
    raise ValueError(f"{constant} is not JSON")


def _parse(text: str, kind: str):
    """`text` read as the schema type `kind`, or `text` itself when it is not exactly one."""
    if kind == "boolean":
        return {"true": True, "false": False}.get(text, text)
    if kind == "integer":
        return int(text) if catalog._INTEGER_TEXT.fullmatch(text) else text
    if kind == "number":
        found = catalog._NUMBER_TEXT.fullmatch(text)
        return (float(text) if found.group(1) else int(text)) if found else text
    if kind in _CONTAINERS:
        try:
            value = json.loads(text, object_pairs_hook=_unique, parse_constant=_not_json)
        except (ValueError, RecursionError):
            return text
        return value if isinstance(value, _CONTAINERS[kind]) else text
    return text


def _one_item(text: str, items: dict) -> bool:
    """Whether `text`, sent where a list of texts is asked, can only mean a list of it alone: a
    comma may separate two, and a `[`, `{` or quote opens JSON that did not convert."""
    kind = items.get("type")
    texts = kind == "string" or (isinstance(kind, list) and "string" in kind)
    return texts and bool(text.strip()) and "," not in text \
        and not text.lstrip().startswith(("[", "{", '"'))


def decode(value, schema: dict):
    """`value` with every string the schema types as something else converted, `items` and
    `properties` included. A string field, a union (`["string", "integer"]`) and an untyped one
    are never touched; what does not convert stays for the verb's own validation to refuse."""
    kind = schema.get("type")
    if not isinstance(kind, str) or kind == "string":
        return value
    if isinstance(value, str):
        value = _parse(value, kind)
    if kind == "array" and isinstance(value, str) and _one_item(value, schema.get("items", {})):
        value = [value]
    if isinstance(value, list):
        return [decode(item, schema.get("items", {})) for item in value]
    if isinstance(value, dict):
        props = schema.get("properties", {})
        return {key: decode(item, props.get(key, {})) for key, item in value.items()}
    return value


def _accepts(name: str) -> dict:
    """The `inputSchema` that validates one logical name, without describing the others."""
    from quenching.specs import mcp as specs_mcp
    if name in specs_mcp.READ_VERBS:
        name = "specs_show"   # the types a read alias may carry as strings are `show`'s
    if name in catalog.CATALOG:
        described = catalog.described({name: catalog.CATALOG[name]})
        return described[0]["inputSchema"] if described else {}
    spec = specs_mcp.TOOLS.get(name) or specs_mcp.WRITES.get(name)
    return spec[1] if spec else {}


def _typed(name: str, args: dict) -> dict:
    """The call's arguments, each decoded by the schema of the name it is read as."""
    props = _accepts(name).get("properties", {})
    synonyms = catalog.SYNONYMS.get(name, {})

    def read(key, value):
        own = synonyms.get(key, key)
        schema = props.get(own, {})
        if (name, own) in COMMAND_WORDS or _spaced(name, own, value, schema):
            return _parse(value, "array") if isinstance(value, str) else value   # JSON only
        return decode(value, schema)

    return {key: read(key, value) for key, value in args.items()}


def _spaced(name: str, key: str, value, schema: dict) -> bool:
    """Whether `value` is a text with whitespace where a list of paths, ids or revisions is asked."""
    return (isinstance(value, str) and any(c.isspace() for c in value)
            and schema.get("type") == "array" and "string" in schema.get("items", {}).get("type", "")
            and (name, key) not in TEXT_LISTS)


def _ready_call(name: str, args: dict, key: str) -> str:
    """The call with a command's text split into words, or "" unless the line is plain words."""
    words = re.split(r"[ \t]+", args[key].strip(" \t"))
    if not all(_PLAIN_WORD.fullmatch(w) and not w.startswith("-") for w in words) or "=" in words[0]:
        return ""
    pillar, verb = split(name)
    given = "".join(f", {k}={json.dumps(v, ensure_ascii=False)}"
                    for k, v in {**args, key: words}.items())
    return f'; call {pillar}_{logical_class(name)}(verb="{verb}"{given})'


def _list_refusal(name: str, args: dict) -> dict | None:
    """The refusal of a text left where a list is asked and only a list says what was meant."""
    props = _accepts(name).get("properties", {})
    synonyms = catalog.SYNONYMS.get(name, {})
    for key, value in args.items():
        if not isinstance(value, str):
            continue
        own = synonyms.get(key, key)
        if (name, own) in COMMAND_WORDS:
            message = (f"`{key}` is a list of the words of one command, one item per word"
                       + _ready_call(name, args, key))
        elif (_spaced(name, own, value, props.get(own, {}))
              and not ((name, own) == ("specs_status", "fields") and "," in value)):   # split there
            message = (f"`{key}` is a list, one item per entry: send a JSON list; a name with a "
                       "space is one item of it")
        else:
            continue
        return {"ok": False, "code": "mcp-bad-arguments", "message": message}
    return None

def logical_class(name: str) -> str | None:
    """The class of one logical tool: its catalog row's, or the specs adapter's table's."""
    row = catalog.CATALOG.get(name)
    if row is not None:
        return row.cls
    from quenching.specs import mcp as specs_mcp
    if name in specs_mcp.TOOLS:
        return "read"
    if name in specs_mcp.WRITES:
        return "external" if name in specs_mcp.EXTERNAL else "write"
    return None


def split(name: str) -> tuple[str, str] | None:
    """`(pillar, verb)` of one logical name, or None when it is no tool of the catalog."""
    pillar = catalog.pillar_of(name)
    if pillar is None or not name.startswith(pillar + "_"):
        return None
    return pillar, name[len(pillar) + 1:]


def group_of(name: str) -> str | None:
    """The published tool that serves one logical name: `<pillar>_<class>`."""
    parts, cls = split(name), logical_class(name)
    return f"{parts[0]}_{cls}" if parts and cls else None


def logical(group: str, verb: str) -> str | None:
    """The logical name `verb` names inside `group`, or None when the group does not serve it."""
    pillar = group.rsplit("_", 1)[0]
    name = f"{pillar}_{verb}"
    return name if group_of(name) == group else None


def signature(verb: str, schema: dict) -> str:
    """`verb(required, optional?)`, read off the schema that validates the call."""
    required = set(schema.get("required", ()))
    args = [name if name in required else f"{name}?" for name in schema.get("properties", {})
            if name in required or name not in PLUMBING]
    return f"{verb}({', '.join(args)})"


def _annotations(tools: list[dict]) -> dict:
    hints = [tool.get("annotations") or {} for tool in tools]
    return {"readOnlyHint": all(h.get("readOnlyHint", False) for h in hints),
            "destructiveHint": any(h.get("destructiveHint", False) for h in hints),
            "idempotentHint": all(h.get("idempotentHint", False) for h in hints),
            "openWorldHint": any(h.get("openWorldHint", False) for h in hints)}


def describe(group: str, verbs: list[tuple[str, dict]]) -> dict:
    pillar, cls = group.rsplit("_", 1)
    lines = "; ".join(f"`{verb}` — {WHEN[name]}" for verb, _ in verbs
                      if (name := f"{pillar}_{verb}") in WHEN)
    return {
        "name": group,
        "description": (f"`cq {pillar}` {cls} verbs: pass `verb` and its own arguments beside it "
                        f"(`verb=\"help\"`, `of=<verb>`: its schema)." + (f" {lines}." if lines else "")),
        "inputSchema": {
            "type": "object",
            "properties": {
                "verb": {"type": "string", "enum": [verb for verb, _ in verbs] + [HELP],
                         "description": "; ".join(signature(verb, tool["inputSchema"])
                                                  for verb, tool in verbs)},
                "of": {"type": "string", "description": "help only: the one verb to describe"},
                "root": server.ROOT},
            "required": ["verb"],
            "additionalProperties": True},
        "annotations": _annotations([tool for _, tool in verbs])}


class GroupedSurface:
    """A surface (a `Composite` or one part) served as one tool per pillar and class."""

    def __init__(self, inner):
        self.inner = inner
        self.name = inner.name

    def _names(self) -> list[str]:
        """The logical names the wrapped surface serves, without describing a single one."""
        from quenching.specs import mcp as specs_mcp

        def walk(part) -> list[str]:
            if isinstance(part, server.Composite):
                return [name for child in part.parts for name in walk(child)]
            if isinstance(part, catalog.CatalogSurface):
                return list(part.tools())
            if part is specs_mcp.SURFACE:
                return [*specs_mcp.TOOLS, *specs_mcp.WRITES]
            return []
        return walk(self.inner)

    def groups(self) -> dict[str, list[str]]:
        """Each published tool and the logical names it serves, in the wrapped order."""
        out: dict[str, list[str]] = {}
        for name in self._names():
            group = group_of(name)
            if group is not None:
                out.setdefault(group, []).append(name)
        return out

    def has_tool(self, name: str) -> bool:
        return name in self.groups()

    def _described(self) -> dict[str, dict]:
        return {tool["name"]: tool for tool in self.inner.list_tools()}

    def list_tools(self) -> list[dict]:
        described = self._described()
        by_group: dict[str, list[tuple[str, dict]]] = {}
        for name, tool in described.items():
            group = group_of(name)
            if group is not None:
                by_group.setdefault(group, []).append((split(name)[1], tool))
        order = {pillar: i for i, pillar in enumerate(dict.fromkeys(
            group.rsplit("_", 1)[0] for group in by_group))}
        ranked = sorted(by_group, key=lambda g: (order[g.rsplit("_", 1)[0]],
                                                 CLASSES.index(g.rsplit("_", 1)[1])))
        return [describe(group, by_group[group]) for group in ranked]

    def _help(self, group: str, of) -> tuple[dict, bool]:
        names = self.groups()[group]
        if of is not None:
            name = logical(group, of) if isinstance(of, str) else None
            if name is None or name not in names:
                return self._unknown(group, of, {})
            names = [name]
        described = self._described()
        return {"ok": True, "tool": group,
                "verbs": [{"verb": split(name)[1],
                           "description": described[name].get("description", ""),
                           "inputSchema": described[name].get("inputSchema", {})}
                          for name in names if name in described]}, False

    def _unknown(self, group: str, verb, args: dict) -> tuple[dict, bool]:
        import difflib
        verbs = [split(name)[1] for name in self.groups()[group]]
        payload = {"ok": False, "code": "mcp-unknown-verb",
                   "message": f"`{group}` has no verb {verb!r}; pass one of `verbs`, or "
                              f"`verb=\"help\"` for their schemas",
                   "verbs": verbs}
        if not isinstance(verb, str):
            return payload, True
        given = {key: value for key, value in args.items() if key != "verb"}
        found = self._elsewhere(group, verb)
        # A near name is only ever a read's: a write is never a guess, with another verb's arguments.
        if not found and group.endswith("_read"):
            found = [(group, f"{group.rsplit('_', 1)[0]}_{close}")
                     for close in difflib.get_close_matches(verb, verbs, 1, 0.75)]
        if len(found) > 1:
            tools = ", ".join(f'{tool}(verb="{verb}")' for tool, _ in found)
            payload["message"] += f"; `{verb}` is a verb of {tools}"
        elif found:
            tool, name = found[0]
            pillar = tool.rsplit("_", 1)[0]
            named = f'{tool}(verb="{name.removeprefix(pillar + "_")}"'
            call, fill = self._ready(name, given)
            if call is None:
                payload["message"] += f"; did you mean {named})? `verb=\"help\"` has its arguments"
            else:
                payload["call"] = named + "".join(
                    f", {k}={json.dumps(v, ensure_ascii=False)}" for k, v in call.items()) + ")"
                payload["message"] += f"; did you mean {payload['call']}?"
                if fill:
                    payload["message"] += f"; fill in {', '.join(f'`{key}`' for key in fill)}"
        return payload, True

    def _elsewhere(self, group: str, verb: str) -> list[tuple[str, str]]:
        """`(tool, logical name)` of each other tool that answers to `verb`, its own pillar's
        alone when it has one."""
        from quenching.specs import mcp as specs_mcp
        found = [(other, name) for other, names in self.groups().items() if other != group
                 for name in names if split(name)[1] == verb]
        alias = f"specs_{verb}"
        if group != "specs_read" and alias in specs_mcp.READ_VERBS and self.inner.has_tool(alias):
            found.append(("specs_read", alias))
        pillar = group.rsplit("_", 1)[0]
        return [f for f in found if f[0].rsplit("_", 1)[0] == pillar] or found

    def _ready(self, name: str, args: dict) -> tuple[dict | None, list[str]]:
        """`(arguments, to fill in)` of a suggested call of `name` with the caller's own, or
        `(None, [])` when the verb would not take them."""
        from quenching.specs import mcp as specs_mcp
        target = name
        if name in specs_mcp.READ_VERBS:
            try:
                target = specs_mcp._reading(name, args)[0]
            except server.ToolArgs:
                return None, []
        schema = _accepts(target)
        synonyms = {**catalog.SYNONYMS.get(target, {}), **specs_mcp.SYNONYMS.get(target, {})}
        accepted = {"root", *schema.get("properties", {}), *synonyms}
        if name in specs_mcp.READ_VERBS:
            accepted |= {*specs_mcp.SECTION_NAMES, "moment"}
        if set(args) - accepted:
            return None, []
        # A long value is left out, never cut: a call carrying `…` would not run as it reads.
        # `root` stays whole, or the call copied as it reads would act on the default repository.
        kept = {k: v for k, v in args.items()
                if k == "root" or len(json.dumps(v, ensure_ascii=False)) <= 120}
        have = {synonyms.get(key, key) for key in kept}
        fill = [synonyms.get(key, key) for key in args if key not in kept]
        fill += [key for key in schema.get("required", ()) if key not in have and key not in fill]
        if target == "specs_section" and not have & {"headings", "heading", "moment"} \
                and not set(kept) & set(specs_mcp.SECTION_NAMES) and "headings" not in fill:
            fill.append("headings")
        return kept, fill

    def _alias(self, group: str, verb) -> str | None:
        """The logical name of a read verb the published list does not carry."""
        from quenching.specs import mcp as specs_mcp
        name = f"specs_{verb}"
        if group == "specs_read" and name in specs_mcp.READ_VERBS and self.inner.has_tool(name):
            return name
        return None

    def call_tool(self, name, args, root, session):
        if not isinstance(args, dict):
            return {"ok": False, "code": "mcp-bad-arguments",
                    "message": "`arguments` must be an object"}, True
        verb = args.get("verb")
        if verb == HELP:
            return self._help(name, args.get("of"))
        target = logical(name, verb) if isinstance(verb, str) else None
        if target is None or target not in self.groups()[name]:
            target = self._alias(name, verb)
            if target is None:
                return self._unknown(name, verb, args)
        rest = _typed(target, {key: value for key, value in args.items() if key != "verb"})
        refused = _list_refusal(target, rest)
        payload, failed = ((refused, True) if refused is not None
                           else self.inner.call_tool(target, rest, root, session))
        if failed and isinstance(payload, dict) and payload.get("code") == "mcp-bad-arguments":
            tool = self._described().get(target)
            if tool is not None:
                payload = {**payload, "verb": verb, "inputSchema": tool.get("inputSchema")}
        return payload, failed

    def list_resources(self, root):
        return self.inner.list_resources(root)

    def resource_templates(self):
        return self.inner.resource_templates()

    def read_resource(self, uri, root):
        return self.inner.read_resource(uri, root)

    def health(self) -> list[dict]:
        check = getattr(self.inner, "health", None)
        return check() if check is not None else []
