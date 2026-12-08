"""The guardrail inventory: every hook the library ships names the CLI refusal that holds without it.

A hook is only a faster message: harnesses differ in which hooks they run, so the rule a hook states must also be
a refusal of a registered ``bricksmith`` command, which binds every harness and every person. ``INVENTORY`` maps each
shippable hook id to that refusal and to the test that runs the refusal with no hook anywhere.
``check_guardrails`` scans a shipped payload (a pack, a template, a plugin) for hook declarations and returns a
finding for each one the inventory does not map. Codes: ``GR001`` an unmapped hook, ``GR002`` a refusal that is
not a registered command, ``GR003`` a proof test that does not exist.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.agentpack.lint import Finding, _command_path

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable, Iterator

HOOK_DIRS = frozenset({"hooks", ".githooks"})
_PRE_COMMIT_ID = re.compile(r"^\s*-?\s*id:\s*([\w.-]+)\s*$")
_IGNORED = frozenset({"__init__", "readme"})


@dataclass(frozen=True)
class Guardrail:
    """One hook guardrail and the CLI refusal that holds without it."""

    hook: str
    refusal: str
    exit_code: int
    proof: str  # "<repo-relative test file>::<test name>", runs the refusal with no hook


INVENTORY: tuple[Guardrail, ...] = (
    Guardrail(
        "compute-policy",
        "bricksmith bundle apply <plan> --apply --json",
        4,
        "tests/unit/agentpack/test_guardrails.py::test_compute_policy_refuses_without_a_hook",
    ),
    Guardrail(
        "registry-override",
        "bricksmith registry check --json",
        4,
        "tests/unit/agentpack/test_guardrails.py::test_registry_check_refuses_an_override_without_a_hook",
    ),
)


def _command_ids(value: object) -> Iterator[str]:
    """Yield the script id of every ``command`` string in a parsed hook settings document."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "command" and isinstance(item, str):
                yield _script_id(item)
            else:
                yield from _command_ids(item)
    elif isinstance(value, list):
        for item in value:
            yield from _command_ids(item)


def _script_id(command: str) -> str:
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    script = next((t for t in reversed(tokens) if "." in Path(t).name), tokens[0] if tokens else command)
    return Path(script).stem


def find_hooks(root: Path) -> dict[str, str]:
    """Return ``{hook id: declaring file}`` for every hook declared under ``root`` (paths relative to it, POSIX).

    Recognized shapes: a file inside a ``hooks`` or ``.githooks`` directory (its stem), a ``hooks.json`` or a
    ``hooks`` object in a ``settings*.json`` (the script each ``command`` runs) and a ``.pre-commit-config.yaml``
    (each hook ``id``).
    """
    found: dict[str, str] = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        relative = path.relative_to(root).as_posix()
        if HOOK_DIRS.intersection(path.relative_to(root).parts[:-1]):
            if path.stem.lower() not in _IGNORED and path.suffix != ".md":
                found.setdefault(path.stem, relative)
        elif path.name == "hooks.json" or (path.name.startswith("settings") and path.suffix == ".json"):
            for hook in _json_hooks(path, whole=path.name == "hooks.json"):
                found.setdefault(hook, relative)
        elif path.name == ".pre-commit-config.yaml":
            for line in path.read_text(encoding="utf-8").splitlines():
                match = _PRE_COMMIT_ID.match(line)
                if match:
                    found.setdefault(match.group(1), relative)
    return found


def _json_hooks(path: Path, *, whole: bool) -> list[str]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(document, dict):
        return []
    section = document if whole else document.get("hooks")
    return list(_command_ids(section)) if section else []


def payload_roots(repo: Path) -> tuple[Path, ...]:
    """Return the roots a checkout ships hooks from: the pack, the project template and the plugins."""
    pack = Path(__file__).parent
    return tuple(p for p in (pack, repo / "template", repo / "plugins") if p.is_dir())


def _proof_exists(repo: Path, proof: str) -> bool:
    file, _, name = proof.partition("::")
    path = repo / file
    return (
        path.is_file()
        and bool(name)
        and re.search(rf"^def {re.escape(name)}\(", path.read_text("utf-8"), re.MULTILINE) is not None
    )


def check_guardrails(
    roots: Iterable[Path],
    *,
    repo: Path | None = None,
    inventory: Iterable[Guardrail] = INVENTORY,
    parser: argparse.ArgumentParser | None = None,
) -> list[Finding]:
    """Return the findings for every hook under ``roots`` and for every inventory entry that no longer holds.

    ``repo`` (a checkout) enables the proof-test existence check ``GR003``.
    """
    entries = {entry.hook: entry for entry in inventory}
    findings: list[Finding] = []
    for root in roots:
        for hook, where in find_hooks(root).items():
            if hook not in entries:
                message = f"hook {hook!r} maps to no CLI refusal: add a Guardrail to the inventory (or drop the hook)"
                findings.append(Finding("GR001", where, 0, message))
    if parser is None:
        from bricksmith.cli.main import build_parser  # noqa: PLC0415 - the parser imports every group

        parser = build_parser()
    for entry in entries.values():
        words = [w for w in shlex.split(entry.refusal)[1:] if not w.startswith(("-", "<"))]
        if _command_path(parser, words) is None:
            findings.append(Finding("GR002", entry.hook, 0, f"not a registered command: {entry.refusal}"))
        if repo is not None and not _proof_exists(repo, entry.proof):
            findings.append(Finding("GR003", entry.hook, 0, f"proof test not found: {entry.proof}"))
    return findings
