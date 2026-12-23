"""The one exit-code contract, and the four doors a run leaves by.

    0  ok        the verb answered
    1  findings  the verb answered, and what it found fails the gate
    2  refusal   the verb did not answer, and says why
    3  usage     the invocation could not be parsed

Before this module the contract was declared in three docstrings and implemented in none: only
the pre-refactor session script named the three steps as constants, the pre-refactor OKF
validator script had no refusal step at all (not one `return 2` in 1,372 lines), and the three
scripts disagreed on the trivial case of being run with no subcommand — 1, 2 and 0 respectively,
from the same contract. Naming the steps here
is what turns the contract into something a caller can branch on, which is what every command
body already assumes it is doing.

A REFUSAL IS NOT A FINDING. The distinction is the whole reason the ladder has three steps rather
than two: `1` says the verb looked and did not like what it saw, `2` says the verb declined to
look. A conductor that cannot tell them apart retries the one case that will never succeed.

Finding codes are stable machine keys in the form `<prefix>-<name>`. The prefix identifies the
owning pillar or adapter (`sp`, `design`, `sk`, `ct`, `op`, `pf`, `delivery`, `tc`, `security`,
`git`, `site`, `nav`, or `glossary`); the name identifies the predicate. Human wording may evolve,
but a code does not, because callers filter on it.
"""

import argparse
import json
import os
import re
import shlex
import sys

OK, FINDINGS, REFUSAL, USAGE = 0, 1, 2, 3


def _windows_word(word: str) -> str:
    """cmd and PowerShell share only the double quote, inside which PowerShell still expands `$` and
    the backtick: a word with either takes PowerShell's single quotes, which cmd never expands."""
    if re.fullmatch(r"[\w+=:./\\-]+", word):
        return word
    if "$" in word or "`" in word:
        return "'" + word.replace("'", "''") + "'"
    tail = len(word) - len(word.rstrip("\\"))
    return f'"{word}{chr(92) * tail}"'


def shell_line(argv) -> str:
    """`argv` as a line a person pastes into this platform's shell. Every printed command that carries
    a path, a branch or a name is built here: a hand-written quote runs what the name holds."""
    return " ".join(_windows_word(word) if os.name == "nt" else shlex.quote(word)
                    for word in map(str, argv))


def printable(name: str) -> str:
    """`name` on one line: a file name with a line break would print as a line of its own."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in name)


class CliHelp(str):
    """An option's help read on the CLI only: the MCP schema omits it, so the descriptions it
    publishes stay under their measured ceiling."""


class NoAbbrevParser(argparse.ArgumentParser):
    """Every `cq` parser: a long option is matched whole, never by a prefix.

    With `allow_abbrev` on, `--w` reads as `--write`, so a grant or a block that matches the
    command text never sees the flag that runs. `add_subparsers` builds each subparser with
    `type(self)`, so the default reaches the whole tree from its root."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


class CQArgumentParser(NoAbbrevParser):
    """The parser shared by entry points that own the CQ usage contract.

    ``argparse`` uses exit 2 for malformed syntax, but CQ reserves 2 for a deliberate refusal
    after a command has been selected. Keeping the normal usage/error rendering while changing
    only the exit door lets callers distinguish those cases without making a second parser.
    """

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: error: {message}\n")


def _positionals(tokens: list[str], parser: argparse.ArgumentParser) -> list[str]:
    """The positional tokens of `tokens`, skipping each option of `parser` and its value."""
    found, index = [], 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            return found + tokens[index + 1:]
        if token.startswith("-") and len(token) > 1:
            action = parser._option_string_actions.get(token.split("=", 1)[0])
            if action is not None and action.nargs != 0 and "=" not in token:
                index += 1
        else:
            found.append(token)
        index += 1
    return found


def fold_option(argv: list[str], parser: argparse.ArgumentParser, verbs, flag: str,
                id_shaped: str | None = None) -> list[str]:
    """`argv` with `flag V` (or `flag=V`) after one of `verbs` moved into that verb's first
    positional, so a caller may pass the id either way to a verb that takes it positionally.
    The same value given both ways counts once; two different values refuse as a usage error.
    A lone positional that differs counts as the next slot's value (`discover --spec 6 text`),
    unless it matches `id_shaped`: that one is a second id and refuses too."""
    index = 0
    while index < len(argv) and argv[index].startswith("-"):
        action = parser._option_string_actions.get(argv[index].split("=", 1)[0])
        index += 2 if action is not None and action.nargs != 0 and "=" not in argv[index] else 1
    if index >= len(argv) or argv[index] not in verbs:
        return argv
    verb, tail = verbs[argv[index]], argv[index + 1:]
    values, rest, at = [], [], 0
    while at < len(tail):
        if tail[at] == flag and at + 1 < len(tail):
            values.append(tail[at + 1])
            at += 2
            continue
        if tail[at].startswith(flag + "="):
            values.append(tail[at][len(flag) + 1:])
        else:
            rest.append(tail[at])
        at += 1
    if not values:
        return argv
    given = _positionals(rest, verb)
    slots = sum(1 for a in verb._actions if not a.option_strings)
    stray = given and given[0] != values[0] and (
        len(given) >= slots or (id_shaped is not None and re.fullmatch(id_shaped, given[0])))
    if len(set(values)) > 1 or stray:
        verb.error(f"the {flag.lstrip('-')} was given twice and differs "
                   f"({', '.join([*given[:1], *values])})")
    head = argv[:index + 1]
    return head + rest if given and given[0] == values[0] else head + [values[0], *rest]


