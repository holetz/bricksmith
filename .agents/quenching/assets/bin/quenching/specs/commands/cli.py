"""The specs pillar's argument declarations, its subcommand map, and its entry point.

`build_parser` declares every argument, `DISPATCH` maps a subcommand name to the function that
answers it, and `main` is the pillar's whole entry: the UTF-8 reconfiguration, the repository
resolution, the invocation's `Emitter`, and the single place a `BackendRefusal` becomes an exit code.
`cq specs …` mounts on these three.

Every dispatched verb takes `(args, root, out)`. The third is the invocation's output layer,
carrying the resolution receipt: an object with this call's lifetime, handed down rather than a
module global reached for.

`selftest` is NOT here. `cmd_selftest` is a test and migrates to `tests/`; whether the verb
survives is task 6.3's to decide, and re-adding it is one subparser and one `DISPATCH` row."""
from __future__ import annotations

import argparse
import contextlib
import functools
import importlib
import os
import re
import sys

from quenching.common.leak import DenylistRefused
from quenching.common.output import (CQArgumentParser, OK, _positional_at, _takes_value,
                                     fold_option, refuse, verb_at, comma_list)
from quenching.common.version import VERSION
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.parse.fields import RecordNotReadBack, UnclosedFence
from quenching.specs.commands.delegate import add_parser as add_delegate_parser
from quenching.specs.commands.handoff import add_parser as add_handoff_parser
from quenching.specs.commands.output import Emitter, said_store_read
from quenching.specs import roles
from quenching.specs.config import find_repo_root
from quenching.specs.contract import CONTRACTS
from quenching.specs.directory import ROLES
from quenching.specs.parse import PHASES
from quenching.specs.schema import DEFAULT_VERIFICATION, OUTCOMES, VERIFICATION_POLICIES


def _bounded(low: int, high: int):
    """An argparse `type` for an integer in `[low, high]`, the MCP's page bounds."""
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{value!r} is not an integer") from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be an integer from {low} to {high}")
        return number
    return parse


def _digits(value: str) -> int:
    """An argparse reader for `int` that takes digits alone, so `5_000` is not read as 5000. A
    leading `-` passes: the verb refuses a negative value with its own code."""
    digits = value.removeprefix("-")
    if not (digits.isascii() and digits.isdigit()):
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number written in digits")
    return int(value)


def add_json(sp):
    sp.add_argument("--json", action="store_true", help="machine-readable output")
    return sp


# Verbs that take the spec id as a positional as well as `--spec`; True = the id is required.
SPEC_POSITIONAL = {"status": False, "show": True, "parallel": True, "estimate": True,
                   "depends": True, "schedule": False, "delegate": True, "validate": False,
                   "task": True, "next": False, "activity": False,
                   "agent-time": False}


def add_spec(sp, required: bool, flag_help: str | None = None):
    """`--spec <id>` stays; the id is also accepted positionally, as `section` and `promote` take it."""
    sp.add_argument("spec_id", nargs="?", metavar="ID", help="the spec id (same as --spec)")
    sp.add_argument("--spec", help=flag_help or ("one spec ID" if not required else "the spec ID"))
    sp.set_defaults(id_required=required)  # read by the cq-call lint, which sees no `required=True`
    return sp


def _id_first(sub) -> dict:
    """The verbs whose first positional is the spec id and that declare no `--spec`: `main` folds
    a `--spec <id>` into that positional, so both forms reach them."""
    out = {}
    for name, sp in sub.choices.items():
        first = next((a for a in sp._actions if not a.option_strings), None)
        if first is not None and first.dest == "spec" and "--spec" not in sp._option_string_actions:
            out[name] = sp
    return out


def _split_verb(argv: list[str], parser, verb: str, flags: tuple[str, ...]):
    """`(head, verb parser, rest, values, tail)` of a call of `verb`: `values` is what each of
    `flags` was given, out of `rest`, and `tail` what follows `--`. None for another verb."""
    found = verb_at(argv, parser, (verb,))
    if found is None:
        return None
    start, sp = found
    end = argv.index("--", start) if "--" in argv[start:] else len(argv)
    rest, values, at = [], [], start
    while at < end:
        name, eq, value = argv[at].partition("=")
        # `--text --json` is a flag missing its value, never the value `--json`: that needs `=`.
        if name in flags and (eq or at + 1 < end and not argv[at + 1].startswith("-")):
            at += 0 if eq else 1
            values.append((name, value if eq else argv[at]))
        else:
            take = 2 if name == "--spec" or _takes_value(sp, argv[at]) else 1
            rest += argv[at:at + (1 if eq else take)]
            at += 0 if eq else take - 1
        at += 1
    return argv[:start], sp, rest, values, argv[end:]


def _record_pairs(argv: list[str], parser) -> list[str]:
    """`record`'s `--by V`, `--field k=v` and loose `k=v` pairs as `--set`."""
    split = _split_verb(argv, parser, "record", ("--by", "--field"))
    if split is None:
        return argv
    head, sp, rest, values, tail = split
    pairs = [f"by={value}" if flag == "--by" else value for flag, value in values]
    loose = [at for at in _positional_at(rest, sp) if re.match(r"[A-Za-z_]\w*=", rest[at])]
    pairs += [rest[at] for at in loose]
    if not pairs:
        return argv
    rest = [token for at, token in enumerate(rest) if at not in loose]
    given = [token[6:] if token.startswith("--set=") else (rest + [""])[at + 1]
             for at, token in enumerate(rest) if token.split("=", 1)[0] == "--set"]
    added = []
    for pair in pairs:
        field = pair.partition("=")[0]
        same = [one for one in given if one.partition("=")[0] == field]
        if any(one != pair for one in same):
            sp.error(f"the field `{field}` was given twice and differs "
                     f"({', '.join([*same, pair])})")
        if not same:
            given.append(pair)
            added.append(f"--set={pair}")
    return head + rest + added + tail


# The verbs whose second positional a flag also names; True = extra positionals join it by comma.
SECOND_POSITIONAL = {"section": (("--heading", "--headings"), True), "discover": (("--text",), False)}


def _second_positional(argv: list[str], parser) -> list[str]:
    """`section`'s `--heading`/`--headings` and several titles, and `discover`'s `--text`, as
    the verb's second positional. The id may still come as `--spec`, folded after this."""
    for verb, (flags, join) in SECOND_POSITIONAL.items():
        split = _split_verb(argv, parser, verb, flags)
        if split is None:
            continue
        head, sp, rest, values, tail = split
        spec = next((token.partition("=")[2] or (rest + [""])[at + 1]
                     for at, token in enumerate(rest) if token.split("=", 1)[0] == "--spec"), None)
        at_spec = {at + 1 for at, token in enumerate(rest) if token == "--spec"}
        places = [at for at in _positional_at(rest, sp) if at not in at_spec]
        # Without `--spec` the first positional is the id; with it, only a restated or a second id.
        own = places[:1] if places and (spec is None or rest[places[0]] == spec
                                        or rest[places[0]].isdigit()) else []
        others = places[len(own):]
        if not values and not (join and len(others) > 1):
            return argv
        positional = [rest[at] for at in others]
        flagged = [value for _, value in values]
        if join:
            positional, flagged = [",".join(positional)] if positional else [], \
                [",".join(flagged)] if flagged else []
        if flagged and len({*positional, *flagged}) > 1:
            sp.error(f"the {flags[0].lstrip('-')} was given twice and differs "
                     f"({', '.join([*positional, *flagged])})")
        value = (positional or flagged)[0]
        insert = own[0] + 1 if own else 0
        kept = [token for at, token in enumerate(rest) if at not in others]
        if value.startswith("-") and " " not in value:
            return head + kept + (tail or ["--"]) + [value]
        return head + kept[:insert] + [value] + kept[insert:] + tail
    return argv


