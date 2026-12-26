"""`digest` — one command's evidence: counts, redundant reads, corrections.

Moved verbatim out of the pre-refactor session script."""
from __future__ import annotations

import json
from pathlib import Path

from quenching.common.output import FINDINGS, OK, refuse
from quenching.session.cqcalls import summarize
from quenching.session.evidence import (assign_corrections, clip, digest_command, quoted,
                                        quoted_cq)
from quenching.session.model import normalize
from quenching.session.opencode_transcript import OpenCodeError, read_opencode, wants_opencode
from quenching.session.parse import read_lines, read_session, silence_refusal
from quenching.session.transcript import resolve_transcript


def cmd_digest(args) -> int:
    cwd = Path.cwd().resolve()
    # OpenCode first, as `context` does: it is the innermost shell when one harness is opened
    # from the other. With no id and no running OpenCode session, Claude Code's transcripts are
    # tried first and the newest OpenCode session in this directory is the fallback.
    opencode = wants_opencode(args.transcript)
    path = how = None
    if not opencode:
        path, how = resolve_transcript(args.transcript, cwd)
        opencode = path is None and not args.transcript
    if opencode:
        try:
            lines, label, found, _ = read_opencode(args.transcript, cwd)
        except OpenCodeError as error:
            if path is None and how and not wants_opencode(args.transcript):
                return refuse({"code": "se-no-transcript", "message": how}, args.json)
            return refuse({"code": error.code, "message": error.message}, args.json)
        model, path, how = read_lines(lines, label), label, found
    elif path is None:
        return refuse({"code": "se-no-transcript", "message": how}, args.json)
    else:
        model = read_session(path)

    model_objects = model.pop("_commands")
    objects = model_objects
    corrections = model["corrections"]

    silent = silence_refusal(model)
    if silent:
        return refuse(silent, args.json)

    if args.command:
        want = normalize(args.command)
        objects = [c for c in objects if c.name == want]
        if not objects:
            found = ", ".join(clip(c.name, args.max_quote) for c in model_objects[:args.cap])
            more = len(model_objects) - args.cap
            return refuse({"code": "se-unknown-command",
                           "message": f"no command named {want!r} in this transcript; found {found}"
                                      + (f" and {more} more" if more > 0 else "")},
                          args.json)

    # Assignment runs over EVERY command in the session, not just the ones being digested:
    # a `--command` filter must not silently hand one command a turn that belonged to the
    # stage running next to it.
    attached, unassigned = assign_corrections(corrections, model_objects)
    session_cq = summarize(model["cq"]["shell"], model["cq"]["mcp"])
    digested = [digest_command(c, attached[c.name], args.max_quote, args.cap,
                               session_cq["connected"])
                for c in objects]

    # An anomaly's message is this tool's prose around command names: only the names are cut.
    names = sorted((c.name for c in model_objects), key=len, reverse=True)
    anomalies = []
    for anomaly in model["anomalies"][:args.cap]:
        message = anomaly["message"]
        for name in names:
            if len(name) > args.max_quote:
                message = message.replace(name, clip(name, args.max_quote))
        anomalies.append(anomaly | {"message": message})
    session_cq = quoted_cq(session_cq, args.max_quote)

    payload = {
        "ok": bool(digested),
        "transcript": model["transcript"],
        "resolvedBy": how,
        "session": {key: quoted(value, args.max_quote) for key, value in model["session"].items()},
        "lines": model["lines"],
        "unparsed": model["unparsed"],
        "anomalies": anomalies,
        "unattributedToolCalls": model["unattributedToolCalls"],
        "cq": session_cq,
        "maxQuote": args.max_quote,
        "commands": digested,
        "unassignedCorrections": [{"line": c["line"], "kind": c["kind"],
                                   "quote": clip(c["text"], args.max_quote)}
                                  for c in unassigned[:args.cap]],
    }
    for key, total in (("anomalies", len(model["anomalies"])),
                       ("unassignedCorrections", len(unassigned))):
        dropped = total - len(payload[key])
        if dropped > 0:
            payload.setdefault("truncated", {})[key] = dropped

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"transcript: {path}  ({how})   lines={payload['lines']}"
              f"  unparsed={payload['unparsed']}")
        for a in payload["anomalies"]:
            print(f"  ! {a['code']} line {a['line']}: {a['message']}")
        q = session_cq
        ratio = "-" if q["shellRatio"] is None else f"{q['shellRatio']:.0%}"
        print(f"cq calls: shell={q['shellCalls']}  mcp={q['mcpCalls']}  shell share={ratio}"
              f"  connected={'yes' if q['connected'] else 'no MCP call seen'}")
        for verb, count in q["fellToShell"].items():
            print(f"  fell to the shell with the server connected x{count}: cq {verb}")
        for c in digested:
            n = c["counts"]
            print(f"\n{c['command']}  [{', '.join(c['entryForms'])}]"
                  f"  lines {c['attributedRun']['firstLine']}-{c['attributedRun']['lastLine']}"
                  f"{'' if c['attributedRun']['closed'] else '  [UNCLOSED]'}")
            print(f"  tool calls: {n['toolCalls']}"
                  f"  | files read: {n['distinctFilesRead']}"
                  f"  | files written: {n['distinctFilesWritten']} ({n['writes']} writes)"
                  f"  | redundant read targets: {n['repeatedReadTargets']}"
                  f"  | repeated shell: {n['repeatedShellCommands']}"
                  f"  | interrupts: {n['interrupts']}"
                  f"  | interjections: {n['interjections']}")
            if c["tools"]:
                print("  tools: " + ", ".join(f"{k}={v}" for k, v in c["tools"].items()))
            for r in c["repeatedReads"]:
                if r["redundant"]:
                    print(f"  redundant read x{r['count']}: {r['target']}  {r['windows']}")
            for s in c["repeatedShell"]:
                print(f"  repeated shell x{s['count']}: {s['command']}")
            for k in c["corrections"]:
                print(f"  {k['kind']} ({k['when']}) @ line {k['line']}: {k['quote']}")
            # A capped list that does not say it was capped reads as a complete one.
            for key, n in sorted(c.get("truncated", {}).items()):
                print(f"  … {n} more {key} not shown (--cap {args.cap})")
        for key, n in payload.get("truncated", {}).items():
            print(f"… {n} more {key} not shown (--cap {args.cap})")
    return FINDINGS if model["anomalies"] else OK