def emit(as_json: bool, obj: dict, human: str, prefix: str = "") -> None:
    """One payload, two renderings, chosen by the caller and never by the payload.

    `prefix` is for a caller that has something to say ahead of the human rendering and nothing
    to add to the JSON — the specs pillar prints its resolution receipt there. It is a parameter
    rather than module state because the receipt belongs to the pillar that resolves slugs, and a
    module every pillar imports has no business holding one pillar's mutable answer."""
    if as_json:
        print(json.dumps(obj, indent=2, ensure_ascii=False))
    else:
        print(prefix + human)


def emit_err(as_json: bool, err: dict, prefix: str = "") -> int:
    """An error payload, and the step it exits by.

    `exit` is carried inside `err` and stripped from what is printed: the step is a property of
    the error, decided where the error is raised and known there. It defaults to FINDINGS, so a
    refusal is the case that has to say so — which is the right way round, because a verb that
    refuses knows it, and a verb that merely found something does not have to remember."""
    if err.get("exit", FINDINGS) == REFUSAL:
        return refuse({k: v for k, v in err.items() if k != "exit"}, as_json)
    emit(as_json, {"ok": False, **{k: v for k, v in err.items() if k != "exit"}},
         f"error: {err['message']}", prefix)
    return err.get("exit", FINDINGS)


DETAILS_SHOWN = 20


def refuse(payload: dict, as_json: bool, details: list[str] | None = None) -> int:
    """Every refusal leaves by this door: exit 2, a code, and a stated reason.

    The human rendering goes to stderr, because a refusal is not an answer and a caller piping
    stdout is collecting answers. A caller whose remedy a person can follow as printed passes
    `details`, the items that remedy names (an empty list for none), and the text carries both."""
    if as_json:
        print(json.dumps({"ok": False, **payload}, indent=2, ensure_ascii=False))
        return REFUSAL
    print(f"refused: {payload['message']}", file=sys.stderr)
    if details is not None:
        for line in details[:DETAILS_SHOWN]:
            print(f"  {printable(line)}", file=sys.stderr)
        if len(details) > DETAILS_SHOWN:
            print(f"  … and {len(details) - DETAILS_SHOWN} more (`--json` lists them)",
                  file=sys.stderr)
        if payload.get("remedy"):
            print(f"remedy: {payload['remedy']}", file=sys.stderr)
    return REFUSAL


def finding(code: str, severity: str, message: str, **extra) -> dict:
    f = {"code": code, "severity": severity, "message": message}
    f.update(extra)
    return f


def finding_code(prefix: str, name: str) -> str:
    """Build one stable `<prefix>-<name>` finding key at the point that declares it."""
    prefix = prefix.strip()
    name = name.strip()
    if not prefix or not name or "-" in prefix:
        raise ValueError("finding codes require a non-empty hyphen-free prefix and name")
    return f"{prefix}-{name}"


def exit_for(findings: list[dict]) -> int:
    """Errors are what the exit code reports; warnings are reported and do not fail the run.

    This is what lets a conductor gate on an exit code without carrying a severity table of its
    own — and it is why `stale-doc`, a warning by construction, can never turn a sweep red."""
    return FINDINGS if any(f["severity"] == "error" for f in findings) else OK


def report_findings(as_json: bool, header: str, payload: dict, findings: list[dict],
                    label_key: str = "subject") -> int:
    errors = sum(1 for f in findings if f["severity"] == "error")
    if as_json:
        print(json.dumps({"ok": errors == 0, **payload, "findings": findings},
                         indent=2, ensure_ascii=False))
    else:
        print(f"{header} ({errors} error(s), {len(findings) - errors} warning(s))")
        for f in findings:
            print(f"  [{f['severity']:<5}] {f.get(label_key, '-')}: {f['message']}  ({f['code']})")
        if not findings:
            print("  OK — no findings.")
    return exit_for(findings)