def _read_aliases(argv: list[str], parser) -> list[str]:
    """The names a read goes by elsewhere, as the canonical verb, before the parse: `read` is
    `show`, and `epic progress` (or `epic-progress`) is `status`. No write verb has a second name:
    grants and guards match the command text."""
    for at in _positional_at(argv, parser)[:1]:
        if argv[at] == "read":
            return [*argv[:at], "show", *argv[at + 1:]]
        if argv[at] == "epic-progress":
            return [*argv[:at], "status", *argv[at + 1:]]
        if argv[at:at + 2] == ["epic", "progress"]:
            return [*argv[:at], "status", *argv[at + 2:]]
    return argv


def _add_new(sub) -> None:
    sp = add_json(sub.add_parser("new", help="capture a spec into plans/"))
    sp.add_argument("name")
    sp.add_argument("--title")
    sp.add_argument("--verification", choices=list(VERIFICATION_POLICIES),
                    help=f"when the suite runs (default: {DEFAULT_VERIFICATION})")
    sp.add_argument("--subject",
                    help="a key from `azurePlacement.subjects` — applies its parent (where "
                         "the backend has one) and its fixed tags; omit to fall back to "
                         "`defaultSubject`")
    sp.add_argument("--type",
                    help="a key from `workItemTypes` — recorded as `workItemType:` in the "
                         "new spec's frontmatter; omit to resolve one later, at build time")
    sp.add_argument("--tags",
                    help="a comma-separated list — REPLACES the whole list, same as "
                         "`cq specs tags`; the subject's fixed tags are folded in "
                         "automatically and need not be repeated")
    # No `choices=`: argparse would turn a bad value into a usage error with no JSON, the same
    # reason `verification`'s `policy` argument below has none. The command-level refusal
    # carries `sp-bad-complexity` and the declared levels like every other refusal here.
    sp.add_argument("--complexity",
                    help="one of low/medium/high/xhigh — written into the new spec's "
                         "`priority.complexity` record")
    sp.add_argument("--level",
                    help="`epic` declares the new spec an epic (`level: epic`); omit otherwise")
    sp.add_argument("--team", help="a team id of `specs.teams` — recorded as `team:`; omit to "
                                   "inherit the subject's `team`")
    sp.add_argument("--area", help="an area id of `specs.areas` — recorded as `area:`; omit to "
                                   "let the tasks' `files:` infer it")
    sp.add_argument("--card", type=int, metavar="N",
                    help="adopt issue / work item N as this spec's card: its text becomes "
                         "`## Problem` when none is supplied, N becomes the spec's ID and the "
                         "item is rewritten to the thin card (the branch store only)")
    sp.add_argument("--check", action="store_true",
                    help="run the checks of the capture and write nothing")


def _add_contract(sp) -> None:
    sp.add_argument("--contract", choices=list(CONTRACTS),
                    help="with --json, add the contract envelope (schema, version, kind); "
                         "every other key is unchanged")


def _add_scope_filters(sp) -> None:
    """The four scope filters `list` and `next --front` share (spec 752)."""
    sp.add_argument("--team", help="only the specs whose effective team is this team id")
    sp.add_argument("--area", help="only the specs whose effective area is this area id")
    sp.add_argument("--owner", help="only the specs this person owns (id, handle or @me)")
    sp.add_argument("--assignee", help="only the specs assigned to this person (id, handle "
                                       "or @me)")


def _add_read(sub) -> None:
    sp = add_json(sub.add_parser("list", help="the open specs (plans) by folder and derived stage; `--phase all` adds the archive"))
    sp.add_argument("--phase", choices=[*PHASES, "all"],
                    help="cut the listing to one phase (default: plans, the open specs; "
                         "`all` adds the archive)")
    sp.add_argument("--lean", action="store_true",
                    help="use the provider's native index; omit document-derived fields "
                         "(`--json` is lean unless `--full`)")
    sp.add_argument("--full", action="store_true",
                    help="with --json, the complete document-derived shape (stage, tasks)")
    sp.add_argument("--limit", type=_bounded(1, 200), metavar="N",
                    help="page size, 1-200 (default 50 once --offset is given); "
                         "absent, every row is listed")
    sp.add_argument("--offset", type=_bounded(0, 10**9), metavar="N",
                    help="rows to skip")
    _add_scope_filters(sp)
    sp.add_argument("--milestone", help="only its scope")
    sp.add_argument("--project", help="only its scope")
    sp.add_argument("--type", help="only this type")
    sp.add_argument("--unplaced", action="store_true",
                    help="only the open specs with no milestone, project or due, direct or "
                         "inherited")
    sp.add_argument("--no-fetch", action="store_true",
                    help="read the local remote-tracking ref already present and skip the claims "
                         "fetch (`claim` is null); git store only — other backends refuse")
    _add_contract(sp)

    sp = add_json(sub.add_parser("status", help="one spec's sections, stage, tasks, gates — "
                                                "or its composition when it lists member specs"))
    add_spec(sp, False)
    sp.add_argument("--epic", help="force the composition view for a spec ID")
    sp.add_argument("--effort", action="store_true",
                    help="with --epic: the agent and attention totals of its stories (reads the "
                         "whole store)")
    sp.add_argument("--specs", help="comma-separated spec IDs (at most 20): one brief row each — "
                                    "stage, stamped records, ready, task counts — from one read")
    sp.add_argument("--fields", help="comma-separated dotted paths of the payload (stage,"
                                     "tasks.checked): one line of JSON with `id` and only those")
    sp.add_argument("--no-fetch", action="store_true",
                    help="read the local remote-tracking ref already present; never fetch "
                         "(git store only — other backends refuse)")
    _add_contract(sp)

    sp = add_json(sub.add_parser("show", help="granular read: ONE task, the map by default, "
                                              "the document only with --full (section "
                                              "bodies are `section`'s)"))
    add_spec(sp, True)
    sp.add_argument("--task", action="append", metavar="ID",
                    help="one task's line and metadata, by id or index; repeatable")
    sp.add_argument("--full", action="store_true",
                    help="the WHOLE document — never the default, because every caller "
                         "that did not need it pays for it in context on every later turn")


