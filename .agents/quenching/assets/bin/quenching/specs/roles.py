"""The role policy over the store's write verbs — a guard against mistakes, not access control.

A guarded write is one of six **actions** (`ACTIONS`); `specs.rolePolicy` says which directory
roles (`directory.ROLES`) may take each. `guard` is the one check: `cq specs`'s `main` calls it
before dispatching a verb (the MCP runs that same `main`), and the portal calls `decide` for its
own routes. The actor is `resolve_actor`'s.

The policy degrades to allow: with no person in the directory nothing is checked and nothing is
added to a payload; an actor who is unknown, ambiguous or holds no role writes with a warning; an
agent run (`is_agent_run`) out of role writes with a warning unless `agents` is `enforce`. A run
only an MCP tool call marks as an agent's gets that warning where `agents: allow` is declared.
`--as-role <role> --reason <text>` overrides a refusal, and the feed keeps the role and the reason.

Stdlib only; the config and the actor are imported where a guarded write needs them."""
from __future__ import annotations

import os

from quenching.specs.directory import ROLES
from quenching.specs.parse.fields import has_email

ACTIONS = ("capture", "prioritize", "approve", "plan", "scope", "assign")
MODES = ("enforce", "warn", "off")
AGENT_MODES = ("allow", "enforce")
_PO = ["po", "agilist"]
DEFAULT_POLICY = {"mode": "enforce", "agents": "allow",
                  "actions": {"capture": list(ROLES), "prioritize": _PO, "approve": _PO,
                              "plan": _PO, "scope": _PO, "assign": [*_PO, "dev"]}}
# The env var that declares (`1`) or denies (`0`) an agent run, and the ones that imply it.
AGENT_ENV = "QUENCHING_AGENT"
AGENT_ENVS = ("CLAUDECODE", "AI_AGENT", "OPENCODE_SESSION_ID")
RECORD_ACTIONS = {"priority": "prioritize", "costOfDelay": "prioritize", "approved": "approve"}
SETTER_ACTIONS = {"service": "prioritize", "due": "prioritize",
                  "milestone": "plan", "milestone-set": "prioritize", "level": "plan",
                  "milestone-order": "prioritize",
                  "team": "scope", "area": "scope", "owner": "scope",
                  "assignees": "assign", "effort": "assign", "type": "capture",
                  "okr-set": "prioritize", "project-set": "plan", "place": "plan",
                  "okr-link": "assign", "step-set": "capture"}
PORTAL_ACTIONS = {"capture": "capture", "approve": "approve", "reorder": "prioritize",
                  "rank": "prioritize", "note": "capture",
                  "milestone-new": "prioritize", "milestone-date": "prioritize", "milestone-link": "plan",
                  "milestone-order": "prioritize",
                  "epic-link": "plan",
                  "child-new": "capture", "epic-new": "capture", "epic-team": "scope",
                  "objective": "prioritize", "result": "prioritize", "contribution": "assign",
                  "message": "capture", "place": "plan",
                  "effort": "assign"}
# The `cq specs` verbs that carry `--as-role`/`--reason`: every verb `action_of` can guard.
OVERRIDE_VERBS = ("new", "note", "record", *SETTER_ACTIONS)
# What each action covers, as `roles` shows it.
COVERS = {"capture": ["new", "note", "step-set", "type", "portal capture", "portal note", "portal child-new", "portal epic-new",
                      "portal message"],
          "prioritize": ["record priority", "record costOfDelay", "service", "due",
                         "milestone-set", "milestone-order", "okr-set",
                         "portal reorder", "portal rank", "portal milestone-new", "portal milestone-date",
                         "portal milestone-order", "portal objective", "portal result"],
          "approve": ["record approved", "portal approve"],
          "plan": ["milestone", "level", "project-set", "place", "portal milestone-link", "portal epic-link",
                   "portal place"],
          "scope": ["team", "area", "owner", "portal epic-team"],
          "assign": ["assignees", "effort", "okr-link", "portal contribution", "portal effort"]}
MAX_REASON = 200
OVERRIDE_HINT = "--as-role <role> --reason <text>"
_TRUE, _FALSE = ("1", "true", "yes"), ("0", "false", "no")


