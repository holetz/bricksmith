"""Active agent time from a session's timeline, without what it waited for.

A timeline is `(messages, tools)`: the intervals of the agent's messages and `(name, start, end)`
of its tool calls, in seconds. A tool that waits for a person is not work, and a call that waits
for a subagent is the child session's work, counted there. A message's interval spans the calls it
made, so those waits and any aborted call are cut out of it; a test or a gate running is work."""
from __future__ import annotations

# Tool names without their `mcp__…__` bridge prefix, lower case.
WAITS_FOR_A_PERSON = frozenset({"question", "askuserquestion", "exitplanmode"})
WAITS_FOR_A_SUBAGENT = frozenset({"subagent", "task", "agent"})


def merge(intervals) -> list:
    """The union of `(start, end)` intervals, sorted and disjoint; empty or reversed ones drop."""
    out: list = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def subtract(intervals, holes) -> list:
    out: list = []
    cut = merge(holes)
    for start, end in merge(intervals):
        for low, high in cut:
            if high <= start or low >= end:
                continue
            if low > start:
                out.append((start, low))
            start = high
        if end > start:
            out.append((start, end))
    return out


# The name a reader gives a call somebody aborted: its end is when it was interrupted.
ABORTED = "aborted"


def _bare(name) -> str:
    return (name or "").rpartition("__")[2].lower()


def is_work(name) -> bool:
    """Whether a call of this tool is time the agent worked."""
    return _bare(name) not in WAITS_FOR_A_PERSON | WAITS_FOR_A_SUBAGENT | {ABORTED}


def active(messages: list, tools: list) -> list:
    waits, work = [], []
    for name, start, end in tools:
        if not is_work(name):
            waits.append((start, end))
        else:
            work.append((start, end))
    return merge([*subtract(messages, waits), *work])


def minutes(intervals) -> float:
    """The length of disjoint intervals, in minutes with one decimal."""
    return round(sum(end - start for start, end in intervals) / 60, 1)