def _add_section_and_fields(sub) -> None:
    sp = add_json(sub.add_parser("section", help="read or write N sections in ONE call"))
    sp.add_argument("spec")
    sp.add_argument("heading", nargs="?",
                    help="one canonical heading, or several comma-separated; returned in "
                         "the order asked. Omit when --moment resolves the list instead")
    sp.add_argument("--moment", choices=["decision", "build", "close"],
                    help="read every canonical section declared this moment, in canonical "
                         "order, instead of an enumerated heading list")
    sp.add_argument("--write", action="store_true",
                    help="replace one or more headings from stdin, creating each in "
                         "canonical position. Several: open the stream on `## <Heading>` "
                         "lines, one per body, and the set must match what was declared "
                         "here; a stream carrying no heading is one raw body under the one "
                         "heading declared. An empty body refuses (sp-write-empty-body) "
                         "unless --clear asks for it")
    sp.add_argument("--clear", action="store_true",
                    help="with --write: let an empty body through, putting the template's "
                         "guidance back under that heading. Without it an empty stdin — a "
                         "tty, a producer that failed upstream of the pipe — exits 2 and "
                         "writes nothing")
    sp.add_argument("--scope", choices=["global", "current"],
                    help="narrow ## Handoff to one block — the evergreen global one, or that "
                         "one plus the ### N. matching the next actionable task's section. "
                         "Reading, it composes with the other headings asked for (--moment "
                         "build included), which come back whole; writing, it replaces just "
                         "that block, leaves every other untouched, and takes ## Handoff alone")
    sp.add_argument("--fold", metavar="STRAY",
                    help="close an sp-stray-heading: demote `## <STRAY>` to `### <STRAY>` so "
                         "it folds into the canonical section that precedes it, text "
                         "preserved. The ONE path that admits a heading outside the thirteen "
                         "— every other way of naming one still exits 2 — and it takes no "
                         "heading, --moment, --write or --scope beside it")

    sp = add_json(sub.add_parser("verification",
                                 help="read or set ONE spec's verification policy"))
    sp.add_argument("spec")
    # No `choices=`: argparse would turn a bad value into a usage error with no JSON, and every
    # caller of this tool is told to branch on the exit code AND the `--json` payload. The
    # check lives in the command, where the refusal carries `sp-bad-verification` and the
    # declared set like every other refusal here.
    sp.add_argument("policy", nargs="?",
                    help="omit to read; one of " + ", ".join(VERIFICATION_POLICIES))

    sp = add_json(sub.add_parser("title",
                                 help="read or repair ONE spec's `title`, quoted when it needs it"))
    sp.add_argument("spec")
    sp.add_argument("title", nargs="?", help="omit to read; the new title to set")

    for field, value_help in (
        ("tags", "omit to read; a comma-separated list to SET (replaces, never appends)"),
        ("assignee", "omit to read; a name or identity to set"),
        ("start", "omit to read; YYYY-MM-DD to set"),
        ("target", "omit to read; YYYY-MM-DD to set"),
        ("end", "omit to read; YYYY-MM-DD to set (the finish the spec declares)"),
    ):
        sp = add_json(sub.add_parser(field, help=f"read or set ONE spec's `{field}` — "
                                                 f"stored, never projected"))
        sp.add_argument("spec")
        sp.add_argument("value", nargs="?", help=value_help)
        sp.set_defaults(field=field)

    sp = add_json(sub.add_parser("level",
                                 help="read ONE spec's level, or declare it an epic"))
    sp.add_argument("spec")
    # No `choices=`, for the same reason `verification` has none: the refusal carries
    # `sp-bad-level` and the declared set.
    sp.add_argument("value", nargs="?", help="omit to read; `epic` declares it")
    sp.add_argument("--clear", action="store_true", help="remove `level:` from the spec")

    # Who answers for a spec and where it sits (spec 752): checked against the directory and
    # the areas, a person stored by id; the effective value is read back with its origin.
    for field, value_help in (
        ("team", "omit to read; a team id of `specs.teams` to set"),
        ("area", "omit to read; an area id of `specs.areas` to set"),
        ("owner", "omit to read; a person (id, handle or @me) to set"),
        ("assignees", "omit to read; a comma-separated list of persons to SET (replaces)"),
    ):
        sp = add_json(sub.add_parser(field, help=f"read or set ONE spec's `{field}` — checked "
                                                 f"against the store's directory and areas"))
        sp.add_argument("spec")
        sp.add_argument("value", nargs="?", help=value_help)
        sp.add_argument("--clear", action="store_true", help=f"remove `{field}:` from the spec")
        if field == "team":
            sp.add_argument("--expect", metavar="TEAM",
                            help="write only if the effective team is still this one (empty: none)")
        if field == "area":
            sp.add_argument("--infer", action="store_true",
                            help="write the area inferred from the tasks' `files:`")
        sp.set_defaults(field=field)

    # The plan of a spec (spec 753): checked against `specs.milestones` (no iterations, 2613).
    for field, value_help in (
        ("milestone", "omit to read; milestone ids of `specs.milestones` to SET the list"),
    ):
        sp = add_json(sub.add_parser(field, help=f"read or set ONE spec's `{field}` — checked "
                                                 f"against the store's {field}s"))
        sp.add_argument("spec")
        sp.add_argument("value", nargs="?", help=value_help)
        sp.add_argument("--add", action="append", metavar="IDS", help="ids to add")
        sp.add_argument("--remove", action="append", metavar="IDS", help="ids to take off")
        sp.add_argument("--clear", action="store_true", help=f"remove `{field}s:`")
        sp.set_defaults(field=field)

    sp = add_json(sub.add_parser("milestone-order", help="order the store's milestones among "
                                                          "themselves, the first one first"))
    sp.add_argument("ids", help="comma-separated milestone ids; the ones left out stay unordered")
    sp.add_argument("--why", help="why this order, kept in the history of each one that moves")
    sp.add_argument("--expect-order", metavar="ID:N,...",
                    help="write only if these are still the places (empty: none is ordered)")

    sp = add_json(sub.add_parser("milestone-set", help="create, edit, deliver or remove one "
                                                        "milestone of the store"))
    sp.add_argument("milestone")
    sp.add_argument("--name")
    sp.add_argument("--due", help="YYYY-MM-DD")
    sp.add_argument("--owner", help="a person id")
    sp.add_argument("--done-when", action="append", metavar="TEXT", help="`[x] `: done")
    sp.add_argument("--delivered", metavar="DAY", help="YYYY-MM-DD")
    sp.add_argument("--motive", help="why it matters")
    sp.add_argument("--text", help="free text")
    sp.add_argument("--why", help="why this change, kept in its history")
    sp.add_argument("--remove", action="store_true")
    sp.add_argument("--expect-due", metavar="DAY",
                    help="write only if this is still the date (empty: it has none)")

    _add_okr_set(sub)
    _add_okr_link(sub)
    _add_project_set(sub)
    _add_place(sub)

    # The class of service and the committed due date (spec 758); the cost of delay is the
    # `costOfDelay` record.
    for verb, key, value_help in (
        ("service", "classOfService", "omit to read; expedite, fixed-date, standard or "
                                      "intangible to set"),
        ("due", "due", "omit to read; a YYYY-MM-DD date to set"),
    ):
        sp = add_json(sub.add_parser(verb, help=f"read or set ONE spec's `{key}` — the class of "
                                                f"service and its due date"))
        sp.add_argument("spec")
        sp.add_argument("value", nargs="?", help=value_help)
        sp.add_argument("--clear", action="store_true", help=f"remove `{key}:` from the spec")
        sp.set_defaults(field=verb)

    sp = add_json(sub.add_parser("effort", help="read or fix ONE spec's agent time and human "
                                                "attention, two fields never added"))
    sp.register("type", int, _digits)     # the MCP still reads `type=int` and publishes integers
    sp.add_argument("spec")
    sp.add_argument("--agent", type=int, help="the agent's minutes, at most 10080 (a week)")
    for part, what in (("decide", "to decide"), ("review", "to review"),
                       ("act", "to act outside the system")):
        sp.add_argument(f"--{part}", type=int,
                        help=f"human minutes {what}: 0, 5, 15, 30, 60, 120")
    sp.add_argument("--why", help="why this value, one line with no e-mail, stored in the spec "
                                  "and public where the store is; an agent's --agent cites a "
                                  "measured spec as #<id> where the history has a base")
    sp.add_argument("--by", choices=["human-in-context"],
                    help="a person said it in the conversation")
    sp.add_argument("--clear", action="store_true", help="withdraw the fixed values")
    sp.add_argument("--expect", metavar="VERSION",
                    help="write only if the fixed values are still the ones that version names")
    sp.add_argument("--only", choices=["agent", "human"], help="withdraw one of the two")

    sp = add_json(sub.add_parser("type", help="read or set ONE spec's `workItemType` — a key of "
                                              "`workItemTypes`"))
    sp.add_argument("spec")
    sp.add_argument("value", nargs="?", help="omit to read; a declared type to set")
    sp.add_argument("--clear", action="store_true", help="remove the type")


def _add_okr_set(sub) -> None:
    sp = add_json(sub.add_parser("okr-set", help="create or edit one objective of the store, "
                                                 "one key result per call"))
    sp.add_argument("okr")
    sp.add_argument("--name")
    sp.add_argument("--start", help="first day of the period, YYYY-MM-DD")
    sp.add_argument("--end", help="last day of the period, YYYY-MM-DD")
    sp.add_argument("--owner", help="a person id")
    sp.add_argument("--state", choices=("active", "closed"))
    sp.add_argument("--text", help="free text")
    sp.add_argument("--kr", metavar="JSON", help="one key result by `id`: kind measure or "
                                                 "participation, name, when, how, unit, "
                                                 "direction, combine, baseline, target")
    sp.add_argument("--why", help="why this change, kept in its history")
    sp.add_argument("--expect", metavar="VERSION",
                    help="write only if `okrs` still answers this `version` (empty: new)")


