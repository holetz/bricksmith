"""Lint router skills: every step is one registered ``bricksmith`` command with ``--json``, done is an exit code.

A pack is a directory of skills. Each skill is ``<name>/SKILL.md`` (frontmatter and one flow table, no steps)
plus ``<name>/flows/<flow>.md`` (numbered steps). A step holds an intent line, one fenced command, one
``Done when: exit <n>.`` line and optional ``On exit <n>: ...`` lines; anything else is rule text, which
belongs in the CLI or the docs. The codes below are stable; ``docs/how-to/agent-skills.md`` explains each.
"""

from __future__ import annotations

import argparse
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, BricksmithError

if TYPE_CHECKING:
    from collections.abc import Iterator

ROUTER_FILE = "SKILL.md"
FLOWS_DIR = "flows"
ROUTER_MAX_LINES = 40
FLOW_MAX_LINES = 80
DESCRIPTION_MAX = 1024
INTENT_MAX = 200

_STEP = re.compile(r"^## \d+\. \S")
_DONE = re.compile(r"^Done when: exit \d+\.$")
_ON_EXIT = re.compile(r"^On exit \d+: \S.*$")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_PLACEHOLDER = re.compile(r"<[A-Za-z0-9._-]+>")
_DUMMY = "1"  # a placeholder's parse value: valid for string, path, int and float arguments alike
_SHELL_OPERATOR = re.compile(r"[|&;<>`]|\$\(")
_FENCE = "```"


@dataclass(frozen=True)
class Finding:
    """One broken rule at one line of one file (path relative to the pack root)."""

    code: str
    path: str
    line: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {"code": self.code, "path": self.path, "line": self.line, "message": self.message}


@dataclass(frozen=True)
class LintReport:
    """The findings of one lint run over a pack."""

    root: str
    files: int
    findings: tuple[Finding, ...]

    @property
    def ok(self) -> bool:
        """True when no rule is broken."""
        return not self.findings

    @property
    def exit_code(self) -> int:
        """0 when clean, the validation exit code otherwise."""
        return EXIT_OK if self.ok else EXIT_VALIDATION

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {
            "ok": self.ok,
            "root": self.root,
            "files": self.files,
            "findings": [finding.to_dict() for finding in self.findings],
        }

    def to_text(self) -> str:
        """Return one line per finding, then a summary."""
        lines = [f"{f.path}:{f.line}: {f.code} {f.message}" for f in self.findings]
        lines.append(f"{self.files} file(s), {len(self.findings)} finding(s)")
        return "\n".join(lines)


def shipped_pack() -> Path:
    """Return the directory of the pack shipped with the library."""
    return Path(__file__).parent / "skills"


@dataclass
class _Linter:
    root: Path
    parser: argparse.ArgumentParser
    findings: list[Finding] = field(default_factory=list)
    files: int = 0

    def add(self, code: str, path: Path, line: int, message: str) -> None:
        self.findings.append(Finding(code, path.relative_to(self.root).as_posix(), line, message))

    def skill(self, skill_dir: Path) -> None:
        router = skill_dir / ROUTER_FILE
        lines = router.read_text(encoding="utf-8").splitlines()
        self.files += 1
        if len(lines) > ROUTER_MAX_LINES:
            self.add("AP012", router, len(lines), f"router has {len(lines)} lines; the budget is {ROUTER_MAX_LINES}")
        self._frontmatter(router, lines, skill_dir.name)
        linked: set[str] = set()
        for number, line in enumerate(lines, start=1):
            if _STEP.match(line) or line.startswith(_FENCE):
                self.add("AP003", router, number, "a router picks a flow; steps and commands live in flow files")
            if line.startswith("|"):
                for target in _LINK.findall(line):
                    linked.add(target)
                    if not (skill_dir / target).is_file():
                        self.add("AP002", router, number, f"the flow table links {target}, which does not exist")
        flows = sorted((skill_dir / FLOWS_DIR).glob("*.md")) if (skill_dir / FLOWS_DIR).is_dir() else []
        if not linked:
            self.add("AP002", router, 1, "the router links no flow")
        for flow in flows:
            if flow.relative_to(skill_dir).as_posix() not in linked:
                self.add("AP002", flow, 1, "this flow is not linked from the router's flow table")
            self.flow(flow)

    def _frontmatter(self, router: Path, lines: list[str], name: str) -> None:
        if not lines or lines[0] != "---" or "---" not in lines[1:]:
            self.add("AP001", router, 1, "missing frontmatter (--- name/description ---)")
            return
        end = lines.index("---", 1)
        meta: dict[str, str] = {}
        for line in lines[1:end]:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip().strip("\"'")
        if meta.get("name") != name:
            self.add("AP001", router, 2, f"frontmatter name must be the directory name {name!r}")
        description = meta.get("description", "")
        if not description:
            self.add("AP001", router, 1, "frontmatter description is empty; say when the skill applies")
        elif len(description) > DESCRIPTION_MAX:
            self.add("AP001", router, 1, f"description has {len(description)} characters; at most {DESCRIPTION_MAX}")

    def flow(self, flow: Path) -> None:
        lines = flow.read_text(encoding="utf-8").splitlines()
        self.files += 1
        if len(lines) > FLOW_MAX_LINES:
            self.add("AP012", flow, len(lines), f"flow has {len(lines)} lines; the budget is {FLOW_MAX_LINES}")
        previews: set[tuple[str, ...]] = set()
        steps = list(_split_steps(lines))
        if not steps:
            self.add("AP004", flow, 1, "the flow has no numbered step (## 1. <name>)")
        for start, body in steps:
            command = self.step(flow, start, body)
            if command is not None:
                self._preview_first(flow, command, previews)
        for number, line in _preamble(lines):
            self.add("AP010", flow, number, f"rule text outside a step: {line[:60]!r}")

    def step(self, flow: Path, start: int, body: list[tuple[int, str]]) -> tuple[int, list[str]] | None:
        fences, commands, prose = _split_body(body)
        done = False
        for position, (number, line) in enumerate(prose):
            if _DONE.match(line):
                done = True
            elif _ON_EXIT.match(line):
                continue
            elif position == 0 and (not commands or number < commands[0][0]):
                if len(line) > INTENT_MAX:
                    self.add("AP010", flow, number, f"the intent line has {len(line)} characters; at most {INTENT_MAX}")
            else:
                self.add("AP010", flow, number, f"rule text in a step; move it to the CLI or the docs: {line[:60]!r}")
        if not done:
            self.add("AP009", flow, start, "the step has no 'Done when: exit <n>.' line")
        if fences != 1 or len(commands) != 1:
            self.add("AP004", flow, start, "a step runs exactly one command in one fenced block")
            return None
        number, raw = commands[0]
        return number, self.command(flow, number, raw)

    def command(self, flow: Path, number: int, raw: str) -> list[str]:
        if _SHELL_OPERATOR.search(_PLACEHOLDER.sub("x", raw)):
            self.add("AP008", flow, number, "a shell operator hides the command's exit code")
            return []
        try:
            tokens = shlex.split(raw)
        except ValueError as error:
            self.add("AP007", flow, number, f"the command does not split into arguments: {error}")
            return []
        if not tokens or tokens[0] != "bricksmith":
            self.add("AP005", flow, number, "the command must be a 'bricksmith <group> <command>' call")
            return []
        args = [_PLACEHOLDER.sub(_DUMMY, token) for token in tokens[1:]]
        path = _command_path(self.parser, args)
        if path is None:
            self.add("AP005", flow, number, f"not a registered command: {' '.join(tokens[:3])}")
            return []
        if "--json" not in args:
            self.add("AP006", flow, number, "the command lacks --json (machine-readable output)")
        try:
            self.parser.parse_args(args)
        except BricksmithError as error:
            self.add("AP007", flow, number, f"the arguments do not parse: {error}")
        except SystemExit:
            self.add("AP007", flow, number, "the arguments print help instead of running the command")
        return path + (["--apply"] if "--apply" in args else [])

    def _preview_first(self, flow: Path, command: tuple[int, list[str]], previews: set[tuple[str, ...]]) -> None:
        number, words = command
        if not words:
            return
        if words[-1] == "--apply":
            if tuple(words[:-1]) not in previews:
                self.add("AP011", flow, number, "an --apply step needs an earlier preview of the same command")
        else:
            previews.add(tuple(words))