def _issue(message: str, **extra) -> dict:
    return {"code": "sp-role-policy-malformed", "key": "rolePolicy", "message": message, **extra}


def read_role_policy(values: dict) -> tuple[dict, list[dict]]:
    """`(policy, issues)`: `specs.rolePolicy` completed with the defaults. An unknown mode, action
    or role is dropped and reported; only the actions it declares replace the default lists."""
    policy = {"mode": DEFAULT_POLICY["mode"], "agents": DEFAULT_POLICY["agents"],
              "actions": {a: list(r) for a, r in DEFAULT_POLICY["actions"].items()}}
    raw = values.get("rolePolicy")
    if raw is None:
        return policy, []
    if not isinstance(raw, dict):
        return policy, [_issue("`rolePolicy` must be an object {mode, agents, actions}")]
    issues: list[dict] = []
    for key in sorted(set(raw) - {"mode", "agents", "actions"}):
        issues.append(_issue(f"`rolePolicy.{key}` is read by nothing (known: mode, agents, "
                             f"actions)", field=key))
    for key, allowed in (("mode", MODES), ("agents", AGENT_MODES)):
        if key not in raw:
            continue
        if raw[key] in allowed:
            policy[key] = raw[key]
            if raw[key] == "allow":
                policy["agentsDeclared"] = True
        else:
            issues.append(_issue(f"`rolePolicy.{key}` must be one of {', '.join(allowed)}; the "
                                 f"default {policy[key]} applies", field=key))
    actions = raw.get("actions")
    if actions is None:
        return policy, issues
    if not isinstance(actions, dict):
        issues.append(_issue("`rolePolicy.actions` must be an object keyed by action",
                             field="actions"))
        return policy, issues
    for action, roles in actions.items():
        if action not in ACTIONS:
            issues.append(_issue(f"`rolePolicy.actions.{action}` is no action "
                                 f"({', '.join(ACTIONS)})", action=action))
            continue
        if not isinstance(roles, list):
            issues.append(_issue(f"`rolePolicy.actions.{action}` must be a list of roles",
                                 action=action))
            continue
        kept = []
        for role in roles:
            if role in ROLES:
                if role not in kept:
                    kept.append(role)
            else:
                issues.append(_issue(f"`rolePolicy.actions.{action}` names `{role}`, which is "
                                     f"none of {', '.join(ROLES)}", action=action, role=role))
        policy["actions"][action] = kept
    return policy, issues


def action_of(cmd: str | None, args) -> str | None:
    """The action one `cq specs` invocation takes, or None when it reads or is not guarded."""
    if cmd in ("new", "note"):
        return "capture"
    if cmd in ("milestone-order", "place", "okr-link"):   # no `value`: they always write
        return SETTER_ACTIONS[cmd]
    if cmd == "record":
        writes = getattr(args, "set", None) or getattr(args, "supersede", None)
        return RECORD_ACTIONS.get(getattr(args, "name", None)) if writes else None
    if cmd == "milestone-set":
        writes = getattr(args, "remove", False) or any(
            getattr(args, k, None) is not None
            for k in ("name", "due", "owner", "done_when", "delivered", "motive", "text", "why"))
        return SETTER_ACTIONS[cmd] if writes else None
    if cmd == "effort":
        writes = getattr(args, "clear", False) or any(
            getattr(args, k, None) is not None for k in ("agent", "decide", "review", "act"))
        return SETTER_ACTIONS[cmd] if writes else None
    if cmd == "project-set":
        writes = any(getattr(args, k, None) is not None
                     for k in ("name", "goal", "owner", "state", "text", "why", "add", "remove",
                               "add_milestones", "remove_milestones"))
        return SETTER_ACTIONS[cmd] if writes else None
    if cmd == "step-set":
        writes = any(getattr(args, k, None) not in (None, False)
                     for k in ("name", "owner", "due", "add", "remove", "add_milestones",
                               "remove_milestones", "add_projects", "remove_projects", "confirm",
                               "done", "drop", "reopen"))
        return SETTER_ACTIONS[cmd] if writes else None
    if cmd == "okr-set":
        writes = any(getattr(args, k, None) is not None
                     for k in ("name", "start", "end", "owner", "state", "text", "kr", "why"))
        return SETTER_ACTIONS[cmd] if writes else None
    if cmd in SETTER_ACTIONS:
        writes = getattr(args, "value", None) is not None or getattr(args, "clear", False) \
            or getattr(args, "infer", False) or getattr(args, "add", None) \
            or getattr(args, "remove", None)
        return SETTER_ACTIONS[cmd] if writes else None
    return None