def _add_okr_link(sub) -> None:
    sp = add_json(sub.add_parser("okr-link", help="record, correct or retire what one spec gave "
                                                  "one key result"))
    sp.add_argument("spec")
    sp.add_argument("okr", help="objective id")
    sp.add_argument("kr", help="key result id")
    sp.add_argument("--status", choices=("planned", "linked", "pending", "valued"),
                    help="default: valued with --value, else pending (measure) or linked; a "
                         "`planned` one is concluded by any call without this flag")
    sp.add_argument("--value", help="the number, in the unit of the key result")
    sp.add_argument("--unit", help="the unit of the value, as the key result declares it")
    sp.add_argument("--basis", choices=("measured", "estimated"))
    sp.add_argument("--evidence", help="the command, report or calculation behind the value")
    sp.add_argument("--why", help="one line: what this spec's share is")
    sp.add_argument("--remove", action="store_true", help="retire the contribution")
    sp.add_argument("--motive", help="why it is corrected or retired, kept in its history")
    sp.add_argument("--expect", metavar="VERSION",
                    help="write only if the contribution still has this `version` (empty: none)")


def _add_okrs(sub) -> None:
    sp = add_json(sub.add_parser("okrs", help="the store's objectives, or one and its key "
                                              "results"))
    sp.add_argument("okr", nargs="?", help="id of one objective")
    _add_contract(sp)


def _add_place(sub) -> None:
    sp = add_json(sub.add_parser("place", help="link several specs to milestones and projects in "
                                               "one commit, all or none"))
    sp.add_argument("--batch", required=True,
                    help='a JSON list of {"spec": id, "milestones": [ids], "project": id}; a row '
                         "takes a milestone, a project or both, and adds to what the spec has")


def _add_project_set(sub) -> None:
    sp = add_json(sub.add_parser("project-set", help="create or edit one project of the store"))
    sp.add_argument("project")
    sp.add_argument("--name")
    sp.add_argument("--goal")
    sp.add_argument("--owner", help="a person id")
    sp.add_argument("--state", choices=("active", "paused", "done"))
    sp.add_argument("--text", help="free text")
    for flag, what in (("--add", "spec ids to link: epics, features or loose specs"),
                       ("--remove", "spec ids to unlink"),
                       ("--add-milestones", "milestone ids to link"),
                       ("--remove-milestones", "milestone ids to unlink")):
        sp.add_argument(flag, action="append", help=what + ", comma-separated")
    sp.add_argument("--why", help="why this change, kept in its history")


def _add_projects(sub) -> None:
    sp = add_json(sub.add_parser("projects", help="the store's projects, or one and its scope"))
    sp.add_argument("project", nargs="?", help="id of one project")
    _add_contract(sp)


def _add_steps(sub) -> None:
    sp = add_json(sub.add_parser("steps", help="the human steps of the store: what waits for a "
                                               "person outside the building, with owner and date"))
    sp.add_argument("step", nargs="?", help="id of one step")
    sp.add_argument("--open", action="store_true", help="only the ones nobody has closed")
    sp.add_argument("--spec", help="only the ones this spec waits for or waited for")
    _add_contract(sp)

    sp = add_json(sub.add_parser("step-set", help="create, confirm, change or close one human step"))
    sp.add_argument("step", help="id of the step (letters, digits, `.`, `_`, `-`)")
    sp.add_argument("--name", help="what has to happen, one line")
    sp.add_argument("--owner", help="the person who answers for it: an id, a handle or @me")
    sp.add_argument("--due", help="the day it is expected, YYYY-MM-DD")
    for flag, what in (("--add", "spec ids that wait for it: they do not start before; an epic or "
                                 "a feature holds its stories"),
                       ("--remove", "spec ids that no longer wait for it"),
                       ("--add-milestones", "milestone ids that wait for it"),
                       ("--remove-milestones", "milestone ids to unlink"),
                       ("--add-projects", "project ids that wait for it"),
                       ("--remove-projects", "project ids to unlink")):
        sp.add_argument(flag, action="append", help=what + ", comma-separated")
    sp.add_argument("--confirm", action="store_true", help="a person takes a proposed step")
    sp.add_argument("--done", metavar="RESULT", help="close it with what came of it, in one line")
    sp.add_argument("--drop", metavar="REASON", help="close it as no longer needed")
    sp.add_argument("--reopen", action="store_true", help="undo the closing")
    sp.add_argument("--by", choices=["human-in-context"],
                    help="an agent writes the person's literal word from this conversation")
    sp.add_argument("--why", help="why this change, kept in its history")


# `notes.SUBJECTS`, restated so parsing a command does not import the notes module (a test holds
# the two equal).
NOTE_SUBJECTS = ("milestone", "dependency", "effort", "risk", "question", "decision")


def _add_notes(sub) -> None:
    sp = add_json(sub.add_parser("note", help="write one note on a spec, a milestone or a project, "
                                              "or reply to one; public where the store is"))
    target = sp.add_argument("target", help="a spec id, a milestone id or a project id; "
                                            "`milestone:` or `project:` before it when an id "
                                            "serves both")
    target.spec_id = True       # the catalog publishes it as string or integer
    sp.add_argument("text", help="one short text, at most 600 characters, with no e-mail")
    sp.add_argument("--subject", required=True, choices=list(NOTE_SUBJECTS))
    sp.add_argument("--refs", action="append", help="item ids the note cites, comma-separated")
    sp.add_argument("--reply", metavar="ID", help="the note this one replies to, same target")
    sp.add_argument("--by", choices=["human-in-context"],
                    help="with --reply: an agent writes the person's literal answer from this "
                         "conversation, which closes the question")

    sp = add_json(sub.add_parser("notes", help="the notes of the store, filtered; reading marks "
                                               "nothing"))
    sp.add_argument("--unread", action="store_true", help="only the ones the current person has "
                                                          "not marked read")
    sp.add_argument("--open", action="store_true", help="only the questions and decisions "
                                                        "still waiting for a person's answer")
    sp.add_argument("--since", help="`7d`, `2w`, YYYY-MM-DD or an ISO timestamp")
    sp.add_argument("--subject", choices=list(NOTE_SUBJECTS))
    sp.add_argument("--author", help="a person id, handle or @me")
    sp.add_argument("--spec", help="only the notes on this spec")
    sp.add_argument("--milestone", help="only the notes on this milestone")
    sp.add_argument("--project", help="only the notes on this project")
    _add_contract(sp)

    sp = add_json(sub.add_parser("note-read", help="mark notes read for the current person"))
    sp.add_argument("ids", nargs="+", help="note ids, the ones that were shown")


def _add_record_promote_task(sub) -> None:
    sp = add_json(sub.add_parser("record", help="read or merge ONE frontmatter record"))
    sp.add_argument("spec")
    sp.add_argument("name", help="one of the declared records")
    sp.add_argument("--set", action="append", metavar="FIELD=VALUE",
                    help="merge one field; repeatable. Fields not named survive, so a "
                         "re-stamp never drops what an earlier pass wrote")
    sp.add_argument("--supersede", metavar="REASON",
                    help="branch only: move a recorded `work` to a rebuilt branch (with --set "
                         "work=<new>), keeping the previous head in `supersedes` and REASON in "
                         "`reason`")
    sp.add_argument("--expect", metavar="VERSION",
                    help="approved only: stamp only if the title and sections still have this "
                         "version")

    sp = add_json(sub.add_parser("promote", help="the gated close-out: plans/ → archive/"))
    sp.add_argument("spec")
    sp.add_argument("--to", choices=list(PHASES), help="force the destination phase")
    sp.add_argument("--outcome", choices=list(OUTCOMES),
                    help="the archive hop (default: done), or alone on an archived "
                         "spec that has none")
    sp.add_argument("--force", action="store_true",
                    help="archive as done despite open tasks, or despite a merge record or "
                         "a merged PR the git does not back")
    sp.add_argument("--dry-run", action="store_true", dest="dry_run")

    sp = add_json(sub.add_parser("reconcile", help="archive each merged spec that passes the `promote` checks; "
                                            "the others stay, with the reason (--write applies)"))
    sp.add_argument("--write", action="store_true")
    sp.add_argument("--remote", default="origin")

    sp = add_json(sub.add_parser("task", help="check, reopen or block a checkbox"))
    add_spec(sp, True)
    sp.add_argument("--check")
    sp.add_argument("--uncheck")
    sp.add_argument("--block", help="mark TASK blocked (requires --reason)")
    sp.add_argument("--descope", help="close TASK as deliberately out of scope (requires --reason)")
    sp.add_argument("--add-files", dest="add_files",
                    help="add the --file paths to the `files:` of the open TASK (requires --reason)")
    sp.add_argument("--file", action="append", help="one path to add (with --add-files)")
    sp.add_argument("--reason", help="why the task is blocked, reopened, descoped or given more "
                                      "files — written into the spec, so with no e-mail")
    sp.add_argument("--replaced-by", dest="replaced_by",
                    help="with --descope: the task that delivers the work instead — writes "
                         "`(dropped → <id>)` so the verifier owes the descoped task no sha")
    sp.add_argument("--subject", help="the subject of the commit that implements the task, "
                                      "recorded as a `subject:` metadata line "
                                      "(goes with --check)")
    sp.add_argument("--commit", help="the sha of the commit that implements the task, "
                                     "recorded as a `commit:` metadata line — call it AFTER "
                                     "the commit exists (goes with --check; additive to "
                                     "--subject, not a replacement for it)")