def _split_steps(lines: list[str]) -> Iterator[tuple[int, list[tuple[int, str]]]]:
    """Yield ``(heading line, body lines)`` for each ``## <n>.`` step."""
    start = 0
    body: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        if _STEP.match(line):
            if start:
                yield start, body
            start, body = number, []
        elif start:
            body.append((number, line))
    if start:
        yield start, body


def _split_body(body: list[tuple[int, str]]) -> tuple[int, list[tuple[int, str]], list[tuple[int, str]]]:
    """Return a step's fenced block count, its fenced lines and its non-blank prose lines."""
    fences = 0
    in_fence = False
    commands: list[tuple[int, str]] = []
    prose: list[tuple[int, str]] = []
    for number, line in body:
        if line.startswith(_FENCE):
            fences += not in_fence
            in_fence = not in_fence
        elif line.strip():
            (commands if in_fence else prose).append((number, line.strip() if in_fence else line))
    return fences, commands, prose


def _preamble(lines: list[str]) -> Iterator[tuple[int, str]]:
    """Yield the non-blank lines before the first step other than the one ``# `` title."""
    for number, line in enumerate(lines, start=1):
        if _STEP.match(line):
            return
        if line.strip() and not (line.startswith("# ") and number == 1):
            yield number, line


def _command_path(parser: argparse.ArgumentParser, args: list[str]) -> list[str] | None:
    """Return the subcommand words that reach a leaf parser, or None when a word is not registered."""
    words = [arg for arg in args if not arg.startswith("-")]
    path: list[str] = []
    current = parser
    while True:
        actions = [a for a in current._actions if isinstance(a, argparse._SubParsersAction)]  # noqa: SLF001
        if not actions:
            return path
        if len(path) >= len(words) or words[len(path)] not in actions[0].choices:
            return None
        current = actions[0].choices[words[len(path)]]
        path.append(words[len(path)])


def lint_pack(root: Path, parser: argparse.ArgumentParser | None = None) -> LintReport:
    """Lint every skill under ``root`` (a pack directory, or one skill directory)."""
    if parser is None:
        from bricksmith.cli.main import build_parser  # noqa: PLC0415 - the parser imports every group

        parser = build_parser()
    linter = _Linter(root, parser)
    skills = [root] if (root / ROUTER_FILE).is_file() else sorted(p.parent for p in root.glob(f"*/{ROUTER_FILE}"))
    if not skills:
        linter.findings.append(Finding("AP001", ".", 0, f"no skill found (no */{ROUTER_FILE} under the root)"))
    for skill_dir in skills:
        linter.skill(skill_dir)
    return LintReport(root.as_posix(), linter.files, tuple(linter.findings))
