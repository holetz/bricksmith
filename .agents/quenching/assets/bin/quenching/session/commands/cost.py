"""`cost` — what a session's subagents spent, per agent type, model and window.

Reads every `agent-*.jsonl` under `<session>/subagents/`, at any depth, with the agent type taken from the
`agent-*.meta.json` beside each. The Claude Code transcript writes one record per content
block and repeats the same `message.id` with a growing `usage`, so the unit counted here is
the request (one `message.id`), never the line, and the request keeps its final usage. Two
transcripts in scope that carry the same request count it once; a copy that another session holds
is not looked for, because `cost` reads one session.

Tokens are never summed across models: tiers price differently, so the totals are per model
and the payload has no grand total."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from quenching.common.output import FINDINGS, OK, refuse
from quenching.session.model import bare_agent
from quenching.session.transcript import agent_files, own_sessions, resolve_project_dirs, resolve_transcript

UNKNOWN = "unknown"


def subagents_dir(arg: str | None) -> tuple[Path | None, str]:
    """The `subagents/` directory for an explicit directory, or the session `resolve_transcript` finds."""
    if arg:
        p = Path(arg).expanduser()
        if p.is_dir():
            sub = p / "subagents"
            return (sub if sub.is_dir() else p), "explicit directory"
    if not arg:
        cwd = Path.cwd().resolve()
        dirs, _ = resolve_project_dirs(cwd)
        if dirs:
            found = {f.stem: f for f in own_sessions(
                dirs, cwd, lambda f: (f.with_suffix("") / "subagents").is_dir())}
            live = sorted(found)
            if len(live) > 1:
                return None, ("several sessions have subagents here, pass the session id of the one to "
                              "cost: " + ", ".join(live))
            if len(live) == 1:
                current, _ = resolve_transcript(None, Path.cwd().resolve())
                if current is not None and current.stem != live[0]:
                    return None, (f"the most recent session {current.stem} has no subagents yet; "
                                  f"pass the session id to cost another one: {live[0]}")
                return found[live[0]].with_suffix("") / "subagents", "the only session with subagents in the project dir"
    path, how = resolve_transcript(arg, Path.cwd().resolve())
    if path is None:
        return None, how
    return path.with_suffix("") / "subagents", how


def _agent_type(transcript: Path) -> str:
    meta = transcript.with_name(transcript.stem + ".meta.json")
    try:
        kind = json.loads(meta.read_text(encoding="utf-8")).get("agentType")
    except (OSError, ValueError, AttributeError):
        return UNKNOWN
    return kind if isinstance(kind, str) and kind else UNKNOWN


def _meta(transcript: Path) -> dict:
    meta = transcript.with_name(transcript.stem + ".meta.json")
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _agent_id(transcript: Path) -> str:
    return transcript.stem.removeprefix("agent-")


def scoped(transcripts: list, descendants_of: str | None, nested: bool) -> list:
    """The transcripts inside the scope: children of `descendants_of` (transitively), or every
    agent that has a `parentAgentId`. No scope keeps them all."""
    if not descendants_of and not nested:
        return transcripts
    parent = {}
    for tr in transcripts:
        pid = _meta(tr).get("parentAgentId")
        parent[_agent_id(tr)] = pid if isinstance(pid, str) and pid else None
    if nested:
        return [tr for tr in transcripts if parent[_agent_id(tr)]]

    def inside(agent: str) -> bool:
        seen = set()
        while agent in parent and agent not in seen:
            seen.add(agent)
            agent = parent[agent]
            if agent == descendants_of:
                return True
        return False
    return [tr for tr in transcripts if inside(_agent_id(tr))]


def _started(transcript: Path) -> tuple:
    """When an agent began: its earliest record timestamp (file mtime breaks a tie or fills a gap)."""
    first = None
    try:
        with transcript.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                when = parse_instant(rec.get("timestamp")) if isinstance(rec, dict) else None
                if when is not None and (first is None or when < first):
                    first = when
    except OSError:
        pass
    floor = datetime.min.replace(tzinfo=timezone.utc)
    try:
        mtime = transcript.stat().st_mtime
    except OSError:
        mtime = 0.0
    return (first or floor, mtime)


def latest_orchestrator(transcripts: list) -> str | None:
    """The agent id of the most recently started `spec-orchestrator` (or the older `orchestrator`) (orchestrators run one at a time)."""
    found = [tr for tr in transcripts if bare_agent(_agent_type(tr)) in ("spec-orchestrator", "orchestrator")]
    return _agent_id(max(found, key=_started)) if found else None


def parse_instant(value) -> datetime | None:
    """An ISO-8601 instant as an aware datetime (`Z` accepted; naive reads as UTC), else None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _requests(transcript: Path, anomalies: list) -> dict:
    """Request key -> (model, usage, timestamp, line, origin) with the usage of the largest `output_tokens`
    seen; `origin` is (message.id or None, whether the record says it was forked, its `sessionId`)."""
    seen: dict = {}
    with transcript.open(encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                anomalies.append({"file": transcript.name, "line": n, "message": "unparsable record"})
                continue
            if not isinstance(rec, dict):
                anomalies.append({"file": transcript.name, "line": n, "message": "record is not a JSON object"})
                continue
            msg = rec.get("message") if rec.get("type") == "assistant" else None
            usage = msg.get("usage") if isinstance(msg, dict) else None
            if not isinstance(usage, dict):
                continue
            key = msg.get("id") or rec.get("requestId") or rec.get("uuid")
            if key is None:
                continue
            prev = seen.get(key)
            if prev is None or (usage.get("output_tokens") or 0) >= (prev[1].get("output_tokens") or 0):
                model = msg.get("model")
                seen[key] = (model if isinstance(model, str) and model else UNKNOWN, usage,
                             parse_instant(rec.get("timestamp")), n,
                             (msg.get("id"), bool(rec.get("forkedFrom")), rec.get("sessionId")))
    return seen


def _n(usage: dict, key: str) -> int:
    v = usage.get(key)
    return v if isinstance(v, int) else 0


def aggregate(directory: Path, descendants_of: str | None = None, nested: bool = False,
              since: datetime | None = None, latest: bool = False,
              root: str | None = None, priced: bool = False) -> dict:
    anomalies: list = []
    groups: dict = {}
    if latest:
        descendants_of = latest_orchestrator(agent_files(directory))
        if descendants_of is None:
            return {"groups": [], "byModel": [], "anomalies": [], "noOrchestrator": True}
    transcripts = scoped(agent_files(directory), descendants_of, nested)
    from quenching.session.commands.cache import _context, claude_rows, request_usd, unique  # cache imports this module

    def in_window():
        for tr in transcripts:
            for req, origin, line in claude_rows(tr, "subagent", _agent_type(tr), anomalies):
                if since is not None and req.at is None:
                    anomalies.append({"file": tr.name, "line": line,
                                      "message": "request has no parsable timestamp, not counted under --since"})
                elif since is None or req.at >= since:
                    yield req, origin

    for r in unique(in_window()):
        g = groups.setdefault((r.agent, r.model), {
            "agentType": r.agent, "model": r.model, "requests": 0, "input": 0,
            "cacheRead": 0, "cacheWrite": 0, "output": 0, "maxWindow": 0})
        g["requests"] += 1
        g["input"] += r.input
        g["cacheRead"] += r.read
        g["cacheWrite"] += r.write
        g["output"] += r.output
        g["maxWindow"] = max(g["maxWindow"], _context(r))
        if priced:
            add_usd(g, request_usd(r))
    rows = sorted(groups.values(), key=lambda g: (g["agentType"], g["model"]))
    models: dict = {}
    for g in rows:
        m = models.setdefault(g["model"], {"model": g["model"], "requests": 0, "input": 0,
                                           "cacheRead": 0, "cacheWrite": 0, "output": 0})
        for k in ("requests", "input", "cacheRead", "cacheWrite", "output"):
            m[k] += g[k]
        if priced:
            add_usd(m, g["usd"])
    from quenching.session.commands.context import effective_budgets  # context imports this module
    agents = agent_peaks(transcripts, effective_budgets(root or Path.cwd()))
    return {"groups": rows, "byModel": sorted(models.values(), key=lambda m: m["model"]),
            "agents": agents, **over_budget(agents),
            "anomalies": anomalies}


BY_REQUEST = ("list price estimate, each request at its prompt size; a cache write with no recorded "
              "lifetime at the 5-minute rate")
BY_TOTAL = ("list price estimate over the summed tokens, with no long-prompt rate; cache writes at the "
            "5-minute rate")


def add_usd(row: dict, cost: float | None) -> None:
    """Add one price to `row["usd"]`; one unpriced part leaves the row unpriced."""
    total = row.get("usd", 0.0)
    row["usd"] = None if total is None or cost is None else total + cost


def price_rows(out: dict) -> None:
    """`--usd`: each group and model row at list price. A row summed request by request keeps its sum;
    a store that holds only totals (OpenCode) prices the total. An unpriced model is `null`, never a
    neighbour's rate."""
    from quenching.session import pricing
    basis = BY_REQUEST
    for row in [*out["groups"], *out["byModel"]]:
        if "usd" not in row:
            basis = BY_TOTAL
            row["usd"] = pricing.usd(row["model"], input=row["input"], cache_read=row["cacheRead"],
                                     write_other=row["cacheWrite"], output=row["output"])
        elif row["usd"] is not None:
            row["usd"] = round(row["usd"], 6)
    out["pricing"] = {"sourceDate": pricing.table()["sourceDate"], "basis": basis}


def money(value: float | None) -> str:
    return "unpriced" if value is None else f"{value:.4f}"


def agent_peaks(transcripts: list, budgets: dict) -> list:
    """Each agent's recorded context peak against its role budget, whole transcript.

    `exceeded` is None where no role budget exists or neither verdict is proven: unmeasured, never
    within. Without full `usage.iterations` coverage a message's own `usage` still bounds its windows
    from above (it can sum several iterations), so it proves within and never over; `peakSource`
    names a verdict reached that way, and is absent where the iterations measured the peak."""
    from quenching.session.commands.context import ROLES, measure_context  # context imports this module
    rows = []
    for tr in transcripts:
        try:
            m = measure_context(tr, budgets)
        except (OSError, UnicodeError):
            agent_type = _agent_type(tr)
            role = ROLES.get(bare_agent(agent_type), "unknown")
            m = {"agentType": agent_type, "role": role, "peakContext": None,
                 "budget": budgets.get(role), "exceeded": None}
        row = {"agentId": _agent_id(tr), "agentType": m["agentType"], "role": m["role"],
               "peakContext": m["peakContext"], "budget": m["budget"], "exceeded": m["exceeded"]}
        if row["exceeded"] is None and row["budget"] is not None:
            _bound(row, m)
        rows.append(row)
    return rows


def _bound(row: dict, m: dict) -> None:
    """The verdict that partial iteration coverage still proves, written into `row`."""
    observed, upper = m.get("observedIterationPeak"), m.get("peakUpperBound")
    if observed is not None and observed > row["budget"]:
        row.update(peakContext=observed, exceeded=True, peakSource="observed-iteration")
    elif (upper is not None and upper <= row["budget"] and not m["anomalies"]
          and m["measuredTurns"] == m["turns"]):
        row.update(peakContext=upper, exceeded=False, peakSource="usage-upper-bound")


def over_budget(agents: list) -> dict:
    """`overBudget`, never an empty list where nothing was compared; the count of those left out."""
    budgeted = [a for a in agents if a["budget"] is not None]
    compared = [a for a in budgeted if a["exceeded"] is not None]
    if not compared:
        reason = (f"no peak was compared: {len(budgeted)} budgeted agent(s) without a measured one"
                  if budgeted else "no agent in scope has a role budget to compare with")
        return {"overBudget": None, "overBudgetReason": reason}
    out: dict = {"overBudget": [a["agentId"] for a in compared if a["exceeded"]]}
    if len(compared) < len(budgeted):
        out["overBudgetUnmeasured"] = len(budgeted) - len(compared)
    return out


def _since(args):
    """(instant, refusal): `--since` parsed, or why it is not an instant."""
    if not getattr(args, "since", None):
        return None, None
    when = parse_instant(args.since)
    if when is None:
        return None, {"code": "se-bad-since", "message": f"--since is not an ISO-8601 instant: {args.since}"}
    return when, None


def _cell(value, width: int) -> str:
    return f"{'-' if value is None else value:>{width}}"


def _print(out: dict, args, how: str) -> int:
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        priced = "pricing" in out
        print(f"subagents: {out['subagents']}  ({how})")
        if "measured" in out:
            print(out["measured"]["note"])
        print(f"{'agentType':<22}{'model':<26}{'req':>6}{'input':>9}{'cacheRead':>12}"
              f"{'cacheWrite':>12}{'output':>9}{'maxWindow':>11}" + (f"{'usd':>12}" if priced else ""))
        for g in out["groups"]:
            print(f"{g['agentType']:<22}{g['model']:<26}{_cell(g['requests'], 6)}{g['input']:>9}"
                  f"{g['cacheRead']:>12}{g['cacheWrite']:>12}{g['output']:>9}{_cell(g['maxWindow'], 11)}"
                  + (f"{money(g['usd']):>12}" if priced else ""))
        print("\nper model (tiers are never summed together):")
        for m in out["byModel"]:
            print(f"  {m['model']}: req={'-' if m['requests'] is None else m['requests']} input={m['input']}"
                  f" cacheRead={m['cacheRead']} cacheWrite={m['cacheWrite']} output={m['output']}"
                  + (f" usd={money(m['usd'])}" if priced else ""))
        if priced:
            print(f"usd: {out['pricing']['basis']}; prices of {out['pricing']['sourceDate']}")
        if out["overBudget"] is None:
            print(f"over budget: not measured — {out['overBudgetReason']}")
        elif "overBudgetUnmeasured" in out:
            print(f"over budget: {', '.join(out['overBudget']) or 'none measured'}; "
                  f"{out['overBudgetUnmeasured']} budgeted agent(s) not measured")
        bounded = sum(a.get("peakSource") == "usage-upper-bound" for a in out["agents"] or [])
        if bounded:
            print(f"{bounded} peak(s) taken from message usage (an upper bound, within budget)")
        for a in out["anomalies"]:
            print(f"  ! {a['file']} line {a['line']}: {a['message']}")
    return FINDINGS if out["anomalies"] else OK


def _cost_opencode(args) -> int:
    """The tree of an OpenCode session, from its database (opened read-only)."""
    from quenching.session import opencode_cost  # these import commands.cache, which imports this module
    from quenching.session.opencode_transcript import OpenCodeError
    marker = getattr(args, "self_marker", None)
    if marker and not args.transcript:
        return refuse({"code": "se-opencode-self", "message":
                       "on OpenCode --self finds no session by itself: pass the caller's own session id as "
                       "transcript=<session id> ($OPENCODE_SESSION_ID in its shell); the answer then measures "
                       "that session's descendants"}, args.json)
    since, bad = _since(args)
    if bad:
        return refuse(bad, args.json)
    try:
        sessions, path, how, root = opencode_cost.read_tree(args.transcript, Path.cwd().resolve(),
                                                            getattr(args, "opencode_db", None))
    except OpenCodeError as error:
        return refuse({"code": error.code, "message": error.message}, args.json)
    # A subagent is a session of its own, so the id already names the caller and the marker selects nothing.
    descendants_of = root if marker else getattr(args, "descendants_of", None)
    measured = (f"measured the descendants of session {root}, not the session itself; the --self marker "
                "was not used") if marker else None
    out = opencode_cost.aggregate(sessions, root, descendants_of,
                                  getattr(args, "nested", False),
                                  int(since.timestamp() * 1000) if since else None,
                                  getattr(args, "latest_orchestrator", False))
    if out.get("noOrchestrator"):
        return refuse({"code": "se-no-orchestrator",
                       "message": f"--latest-orchestrator: no orchestrator agent under session {root}"}, args.json)
    if out.get("unknownScope"):
        return refuse({"code": "se-no-transcript", "message":
                       f"--descendants-of: session {out['unknownScope']} is not in the tree of {root}"}, args.json)
    if not out["groups"]:
        message = f"no session with tokens under {root} in {path}"
        return refuse({"code": "se-no-requests", "message": f"{message}: {measured}" if marker else message},
                      args.json)
    out.update(ok=True, subagents=f"{path}#{root}", resolvedBy=how)
    if marker:
        out["measured"] = {"scope": "descendants", "session": root, "selfMarker": "ignored", "note":
                           f"{measured}; context peaks are not measured on OpenCode, so overBudget "
                           "is null"}
    if getattr(args, "usd", False):
        price_rows(out)
    return _print(out, args, how)



def _copilot_asked(args) -> bool:
    """Whether this call is about the Copilot store: a home named, its session id, or the running client.

    The client exports `COPILOT_HOME` to every child, so that is the default source — but only when
    its store has a session for this checkout: a client that never opened this repository keeps
    answering from Claude, which is the session the caller meant."""
    from quenching.session import copilot
    if getattr(args, "copilot_home", None):
        return True
    try:
        known = copilot.sessions(copilot.home(None))
    except copilot.CopilotError:
        return False
    if getattr(args, "transcript", None):
        return args.transcript in known
    if not copilot.wants_copilot(None, None):
        return False
    return any(copilot.is_default(row, Path.cwd().resolve()) for row in known.values())


def _copilot_rows(rows: list, agents: dict, priced: bool = False) -> tuple[list, list]:
    """(groups by agent and model, byModel) with `input` the fresh tokens and `maxWindow` the prompt total."""
    from quenching.session import copilot, pricing
    groups: dict = {}
    for request in rows:
        agent = bare_agent(copilot.agent_name(request.agent_id, agents))
        g = groups.setdefault((agent, request.model), {
            "agentType": agent, "model": request.model, "sessions": 1, "requests": 0,
            "input": 0, "cacheRead": 0, "cacheWrite": 0, "output": 0, "reasoning": 0,
            "maxWindow": 0, "_nano": 0, "_creditsReported": True})
        g["requests"] += 1
        g["input"] += request.fresh
        g["cacheRead"] += request.cache_read
        g["cacheWrite"] += request.cache_write
        g["output"] += request.output
        g["reasoning"] += request.reasoning
        g["maxWindow"] = max(g["maxWindow"], request.input)
        if priced:
            add_usd(g, pricing.usd(request.model, input=request.fresh, cache_read=request.cache_read,
                                   write_other=request.cache_write, output=request.output,
                                   prompt_tokens=request.input))
        if request.nano_aiu is None:
            g["_creditsReported"] = False
        else:
            g["_nano"] += request.nano_aiu
    out = sorted(groups.values(), key=lambda g: (g["agentType"], g["model"]))
    models: dict = {}
    for g in out:
        m = models.setdefault(g["model"], {"model": g["model"], "sessions": 1, "requests": 0, "input": 0,
                                           "cacheRead": 0, "cacheWrite": 0, "output": 0, "reasoning": 0,
                                           "_nano": 0, "_creditsReported": True})
        for key in ("requests", "input", "cacheRead", "cacheWrite", "output", "reasoning"):
            m[key] += g[key]
        if priced:
            add_usd(m, g["usd"])
        m["_nano"] += g["_nano"]
        m["_creditsReported"] = m["_creditsReported"] and g["_creditsReported"]
    for row in [*out, *models.values()]:
        reported, nano = row.pop("_creditsReported"), row.pop("_nano")
        row["aiCredits"] = pricing.aiu(nano) if reported else None
    return out, sorted(models.values(), key=lambda m: m["model"])


def _copilot_agents(rows: list, agents: dict, budgets: dict) -> list:
    """Each agent's prompt peak against its role budget; unknown topology or role stays unmeasured."""
    from quenching.session import copilot
    from quenching.session.commands.context import ROLES
    peaks: dict = {}
    for request in rows:
        peaks[request.agent_id] = max(peaks.get(request.agent_id, 0), request.input)
    out = []
    for agent_id, peak in peaks.items():
        name = bare_agent(copilot.agent_name(agent_id, agents))
        role = "main" if agent_id is None else ROLES.get(bare_agent(name), "unknown")
        budget = budgets.get(role)
        out.append({"agentId": agent_id if agent_id else "main", "agentType": name, "role": role,
                    "peakContext": peak, "budget": budget,
                    "exceeded": peak > budget if budget is not None else None})
    return sorted(out, key=lambda row: row["agentId"])


def _copilot_scope(rows: list, agents: dict, descendants_of: str | None, nested: bool,
                   latest: bool, session: str) -> tuple:
    """(kept requests, refusal): a subtree of the launch tree, parented agents, or the last orchestrator's."""
    from datetime import datetime, timezone
    from quenching.session import copilot
    if latest:
        found = [agent_id for agent_id, row in agents.items()
                 if bare_agent(row.get("name") or "") in ("spec-orchestrator", "orchestrator")]
        if not found:
            return [], {"code": "se-no-orchestrator", "message":
                        f"--latest-orchestrator: no orchestrator agent under session {session}"}
        floor = datetime.min.replace(tzinfo=timezone.utc)
        descendants_of = max(found, key=lambda agent_id: agents[agent_id].get("start") or floor)
    if descendants_of:
        if descendants_of == "main":       # the ledger's own name for the root of the tree
            return [r for r in rows if r.agent_id in agents], None
        if descendants_of not in agents:
            return [], {"code": "se-unknown-agent", "message":
                        f"--descendants-of: agent {descendants_of} is not in the launch tree of {session}"}
        keep = set(copilot.descendant_ids(agents, descendants_of))
        return [r for r in rows if r.agent_id in keep], None
    if nested:
        keep = {agent_id for agent_id, row in agents.items() if row.get("parent")}
        return [r for r in rows if r.agent_id in keep], None
    return rows, None


def _cost_copilot(args) -> int:
    """The tree of a Copilot session from the client's ledger and its event log."""
    from quenching.session import copilot
    from quenching.session.commands.context import effective_budgets
    if getattr(args, "self_marker", None):
        return refuse({"code": "se-copilot-self", "message":
                       "--self has no Copilot marker; scope with --descendants-of <agent id> or "
                       "--latest-orchestrator"}, args.json)
    since, bad = _since(args)
    if bad:
        return refuse(bad, args.json)
    home = copilot.home(getattr(args, "copilot_home", None))
    try:
        session, how = copilot.resolve(home, getattr(args, "transcript", None), Path.cwd().resolve())
        agents, facts = copilot.events(home, session)
        by_session, anomalies = copilot.requests(home, [session], since)
    except copilot.CopilotError as error:
        return refuse({"code": error.code, "message": error.message}, args.json)
    except OSError as error:
        return refuse({"code": "se-unreadable-transcript", "message": str(error)}, args.json)
    rows, refusal = _copilot_scope(by_session[session], agents, getattr(args, "descendants_of", None),
                                   getattr(args, "nested", False),
                                   getattr(args, "latest_orchestrator", False), session)
    if refusal:
        return refuse(refusal, args.json)
    if not rows:
        return refuse({"code": "se-no-requests", "message": f"no Copilot request with usage under {session}"},
                      args.json)
    budgets = effective_budgets(getattr(args, "root", None) or Path.cwd())
    groups, models = _copilot_rows(rows, agents, bool(getattr(args, "usd", False)))
    measured = _copilot_agents(rows, agents, budgets)
    out = {"groups": groups, "byModel": models, "agents": measured,
           **over_budget(measured),
           "anomalies": [*facts.pop("anomalies", []), *anomalies],
           "session": {"id": session, "client": facts.get("client"), "producer": facts.get("producer"),
                       "cwd": facts.get("cwd"), "gitRoot": facts.get("gitRoot")}}
    out.update(ok=True, subagents=f"{copilot.store(home)}#{session}", resolvedBy=how)
    if getattr(args, "usd", False):
        price_rows(out)
    return _print(out, args, how)


def cmd_cost(args) -> int:
    from quenching.session.opencode_cost import wants_opencode_cost  # circular at module level
    if wants_opencode_cost(args.transcript, getattr(args, "opencode_db", None)):
        return _cost_opencode(args)
    if _copilot_asked(args):
        return _cost_copilot(args)
    directory, how = subagents_dir(args.transcript)
    if directory is None:
        code = ("se-ambiguous-session" if how.startswith("several sessions")
                else "se-no-subagents" if how.startswith("the most recent session") else "se-no-transcript")
        return refuse({"code": code, "message": how}, args.json)
    if not directory.is_dir():
        return refuse({"code": "se-no-subagents", "message": f"no subagents directory at {directory}"},
                      args.json)
    since, bad = _since(args)
    if bad:
        return refuse(bad, args.json)
    descendants_of = getattr(args, "descendants_of", None)
    marker = getattr(args, "self_marker", None)
    if marker:
        from quenching.session.commands.context import find_self, refuse_self  # context imports this module
        found, code = find_self(Path(str(directory.parent) + ".jsonl"), marker, "cost", subagents_only=True)
        if found is None:
            options = ([f"--since={args.since}"] if since else []) + (["--usd"] if getattr(args, "usd", False) else [])
            return refuse_self(args, code, f"no single subagent transcript under {directory} carries the marker "
                               f"`{marker}` in a `session cost` call", "cost", args.transcript, *options)
        descendants_of = _agent_id(found)
    out = aggregate(directory, descendants_of, getattr(args, "nested", False), since,
                    getattr(args, "latest_orchestrator", False), getattr(args, "root", None),
                    bool(getattr(args, "usd", False)))
    if out.get("noOrchestrator"):
        return refuse({"code": "se-no-orchestrator",
                       "message": f"--latest-orchestrator: no orchestrator agent under {directory}"}, args.json)
    if not out["groups"]:
        return refuse({"code": "se-no-requests",
                       "message": f"no subagent request with usage under {directory}"}, args.json)
    out.update(ok=True, subagents=str(directory), resolvedBy=how)
    if getattr(args, "usd", False):
        price_rows(out)
    return _print(out, args, how)