def _add_next_and_epic(sub) -> None:
    sp = add_json(sub.add_parser("next", help="THE single next action, or --front for the "
                                              "ranked candidate list"))
    add_spec(sp, False, "one spec's next action")
    sp.add_argument("--table", action="store_true",
                    help="with --front: the ranked table `spec-driven.md` §The spec table "
                         "declares, instead of one line per spec. Refuses with --json")
    sp.add_argument("--columns",
                    help="with --table: a comma-separated subset to print. Columns are "
                         "omitted, never reordered (default: all)")
    sp.add_argument("--order", choices=["rank", "priority"], default="rank",
                    help="with --front: `rank` is the four-factor ordering (executing, "
                         "closest to done, priority, age); `priority` is the human's "
                         "ranking alone")
    sp.add_argument("--front", action="store_true",
                    help="rank every active spec: executing, closest to done, priority, age")
    _add_scope_filters(sp)
    sp.add_argument("--include-claimed", action="store_true",
                    help="with --front: also list specs another machine holds a live lease on "
                         "(left out by default)")
    sp.add_argument("--epic", help="a spec ID: its member specs ready to run now — "
                                   "dependencies done, approved or ready, not blocked; a "
                                   "declared epic answers its approved stories in rank order")
    sp.add_argument("--milestone", help="a milestone ID: what is left for its date, "
                                        "dependencies first")
    sp.add_argument("--limit", type=int, help="with --epic/--milestone: at most N ready specs")
    sp.add_argument("--offset", type=_bounded(0, 10**9), metavar="N",
                    help="with --epic/--milestone: ready specs to skip")
    sp.add_argument("--autonomous", action="store_true",
                    help="with --epic/--milestone: also list the specs below approved, those "
                         "below the ready gate as needsDevelop")

    sp = sub.add_parser("epic", help="the historical alias of `link add`")
    esub = sp.add_subparsers(dest="epic_cmd")
    ep = add_json(esub.add_parser("add", help="list a spec as a member of another "
                                              "(alias of `link add`)"))
    ep.add_argument("epic", help="the composite spec ID")
    ep.add_argument("spec", help="the member spec ID")
    ep.add_argument("--after", help="comma-separated item labels this one waits for")
    ep.add_argument("--group", help="the `### N.` group (wave) to list it under; "
                                    "created when new")
    ep.add_argument("--label", help="the item label (default: the next S<n>)")
    ep.add_argument("--move", action="store_true",
                    help="accepted as a no-op: a spec may belong to several composites")

    sp = sub.add_parser("link", help="composition: list a spec as a member, or remove it")
    lsub = sp.add_subparsers(dest="link_cmd")
    lp = add_json(lsub.add_parser("add", help="list a spec as a member of another"))
    lp.add_argument("epic", help="the composite spec ID")
    lp.add_argument("spec", nargs="?", help="the member spec ID (omitted with --batch)")
    lp.add_argument("--batch", action="store_true",
                    help="read the members from stdin — a JSON list of {spec, group?, after?, "
                         "label?} — and write them in one atomic write; `after` may name a "
                         "member spec id of the list")
    lp.add_argument("--after", help="comma-separated item labels this one waits for")
    lp.add_argument("--group", help="the `### N.` group (wave) to list it under; "
                                    "created when new")
    lp.add_argument("--label", help="the item label (default: the next S<n>)")
    lp.add_argument("--move", action="store_true",
                    help="accepted as a no-op: a spec may belong to several composites")
    lp = add_json(lsub.add_parser("remove", help="take a spec out of a composite"))
    lp.add_argument("epic", help="the composite spec ID")
    lp.add_argument("spec", help="the member spec ID")