def is_agent_run(env=None) -> bool:
    """The one answer to "is this call an agent's?", for every authorship stamp and for the role
    check: an MCP tool call is, whatever the server's environment says; else `env_agent`."""
    from quenching.mcp import server
    return server.in_tool_call() or env_agent(env)


def env_agent(env=None) -> bool:
    """`QUENCHING_AGENT` true or false decides; without it, any of `AGENT_ENVS` set is an agent."""
    env = os.environ if env is None else env
    declared = str(env.get(AGENT_ENV) or "").strip().lower()
    if declared in _TRUE:
        return True
    if declared in _FALSE:
        return False
    return any(env.get(name) for name in AGENT_ENVS)


def check_override(role, reason, action: str, policy: dict) -> dict | None:
    """The `sp-role-bad-override` refusal of one `--as-role`/`--reason` pair, or None when it is
    whole: both given, the role one of `ROLES` that the action admits, the reason one line of at
    most `MAX_REASON` characters with no e-mail."""
    def bad(message: str) -> dict:
        return {"code": "sp-role-bad-override", "exit": 2, "action": action,
                "message": message, "override": OVERRIDE_HINT}

    role = role.strip() if isinstance(role, str) else role
    reason = reason.strip() if isinstance(reason, str) else reason
    if not role or not reason:
        return bad("`--as-role` and `--reason` go together: name the role and why")
    if role not in ROLES:
        return bad(f"`{role}` is no role ({', '.join(ROLES)})")
    allowed = policy["actions"].get(action, [])
    if role not in allowed:
        return bad(f"`{action}` admits {', '.join(allowed) or 'no role'}; `{role}` cannot "
                   f"override it")
    if "\n" in reason or len(reason) > MAX_REASON:
        return bad(f"the reason is one line of at most {MAX_REASON} characters")
    if has_email(reason):
        return bad("the reason goes to the activity feed, which never carries an e-mail")
    return None


def _lenient(policy: dict, agent: bool) -> bool:
    """Whether an agent run is one the policy may let write out of role: the environment says so,
    or the repository declares `agents: allow`. The default never widens to a tool call alone."""
    return env_agent() or (agent and bool(policy.get("agentsDeclared")))


def decide(action: str, policy: dict, people: list, found: dict, *, agent: bool,
           override: dict | None = None, lenient: bool | None = None) -> dict:
    """`{decision: allow|refuse, why, action, actor, actorRoles, allowed, agent}` — pure. `why`
    is None for a silent allow (in role, or no directory) and names the warning otherwise:
    `override`, `ambiguous-actor`, `unknown-actor`, `no-roles`, `agent`, `warn`."""
    person = found.get("actor") or {}
    roles = list(person.get("roles") or [])
    allowed = list(policy["actions"].get(action, []))
    out = {"decision": "allow", "why": None, "action": action, "actor": person.get("id"),
           "actorRoles": roles, "allowed": allowed, "agent": agent}
    if override:
        return {**out, "why": "override", "role": override["role"], "reason": override["reason"]}
    if not people:
        return out
    if found.get("ambiguous"):
        return {**out, "why": "ambiguous-actor", "ambiguous": list(found["ambiguous"])}
    if not person:
        return {**out, "why": "unknown-actor"}
    if not roles:
        return {**out, "why": "no-roles"}
    if set(roles) & set(allowed):
        return out
    if (agent if lenient is None else lenient) and policy["agents"] == "allow":
        return {**out, "why": "agent"}
    if policy["mode"] == "warn":
        return {**out, "why": "warn"}
    return {**out, "decision": "refuse"}


