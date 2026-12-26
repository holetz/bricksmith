"""What the parsed model is evidence OF — human turns attached to the command they
are about, and one command's bounded digest.

Moved verbatim out of the pre-refactor session script."""
from __future__ import annotations

import json

from quenching.session.cqcalls import summarize
from quenching.session.model import Command


def clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:max(limit - 1, 0)] + "…"


def quoted(value, limit: int):
    """A value copied from a transcript, bounded: a string is clipped, a number or None stays, and
    anything else (a transcript is free JSON) is clipped as its own JSON text."""
    if value is None or isinstance(value, (int, float)):
        return value
    return clip(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), limit)


def quoted_keys(counts: dict, limit: int) -> dict:
    """A tally with its keys clipped; keys that become one after the clip have their counts added."""
    out: dict = {}
    for key, count in counts.items():
        key = quoted(key, limit)
        out[key] = out.get(key, 0) + count
    return out


def quoted_cq(report: dict, limit: int) -> dict:
    """`summarize`'s report with the verbs, read off the transcript, clipped."""
    return report | {key: quoted_keys(report[key], limit)
                     for key in ("shell", "mcp", "fellToShell", "cliByDesign")}


def assign_corrections(corrections: list, ordered: list) -> tuple[dict, list]:
    """Attach each human turn to the command it is evidence about.

    Inside a span is unambiguous. The harder case is the turn that lands just *after* one:
    an interrupt ENDS the span it belongs to, so the strongest evidence a command misfired
    always falls outside it by construction. Those attach to the command that just stopped,
    tagged `after` rather than `during`, because a report that cannot tell the two apart is
    guessing and should say so.
    """
    # A stage's windows are its executions, as a stage and run directly; a command never run
    # as a stage has one window, its whole attributed run. A conductor's window wraps every
    # stage it called, so a turn inside both belongs to the innermost one — the latest to
    # open, then the narrowest.
    spans = [(lo, hi, c) for c in ordered if c.first is not None
             for lo, hi in ((c.runs + c.direct) if c.runs else [(c.first, c.last)])]
    out, unassigned = {c.name: [] for c in ordered}, []
    for corr in corrections:
        line, hit = corr["line"], None
        inside = [s for s in spans if s[0] <= line <= s[1]]
        if inside:
            hit = (max(inside, key=lambda s: (s[0], -s[1]))[2], "during")
        else:
            # outside every window: the one that ended last before this turn just stopped
            prior = [s for s in spans if s[1] < line]
            if prior:
                hit = (max(prior, key=lambda s: (s[1], s[0]))[2], "after")
        if hit is None:
            unassigned.append(corr)
        else:
            out[hit[0].name].append(dict(corr, when=hit[1]))
    return out, unassigned


def digest_command(cmd: Command, corrections: list, limit: int, cap: int,
                   connected: bool | None = None) -> dict:
    """One command's evidence, bounded. Counts are exact; every string copied from the transcript is
    clipped to `limit` here, and the parser keeps the whole value.

    `connected` is the session's reading of the MCP server (`cqcalls.summarize`); left out, the
    command's own MCP calls decide."""
    repeated_reads = []
    for target, windows in cmd.reads.items():
        if len(windows) < 2:
            continue
        tally = {}
        for w in windows:
            tally[w] = tally.get(w, 0) + 1
        repeated_reads.append({
            "target": quoted(target, limit),
            "count": len(windows),
            "windows": quoted_keys(dict(sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))),
                                   limit),
            # The same window fetched twice is a redundant read. Different windows are
            # paging through one file, which is the tool working as intended.
            "redundant": max(tally.values()) > 1,
        })
    repeated_reads.sort(key=lambda r: (-r["count"], r["target"]))

    repeated_shell = [{"command": clip(c, limit), "count": n}
                      for c, n in sorted(cmd.shell.items(), key=lambda kv: (-kv[1], kv[0]))
                      if n > 1]

    mine = corrections           # already attached to this command by assign_corrections

    out = cmd.as_dict()
    out["command"] = quoted(out["command"], limit)
    out["plugin"] = quoted(out["plugin"], limit)
    out["invocations"] = [inv | {key: quoted(inv[key], limit)
                                 for key in ("timestamp", "args", "invokedBy")}
                          for inv in cmd.invocations[:cap]]
    out["tools"] = quoted_keys(out["tools"], limit)
    out["attributedRun"] = out["attributedRun"] | {
        key: quoted(out["attributedRun"][key], limit)
        for key in ("firstTimestamp", "lastTimestamp", "mayIncludeTurnsFrom")}
    out["repeatedReads"] = repeated_reads[:cap]
    out["repeatedShell"] = repeated_shell[:cap]
    out["corrections"] = [{"line": c["line"], "timestamp": quoted(c["timestamp"], limit),
                           "kind": c["kind"], "when": c["when"],
                           "quote": clip(c["text"], limit)}
                          for c in mine[:cap]]
    out["counts"] = {
        "toolCalls": cmd.tool_calls,
        "distinctFilesRead": len(cmd.reads),
        "distinctFilesWritten": len(cmd.touches),
        "writes": sum(cmd.touches.values()),
        "repeatedReadTargets": sum(1 for r in repeated_reads if r["redundant"]),
        "repeatedShellCommands": len(repeated_shell),
        "interrupts": sum(1 for c in mine if c["kind"] == "interrupt"),
        "interjections": sum(1 for c in mine if c["kind"] == "interjection"),
        "cqShell": sum(cmd.cq_shell.values()),
        "cqMcp": sum(cmd.cq_mcp.values()),
    }
    out["cq"] = quoted_cq(summarize(cmd.cq_shell, cmd.cq_mcp, connected), limit)
    totals = {"invocations": len(cmd.invocations), "repeatedReads": len(repeated_reads),
              "repeatedShell": len(repeated_shell), "corrections": len(mine)}
    for key, total in totals.items():
        dropped = total - len(out[key])
        if dropped > 0:
            out.setdefault("truncated", {})[key] = dropped
    return out