def _add_inspection(sub) -> None:
    sp = add_json(sub.add_parser("estimate", help="estimated declared build reading by task section"))
    add_spec(sp, True)
    sp.add_argument("--worker-budget", type=int, default=None,
                    help="positive size estimate in tokens (default: shared.contextBudgets.worker, else 200000); not a stop limit and not a model limit")
    sp.add_argument("--task", help="project ONE task's executor context and judge the small-tier "
                                   "conditions (ADR 0014) instead of the section reading")

    sp = add_json(sub.add_parser("agent-time", help="measure the agent's active build time from this "
                                                    "machine's sessions"))
    add_spec(sp, False)
    sp.add_argument("--all", action="store_true", help="every concluded spec")
    sp.add_argument("--write", action="store_true", help="stamp `agentTime` (default: report only)")
    sp.add_argument("--replace", action="store_true",
                    help="lower or drop this machine's stored sessions; rewrite a record with no "
                         "per-session detail when this machine reproduces its numbers")
    sp.add_argument("--overwrite", action="append", metavar="ID[,ID]",
                    help="discard the stored numbers of these specs' records with no per-session detail")
    sp.add_argument("--opencode-db", help="the OpenCode database (default: the client's own)")

    sp = add_json(sub.add_parser("test-cost", help="the test-cost gate before a release: run the "
                                                   "declared estimator or actual-cost reader, or "
                                                   "check coverage; writes nothing"))
    add_spec(sp, True)
    mode = sp.add_mutually_exclusive_group(required=True)
    mode.add_argument("--estimate", action="store_true",
                      help="estimate the list and answer pass, stop or unknown against the "
                           "threshold")
    mode.add_argument("--actual", action="store_true",
                      help="read the actual cost of the run named by --run")
    mode.add_argument("--check", action="store_true",
                      help="list the original tests of --specs the test-cost.json artifact "
                           "neither covers nor cuts")
    sp.add_argument("--tests", metavar="FILE",
                    help="the test list, one path per line (default: the spec's test index)")
    sp.add_argument("--run", metavar="REF", help="with --actual: the execution to read")
    sp.add_argument("--specs", action="append", metavar="IDS",
                    help="with --check: the specs whose indexes are the originals (comma-"
                         "separated or repeated)")

    sp = add_json(sub.add_parser("scrub", help="list the specs the leak gate flags; --apply "
                                               "normalizes their paths only"))
    sp.add_argument("--apply", action="store_true",
                    help="write the path normalization (never a denylist or generic hit)")

    sp = add_json(sub.add_parser("parallel", help="prove a [P] group's files: are disjoint"))
    add_spec(sp, True)

    sp = add_json(sub.add_parser("find", help="resolve a branch, a commit, or a PR back to "
                                              "the spec that owns it"))
    sp.add_argument("--branch", help="an exact `branch.work` value")
    sp.add_argument("--commit", help="a commit sha, matched against each task's recorded "
                                     "`commit:`, the branch that brought it, then `subject:`")
    sp.add_argument("--pr", help="a PR number or URL, matched against `pr`/`merge.pr`")

    sp = add_json(sub.add_parser("push", help="send the git store's pending local writes in "
                                              "one push; the store branch keeps one commit"))
    sp.add_argument("--drop", action="append", type=int, metavar="ID",
                    help="discard this spec's pending local writes, the unsent notes on it "
                         "included, before the push (repeatable)")

    sp = add_json(sub.add_parser("artifact", help="the text a spec carries beside its document, "
                                                 "on the store branch: list, read, write or rm"))
    asub = sp.add_subparsers(dest="artifact_cmd", metavar="VERB")
    pad = add_json(asub.add_parser("list", help="the artifacts of `--spec`, or the standalone "
                                                 "ones when it is omitted"))
    add_spec(pad, False)
    pad = add_json(asub.add_parser("read", help="print one artifact, or write it with --out"))
    add_spec(pad, False)
    pad.add_argument("--name", required=True)
    pad.add_argument("--out", help="write the text to this file instead of stdout")
    pad = add_json(asub.add_parser("write", help="store one artifact from stdin or --from"))
    add_spec(pad, False)
    pad.add_argument("--name", required=True)
    pad.add_argument("--from", dest="from_path", metavar="PATH",
                     help="read the text from this file; `-`, the default, is stdin")
    pad = add_json(asub.add_parser("rm", help="remove one artifact"))
    add_spec(pad, False)
    pad.add_argument("--name", required=True)

    add_delegate_parser(sub, add_json)
    add_handoff_parser(sub, add_json)

    sp = add_json(sub.add_parser("discover", help="append a line to ## Discoveries"))
    sp.add_argument("spec")
    sp.add_argument("text", help="one line with no e-mail")

    sp = add_json(sub.add_parser("validate", help="the canonical set, the gates, the sp-* codes"))
    add_spec(sp, False, "one spec ID (default: the open specs)")
    sp.add_argument("--phase", choices=[*PHASES, "all"],
                    help="cut the sweep to one phase (default: plans, the open specs, or "
                         "every phase with --spec; `all` adds the archive)")
    sp.add_argument("--by-code", action="store_true", dest="by_code",
                    help="one line per (code, severity) with the count and the specs, "
                         "not one per finding")
    sp.add_argument("--full", action="store_true", dest="full",
                    help="every finding of the whole store (default without --spec: "
                         "the summary by code)")
    sp.add_argument("--with-specs", action="store_true", dest="with_specs",
                    help="the summary lists the affected specs per code in the JSON")

    sp = add_json(sub.add_parser("config", help="the workspace's declared parameters, as data"))
    sp.add_argument("--fields", action="extend", type=comma_list,
                    help="only these dotted paths, comma-separated")

    sp = add_json(sub.add_parser("people", help="the store's directory of people (`specs.people`)"))
    sp.add_argument("--role", help="only the people holding this role")
    sp.add_argument("--team", help="only the members of this team id")
    _add_contract(sp)
    _add_contract(add_json(sub.add_parser("teams", help="the store's teams (`specs.teams`)")))
    _add_contract(add_json(sub.add_parser("whoami", help="the directory's person this git "
                                                         "identity (or QUENCHING_ACTOR) names")))
    sp = add_json(sub.add_parser("roles", help="the role policy over the write verbs and what "
                                                "the current actor may do"))
    sp.add_argument("action", nargs="?", help="only this action")
    _add_contract(sp)
    sp = add_json(sub.add_parser("areas", help="the monorepo's areas (`specs.areas`) and their "
                                                "owning team"))
    sp.add_argument("--path", help="only the area(s) owning this repository-relative path")
    _add_contract(sp)
    sp = add_json(sub.add_parser("milestones", help="the store's milestones (`specs.milestones`) "
                                                     "with their state, or one and its specs"))
    sp.add_argument("milestone", nargs="?", help="id: its scope and what is missing")
    sp.add_argument("--team", help="only the milestones of this team id")
    _add_contract(sp)
    _add_okrs(sub)
    _add_projects(sub)
    _add_steps(sub)
    _add_notes(sub)
    sp = add_json(sub.add_parser("waiting", help="what waits for each person (approval, blocked "
                                                 "task, open question or decision) and its "
                                                 "attention minutes"))
    sp.add_argument("--person", help="a person id, handle or @me")
    sp.add_argument("--versions", action="store_true",
                    help="each approval also answers the version of its title and sections")

    sp = add_json(sub.add_parser("rank", help="the open front in class-of-service order, with "
                                              "the WSJF drafted from the cost of delay"))
    for flag, flag_help in (("--team", "only the specs of this team id"),
                            ("--area", "only the specs of this area id"),
                            ("--owner", "only the specs this person owns (id, handle or @me)"),
                            ("--assignee", "only the specs assigned to this person"),
                            ("--milestone", "only its scope"),
                            ("--project", "only its scope"),
                            ("--type", "only this type"),
                            ("--service", "only the specs of this class of service")):
        sp.add_argument(flag, help=flag_help)
    sp.add_argument("--limit", type=int, metavar="N", help="keep the top N ranked rows")
    _add_contract(sp)

    sp = add_json(sub.add_parser("flow", help="throughput, the SLE (cycle-time percentiles) and "
                                              "the open specs aged against it (spec 754)"))
    sp.add_argument("--team", help="only the history and specs of this effective team id")
    sp.add_argument("--area", help="only the history and specs of this effective area id")
    _add_contract(sp)

    sp = add_json(sub.add_parser("forecast", help="Monte Carlo over the store's throughput: when "
                                                  "N items, an epic, milestone or project are done, "
                                                  "how many by a date, the dues at risk, or what a "
                                                  "change would do"))
    sp.add_argument("--items", type=int, help="when will N items be done")
    sp.add_argument("--epic", help="when will this epic's open members be done")
    sp.add_argument("--milestone", help="its missing stories")
    sp.add_argument("--project", help="its missing stories")
    sp.add_argument("--by", help="how many items by this YYYY-MM-DD day")
    sp.add_argument("--dues", action="store_true",
                    help="each open spec with a due, forecast at its place in the rank queue")
    sp.add_argument("--what-if", action="append", metavar="ITEM",
                    help="each milestone before and after a change, nothing written: order=A,B, "
                         "due:M=D, add:M=N or new=N@D; repeatable")
    sp.add_argument("--due", help="compare against this YYYY-MM-DD due")
    sp.add_argument("--team", help="only the history and items of this effective team id")
    sp.add_argument("--area", help="only the history and items of this effective area id")
    sp.add_argument("--seed", type=int, help="a fixed seed: the same draw on every run")
    sp.add_argument("--trials", type=int, help="simulated runs (default specs.flow.trials)")
    _add_contract(sp)

    sp = add_json(sub.add_parser("activity", help="the management activity feed the store "
                                                   "records (`specs/events/`), read only"))
    sp.add_argument("--since", default="7d",
                    help="`7d`, `2w`, `YYYY-MM-DD` or an ISO timestamp (default: 7d)")
    sp.add_argument("--until", help="the same forms; a day is inclusive")
    add_spec(sp, False, "only this spec's events")
    sp.add_argument("--actor", help="only this person's events (id, handle or @me)")
    sp.add_argument("--team", help="events of a spec declaring this team, or by one of its members")
    sp.add_argument("--area", help="events of a spec declaring this area")
    sp.add_argument("--kind", help="only this event kind (create, section, record, field, "
                                   "link, archive, restore, remove)")
    sp.add_argument("--limit", type=int, default=100,
                    help="keep only the newest N events (default: 100); `omitted` counts the "
                         "older ones left out and `hint` says how to read them")
    _add_contract(sp)

    sp = add_json(sub.add_parser("context", help="the chat context: actor, teams, top "
                                                  "demand, risks and activity, in one bounded "
                                                  "read"))
    sp.add_argument("--team", help="only this effective team")
    sp.add_argument("--area", help="only this effective area")
    sp.add_argument("--person", help="only what this person owns or is assigned (id, handle "
                                     "or @me)")
    sp.add_argument("--budget", type=int, help="the size ceiling in tokens (default 2000)")
    sp.add_argument("--seed", type=int, help="a fixed Monte Carlo seed")
    sp.add_argument("--trials", type=int, help="simulated runs (default specs.flow.trials)")
    _add_contract(sp)

    sp = add_json(sub.add_parser("release", help="bump the plugin's version-carrying "
                                                  "artifacts and tag the commit — the plugin's "
                                                  "own repository only"))
    sp.add_argument("new_version", metavar="version", help="the new version, X.Y.Z")

    add_json(sub.add_parser("doctor", help="workspace shape; remedies declared"))