def refusal_of(verdict: dict) -> dict:
    """The `sp-role-forbidden` refusal of a `refuse` verdict."""
    return {"code": "sp-role-forbidden", "exit": 2, "action": verdict["action"],
            "actor": verdict["actor"], "actorRoles": verdict["actorRoles"],
            "allowed": verdict["allowed"], "override": OVERRIDE_HINT,
            "message": f"`{verdict['action']}` is for {', '.join(verdict['allowed']) or 'no role'};"
                       f" {verdict['actor']} holds {', '.join(verdict['actorRoles'])}. A role "
                       f"guards against mistakes: to act anyway, pass {OVERRIDE_HINT}"}


def guard_action(action: str, root: str, *, role=None, reason=None, agent: bool | None = None,
                 cfg: dict | None = None) -> tuple[dict | None, dict | None]:
    """`(warning, refusal)` for one action at `root`: `warning` is the verdict to show when it
    names a `why`, `refusal` the error to emit instead of writing. Both None: write silently."""
    if cfg is None:
        from quenching.specs.config import load_config
        cfg = load_config(root)
    if cfg.get("configUnread"):     # an unread policy is not the default one
        return None, cfg["configUnread"]
    policy = cfg.get("rolePolicy") or read_role_policy({})[0]
    if policy["mode"] == "off":
        return None, None
    override = None
    if role is not None or reason is not None:
        bad = check_override(role, reason, action, policy)
        if bad:
            return None, bad
        override = {"role": role.strip(), "reason": reason.strip()}
    people = cfg.get("people") or []
    if not people and override is None:
        return None, None
    found = {"actor": None, "via": None, "ambiguous": []}
    if people:
        from quenching.specs.directory import resolve_actor
        found = resolve_actor(root, cfg)
    lenient = None
    if agent is None:
        agent = is_agent_run()
        lenient = _lenient(policy, agent)
    verdict = decide(action, policy, people, found, agent=agent, override=override,
                     lenient=lenient)
    if verdict["decision"] == "refuse":
        return None, refusal_of(verdict)
    return (verdict if verdict["why"] else None), None


def guard(cmd: str | None, args, root: str) -> tuple[dict | None, dict | None]:
    """`guard_action` for one `cq specs` invocation; `(None, None)` when it takes no action."""
    action = action_of(cmd, args)
    if action is None:
        return None, None
    return guard_action(action, root, role=getattr(args, "as_role", None),
                        reason=getattr(args, "reason", None))


def role_line(verdict: dict) -> str:
    """The one text line a warning prints."""
    if verdict["why"] == "override":
        return (f"roles: {verdict['action']} as {verdict['role']} (override: "
                f"{verdict['reason']})")
    return f"roles: {verdict['action']} allowed ({verdict['why']})"


def role_report(root: str, action: str | None = None, cfg: dict | None = None) -> dict:
    """The `roles` read: the policy, the current actor and what it may do, per action."""
    if cfg is None:
        from quenching.specs.config import load_config
        cfg = load_config(root)
    policy = cfg.get("rolePolicy") or read_role_policy({})[0]
    people = cfg.get("people") or []
    found = {"actor": None, "via": None, "ambiguous": []}
    if people:
        from quenching.specs.directory import resolve_actor
        found = resolve_actor(root, cfg)
    agent = is_agent_run()
    person = found.get("actor") or {}
    rows = []
    for name in (ACTIONS if action is None else (action,)):
        if policy["mode"] == "off":
            verdict = {"decision": "allow", "why": "off"}
        else:
            verdict = decide(name, policy, people, found, agent=agent,
                             lenient=_lenient(policy, agent))
        rows.append({"action": name, "roles": list(policy["actions"].get(name, [])),
                     "verbs": list(COVERS[name]), "allowed": verdict["decision"] == "allow",
                     "why": verdict["why"]})
    return {"ok": True, "mode": policy["mode"], "agents": policy["agents"],
            "directory": bool(people),
            "actor": {"id": person.get("id"), "via": found.get("via") if person else None,
                      "roles": list(person.get("roles") or []),
                      "ambiguous": list(found.get("ambiguous") or []), "agent": agent},
            "count": len(rows), "actions": rows, "issues": list(cfg.get("roleIssues") or [])}