def _add_migrate_export_serve(sub) -> None:
    sp = add_json(sub.add_parser("migrate", help="move the specs of a tracker backend onto the "
                                                 "`quenching` branch (`--to git`), or the git "
                                                 "store onto Azure Boards (`--to azure`) or "
                                                 "GitHub Issues (`--to github`); dry run "
                                                 "unless --write"))
    sp.add_argument("--to", choices=["git", "azure", "github"], help="the destination store")
    sp.add_argument("--write", action="store_true",
                    help="commit the batch to the branch, or create the work items "
                         "(default: report only)")
    sp.add_argument("--thin-open-cards", action="store_true", dest="thin_open_cards",
                    help="with --write: rewrite every OPEN source issue / work item to the "
                         "thin card; closed ones are never touched")
    sp.add_argument("--accept-loss", action="store_true", dest="accept_loss",
                    help="write although something is not carried: what a tracker cannot hold "
                         "(notes, artifacts, activity), or a value the branch holds differently")
    sp.add_argument("--dry-run", action="store_true", dest="dry_run", help=argparse.SUPPRESS)

    sp = add_json(sub.add_parser("export", help="dump the canonical markdown to disk — "
                                                "write-only, nothing reads it back"))
    grp = sp.add_mutually_exclusive_group(required=True)
    grp.add_argument("--spec", help="one spec ID")
    grp.add_argument("--all", action="store_true", help="every spec")
    sp.add_argument("--out", default="specs-export",
                    help="destination directory (default: ./specs-export)")

    sub.add_parser("mcp", help="the MCP server over stdio — a second port of this same "
                               "core: six read tools, seven write tools, human "
                               "confirmation on the gated moves, and read-only "
                               "resources (config, standards, glossary)")

    sp = sub.add_parser("sync", help="the local Azure Boards cache: status, reconcile, apply a "
                                     "service-hook event, or serve the loopback receiver")
    ssub = sp.add_subparsers(dest="sync_cmd")
    add_json(ssub.add_parser("status", help="the cache's path, items, stale count, last reconciliation"))
    add_json(ssub.add_parser("reconcile", help="compare every id and revision with Azure; "
                                               "refetch what changed"))
    add_json(ssub.add_parser("apply", help="record ONE service-hook event read from stdin"))
    sv = add_json(ssub.add_parser("serve", help="the service-hook receiver, loopback only; the "
                                                "secret comes from QUENCHING_SYNC_HOOK_SECRET"))
    sv.add_argument("--port", type=int, default=0, help="port (default: a free one)")
    sv.add_argument("--host", default="127.0.0.1", help="loopback address only")

    sp = add_json(sub.add_parser("serve", help="an alias of `cq portal serve`: the project portal "
                                                "over the same backend, loopback only"))
    sp.add_argument("--port", type=int, default=0, help="port (default: a free one)")
    sp.add_argument("--host", default="127.0.0.1", help="loopback address only")
    sp.add_argument("--read-only", action="store_true", dest="read_only",
                    help="disable every write route on the server")
    sp.add_argument("--open", action="store_true", help="open the URL in the browser")


def _claim_parser(sub, add_json) -> None:
    sp = sub.add_parser("claim", help="a build's reservation of a spec on the origin "
                                      "(refs/quenching/claims/<id>, compare-and-swap)")
    csub = sp.add_subparsers(dest="claim_action", required=True)
    for action, text in (("acquire", "reserve the spec; a live lease of another machine is exit 1"),
                         ("renew", "push the expiry forward; only the holder's machine"),
                         ("release", "delete the lease; only the holder's machine"),
                         ("take", "replace a live lease of another machine (a human's call)"),
                         ("list", "every lease, with live, mine, expired and terminal")):
        cp = add_json(csub.add_parser(action, help=text))
        if action != "list":
            cp.add_argument("claim_id", metavar="ID", help="the spec id")
        cp.add_argument("--remote", default="origin")
        cp.add_argument("--session", help="the session id (default: the client's $…SESSION_ID)")
        if action in ("acquire", "take", "renew"):
            cp.add_argument("--label", help="an optional label the user declares; never inferred")


@functools.cache
def build_parser() -> tuple[argparse.ArgumentParser, argparse._SubParsersAction]:
    """The whole verb tree, built once per process and shared by every call: parsing never
    changes it, and a caller must not either. Building it costs tens of milliseconds, which the
    MCP server paid twice on every call."""
    p = CQArgumentParser(prog="cq specs",
                         description="deterministic trail for the specs front")
    p.add_argument("--root", help="the repository directory (default: current repository)")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    sub = p.add_subparsers(dest="cmd")

    sp = add_json(sub.add_parser("depends", help="read or edit ONE spec's dependencies"))
    add_spec(sp, True)
    sp.add_argument("--add", help="comma-separated dependency ids to add")
    sp.add_argument("--remove", help="comma-separated dependency ids to remove")

    sp = add_json(sub.add_parser("schedule", help="derive dates and the critical path"))
    add_spec(sp, False)
    sp.add_argument("--all", action="store_true",
                    help="schedule every spec in the store, archived and edge-less included "
                         "(default: the open specs with an edge and their transitive "
                         "dependencies); refuses with --spec")

    _add_new(sub)
    _add_read(sub)
    _add_section_and_fields(sub)
    _add_record_promote_task(sub)
    _add_next_and_epic(sub)
    _add_inspection(sub)
    _add_migrate_export_serve(sub)
    _claim_parser(sub, add_json)
    # The role override (spec 756): every verb the role policy guards carries it.
    for verb in roles.OVERRIDE_VERBS:
        sub.choices[verb].add_argument(
            "--as-role", dest="as_role", metavar="ROLE",
            help=f"role to act as ({', '.join(ROLES)}); needs --reason")
        sub.choices[verb].add_argument(
            "--reason", help="why, one line")
    for verb in ("status", "show", "section"):
        sub.choices[verb].add_argument(
            "--root", metavar="PATH", default=argparse.SUPPRESS,
            help="read this repository instead of the one the shell starts in; wins over "
                 "the global --root (a flag after the verb matches the verb's grants)")
    return p, sub


class _LazyDispatch(dict):
    """`DISPATCH`, with each value a `"module:function"` string resolved on first use.

    A pillar that imports every subcommand at the top pays for all of them on every call (the
    portal's `http.server` stack, the migrate and sync backends). Keys, `in`, `len` and iteration
    cost nothing; a lookup, `items()` or `values()` imports only the module asked for."""

    def __getitem__(self, verb):
        target = dict.__getitem__(self, verb)
        if isinstance(target, str):
            module, _, name = target.partition(":")
            target = getattr(importlib.import_module(module), name)
            dict.__setitem__(self, verb, target)
        return target

    def get(self, verb, default=None):
        return self[verb] if verb in self else default

    def items(self):
        return [(verb, self[verb]) for verb in self]

    def values(self):
        return [self[verb] for verb in self]


DISPATCH: dict = _LazyDispatch({
    "depends": "quenching.specs.commands.deps:cmd_depends",
    "schedule": "quenching.specs.commands.deps:cmd_schedule",
    "estimate": "quenching.specs.commands.estimate:cmd_estimate",
    "test-cost": "quenching.specs.commands.testcost:cmd_test_cost",
    "agent-time": "quenching.specs.commands.agent_time:cmd_agent_time",
    "scrub": "quenching.specs.commands.scrub:cmd_scrub",
    "new": "quenching.specs.commands.create:cmd_new",
    "list": "quenching.specs.commands.read:cmd_list",
    "status": "quenching.specs.commands.read:cmd_status",
    "show": "quenching.specs.commands.granular:cmd_show",
    "section": "quenching.specs.commands.granular:cmd_section",
    "verification": "quenching.specs.commands.fields:cmd_verification",
    "level": "quenching.specs.commands.fields:cmd_level",
    "title": "quenching.specs.commands.fields:cmd_title",
    "tags": "quenching.specs.commands.fields:cmd_field",
    "assignee": "quenching.specs.commands.fields:cmd_field",
    "team": "quenching.specs.commands.scope:cmd_scope_field",
    "area": "quenching.specs.commands.scope:cmd_scope_field",
    "owner": "quenching.specs.commands.scope:cmd_scope_field",
    "assignees": "quenching.specs.commands.scope:cmd_scope_field",
    "milestone": "quenching.specs.commands.plan:cmd_plan_field",
    "service": "quenching.specs.commands.service:cmd_service_field",
    "due": "quenching.specs.commands.service:cmd_service_field",
    "effort": "quenching.specs.commands.effort:cmd_effort",
    "type": "quenching.specs.commands.fields:cmd_type",
    "start": "quenching.specs.commands.fields:cmd_field",
    "target": "quenching.specs.commands.fields:cmd_field",
    "end": "quenching.specs.commands.fields:cmd_field",
    "record": "quenching.specs.commands.fields:cmd_record",
    "promote": "quenching.specs.commands.promote:cmd_promote",
    "reconcile": "quenching.specs.commands.reconcile:cmd_reconcile",
    "task": "quenching.specs.commands.task:cmd_task",
    "next": "quenching.specs.commands.next:cmd_next",
    "parallel": "quenching.specs.commands.parallel:cmd_parallel",
    "find": "quenching.specs.commands.find:cmd_find",
    "discover": "quenching.specs.commands.task:cmd_discover",
    "push": "quenching.specs.commands.push:cmd_push",
    "artifact": "quenching.specs.commands.artifacts:cmd_artifact",
    "handoff": "quenching.specs.commands.handoff:cmd_handoff",
    "delegate": "quenching.specs.commands.delegate:cmd_delegate",
    "epic": "quenching.specs.commands.epic:cmd_epic",
    "link": "quenching.specs.commands.epic:cmd_epic",
    "validate": "quenching.specs.commands.validate:cmd_validate",
    "config": "quenching.specs.commands.doctor:cmd_config",
    "people": "quenching.specs.commands.people:cmd_people",
    "teams": "quenching.specs.commands.people:cmd_teams",
    "whoami": "quenching.specs.commands.people:cmd_whoami",
    "roles": "quenching.specs.commands.roles:cmd_roles",
    "areas": "quenching.specs.commands.scope:cmd_areas",
    "milestone-order": "quenching.specs.commands.plan:cmd_milestone_order",
    "milestones": "quenching.specs.commands.plan:cmd_milestones",
    "milestone-set": "quenching.specs.commands.plan:cmd_milestone_set",
    "okrs": "quenching.specs.commands.okrs:cmd_okrs",
    "okr-set": "quenching.specs.commands.okrs:cmd_okr_set",
    "okr-link": "quenching.specs.commands.okrs:cmd_okr_link",
    "projects": "quenching.specs.commands.projects:cmd_projects",
    "project-set": "quenching.specs.commands.projects:cmd_project_set",
    "steps": "quenching.specs.commands.steps:cmd_steps",
    "step-set": "quenching.specs.commands.steps:cmd_step_set",
    "place": "quenching.specs.commands.plan:cmd_place",
    "rank": "quenching.specs.commands.service:cmd_rank",
    "waiting": "quenching.specs.commands.effort:cmd_waiting",
    "activity": "quenching.specs.commands.activity:cmd_activity",
    "note": "quenching.specs.commands.notes:cmd_note",
    "notes": "quenching.specs.commands.notes:cmd_notes",
    "note-read": "quenching.specs.commands.notes:cmd_note_read",
    "flow": "quenching.specs.commands.forecast:cmd_flow",
    "forecast": "quenching.specs.commands.forecast:cmd_forecast",
    "context": "quenching.specs.commands.context:cmd_context",
    "release": "quenching.specs.commands.release:cmd_release",
    "doctor": "quenching.specs.commands.doctor:cmd_doctor",
    "migrate": "quenching.specs.commands.migrate:cmd_migrate",
    "export": "quenching.specs.commands.read:cmd_export",
    "serve": "quenching.specs.commands.serve:cmd_serve",
    "mcp": "quenching.specs.mcp:cmd_mcp",
    "sync": "quenching.specs.commands.sync:cmd_sync",
    "claim": "quenching.specs.commands.claim:cmd_claim",
})


def _force_utf8_output() -> None:
    """Spec files are prose — em-dashes, arrows, accented words — and a Windows console
    defaults to cp1252, where printing one raises UnicodeEncodeError AFTER the write
    already landed. That turns a successful `task --check` into a traceback and a nonzero
    exit, which the exit-code contract (0 ok / 1 findings / 2 refusal) reads as a finding.
    Encode output as UTF-8 and never let a glyph decide the exit code."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


@functools.lru_cache(maxsize=1)
def _parser() -> tuple[argparse.ArgumentParser, argparse._SubParsersAction]:
    """The parser `main` reads every argv with: parsing leaves it as it was, and a server that runs
    many verbs in one process (the portal, the MCP) builds it once."""
    return build_parser()


def main(argv: list[str]) -> int:
    _force_utf8_output()
    parser, sub = _parser()
    argv = _read_aliases(argv, parser)
    argv = _second_positional(_record_pairs(argv, parser), parser)
    args = parser.parse_args(fold_option(argv, parser, _id_first(sub), "--spec", r"\d+"))
    if args.version:
        print(f"cq specs {VERSION}")
        return OK
    if not getattr(args, "cmd", None):
        return refuse({"code": "sp-no-command", "message":
                        "choose a specs command"}, False)
    if not hasattr(args, "json"):
        args.json = False
    if hasattr(args, "spec_id"):
        pos = args.spec_id
        if pos and args.spec and str(pos) != str(args.spec):
            parser.error(f"{args.cmd}: the id was given twice and differs "
                         f"(positional {pos}, --spec {args.spec})")
        args.spec = args.spec or pos
        if getattr(args, "id_required", False) and not args.spec:
            parser.error(f"{args.cmd}: the spec id is required: pass <id> or --spec <id>")
    if getattr(args, "no_fetch", False):
        os.environ["QUENCHING_SPECS_NO_FETCH"] = "1"        # before the config load shares the backend
    root = find_repo_root(os.path.abspath(args.root or os.getcwd()))
    # One command, one resolution — held by the emitter's lifetime. It is built here, handed to
    # the verb, and dropped when the call returns, so a process that dispatches more than once
    # cannot let one command's receipt ride out on the next one's payload.
    out = Emitter()
    overridden = False
    # the MCP server speaks on stdout for as long as it runs: nothing is held back from it
    limit = contextlib.nullcontext()
    if args.cmd == "new":
        # One limit on the whole creation, from the role check's read of the store on.
        from quenching.common.git import deadline
        from quenching.specs.backends.git import CREATE_DEADLINE_S
        limit = deadline(CREATE_DEADLINE_S)
    with limit, said_store_read(root, args.json and args.cmd != "mcp"):
        try:
            # THE ONE ROLE CHECK (spec 756): every guarded write passes here, the MCP's included.
            warning, refusal = roles.guard(args.cmd, args, root)
            if refusal:
                return out.emit_err(args.json, refusal)
            out.roles = warning
            if warning and warning["why"] == "override":
                from quenching.specs import activity
                activity.set_override({"role": warning["role"], "reason": warning["reason"]})
                overridden = True
            return DISPATCH[args.cmd](args, root, out)
        except BackendRefusal as e:
            # THE ONE PLACE A TRANSPORT FAILURE BECOMES AN EXIT CODE. An external backend can
            # fail in the middle of a primitive that has no error channel, and the contract is
            # a legible refusal and never a traceback — so the failure is raised where it
            # happens, carrying the message already built, and converted exactly once here.
            return out.emit_err(args.json, e.err)
        except DenylistRefused as e:
            return out.emit_err(args.json, e.err)
        except UnclosedFence as e:
            return out.emit_err(args.json, {"ok": False, "code": "sp-unclosed-fence", "exit": 2,
                                            "key": e.key, "message": str(e)})
        except RecordNotReadBack as e:
            return out.emit_err(args.json, {"ok": False, "code": "sp-record-not-read-back", "exit": 2,
                                            "key": e.key, "message": str(e)})
        finally:
            if overridden:
                from quenching.specs import activity
                activity.set_override(None)
