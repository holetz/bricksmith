"""Project doctor: offline prerequisite checks that diagnose and instruct, and never install.

Every finding carries a stable code (``DR###``) and an instruction. External facts (executables,
subprocesses, installed-distribution metadata, the environment) enter through :class:`Probes`, so
tests drive every check with in-memory fakes. Nothing here prints credentials.
"""

from __future__ import annotations

import difflib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from bricksmith.env import (
    CONFLICTING_AUTH,
    ENV_FIELDS,
    ENV_NAME,
    KEY_CONCURRENCY,
    KEY_ENVIRONMENT,
    KEY_RUN_REMOTE_TESTS,
    KEY_TARGET,
    check_auth_conflicts,
    parse_dotenv,
    require_profile_defined,
)
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

MIN_PYTHON = (3, 12)
OK = "ok"
FAILED = "failed"
SKIPPED = "skipped"

#: Codes are stable: a code is never reused for another meaning.
CODES = {
    "DR001": "python version",
    "DR002": "package manager",
    "DR003": "virtual environment",
    "DR004": "platform CLI",
    "DR005": "profile authentication settings",
    "DR006": "editable install target",
    "DR007": "lock drift",
    "DR008": "environment-file keys",
    "DR009": "dependency ranges",
}

#: Retired spellings of environment keys and the key that replaces each.
RETIRED_KEYS = {
    "BRICKSMITH_ENVIRONMENT": KEY_ENVIRONMENT,
    "BRICKSMITH_MAX_CONCURRENT_TASKS": KEY_CONCURRENCY,
}
_FIXED_KEYS = frozenset({
    KEY_ENVIRONMENT, KEY_TARGET, KEY_CONCURRENCY, KEY_RUN_REMOTE_TESTS, "BRICKSMITH_BRANCH", "BRICKSMITH_USER",
    "BRICKSMITH_VARIANT", "BRICKSMITH_WORKITEM", "BRICKSMITH_STATE_DIR", "BRICKSMITH_PORTAL_TOKEN",
    "BRICKSMITH_WAREHOUSE_ID",
})  # fmt: skip
_SECRET_PREFIX = "BRICKSMITH_SECRET_"  # noqa: S105 - a key prefix, not a credential


@dataclass(frozen=True)
class Finding:
    """One check result: stable code, status, what was seen and what to do."""

    code: str
    check: str
    status: str
    detail: str
    instruction: str = ""

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form."""
        return {
            "code": self.code,
            "check": self.check,
            "status": self.status,
            "detail": self.detail,
            "instruction": self.instruction,
        }


@dataclass(frozen=True)
class DoctorReport:
    """All findings of one doctor run."""

    findings: tuple[Finding, ...]

    @property
    def failed(self) -> bool:
        """Whether any check failed."""
        return any(f.status == FAILED for f in self.findings)

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {"ok": not self.failed, "findings": [f.to_dict() for f in self.findings]}

    def to_text(self) -> str:
        """Return the human form, one line per finding plus an instruction for each failure."""
        lines: list[str] = []
        for f in self.findings:
            lines.append(f"{f.status:<7} {f.code} {f.check}: {f.detail}")
            if f.status == FAILED and f.instruction:
                lines.append(f"        -> {f.instruction}")
        lines.append(
            "doctor: " + ("problems found" if self.failed else "no problems found") + " (nothing was installed)"
        )
        return "\n".join(lines)


def _run(argv: list[str], cwd: Path) -> int | None:
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, check=False, timeout=60).returncode  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return None


def _editable_target() -> str | bool | None:
    """Return the editable source directory of this distribution, ``False`` when not editable, ``None`` unknown."""
    try:
        text = importlib.metadata.distribution("bricksmith").read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return None
    if not text:
        return False
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not (data.get("dir_info") or {}).get("editable"):
        return False
    url = urlsplit(str(data.get("url", "")))
    return unquote(url.path) if url.scheme == "file" else None


def _requirements() -> list[str]:
    """Return the requirement strings the installed ``bricksmith`` distribution declares, ``[]`` when unknown."""
    try:
        return importlib.metadata.requires("bricksmith") or []
    except importlib.metadata.PackageNotFoundError:
        return []


def _installed_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


@dataclass
class Probes:
    """External facts the checks read; replace any field in tests."""

    python: tuple[int, int] = field(default_factory=lambda: (sys.version_info[0], sys.version_info[1]))
    which: Callable[[str], str | None] = shutil.which
    in_virtualenv: Callable[[], bool] = lambda: sys.prefix != sys.base_prefix
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    run: Callable[[list[str], Path], int | None] = field(default=_run)
    editable_target: Callable[[], str | bool | None] = field(default=_editable_target)
    requirements: Callable[[], list[str]] = field(default=_requirements)
    installed_version: Callable[[str], str | None] = field(default=_installed_version)


def _python(p: Probes) -> Finding:
    have = ".".join(map(str, p.python))
    need = ".".join(map(str, MIN_PYTHON))
    if p.python >= MIN_PYTHON:
        return Finding("DR001", CODES["DR001"], OK, f"Python {have}")
    return Finding("DR001", CODES["DR001"], FAILED, f"Python {have} is older than {need}",
                   f"use Python {need} or newer (for example `uv python install {need}`)")  # fmt: skip


def _manager(p: Probes) -> Finding:
    if p.which("uv"):
        return Finding("DR002", CODES["DR002"], OK, "uv found")
    return Finding("DR002", CODES["DR002"], FAILED, "uv is not on PATH",
                   "install uv (https://docs.astral.sh/uv/) and open a new shell")  # fmt: skip


def _virtualenv(p: Probes) -> Finding:
    if p.in_virtualenv():
        return Finding("DR003", CODES["DR003"], OK, "a virtual environment is active")
    return Finding("DR003", CODES["DR003"], FAILED, "no virtual environment is active",
                   "run commands through `uv run`, or activate the project's .venv")  # fmt: skip


def _platform_cli(p: Probes) -> Finding:
    if p.which("databricks"):
        return Finding("DR004", CODES["DR004"], OK, "databricks CLI found")
    return Finding("DR004", CODES["DR004"], FAILED, "the databricks CLI is not on PATH",
                   "install the Databricks CLI and open a new shell")  # fmt: skip


def _authentication(p: Probes, profile: str | None) -> Finding:
    name = CODES["DR005"]
    if profile is None:
        return Finding("DR005", name, SKIPPED, "no profile selected (pass --profile or set the environment's profile)")
    try:
        require_profile_defined(profile, p.environ)
        check_auth_conflicts({k: p.environ[k] for k in CONFLICTING_AUTH if k in p.environ}, profile=profile, host=None)
    except ConfigError as error:
        return Finding("DR005", name, FAILED, str(error),
                       "define the profile in the config file; unset conflicting DATABRICKS_* variables")  # fmt: skip
    return Finding("DR005", name, OK, f"profile {profile!r} is defined and no exported credential conflicts")


def _editable(p: Probes, root: Path) -> Finding:
    name = CODES["DR006"]
    target = p.editable_target()
    if target is None or target is False:
        why = "not installed as an editable install" if target is False else "install metadata unavailable"
        return Finding("DR006", name, SKIPPED, why)
    here = root.resolve()
    if Path(str(target)).resolve() == here:
        return Finding("DR006", name, OK, "the editable install points at this tree")
    return Finding("DR006", name, FAILED, f"the editable install points at {target}, not {here}",
                   "re-point it from this tree with `uv sync` (or `uv pip install -e .`)")  # fmt: skip


def _lock(p: Probes, root: Path) -> Finding:
    name = CODES["DR007"]
    if not (root / "uv.lock").is_file():
        return Finding("DR007", name, SKIPPED, "no uv.lock in the project")
    if not p.which("uv"):
        return Finding("DR007", name, SKIPPED, "uv is not available to compare the lock")
    code = p.run(["uv", "lock", "--check"], root)
    if code == 0:
        return Finding("DR007", name, OK, "uv.lock matches pyproject.toml")
    if code is None:
        return Finding("DR007", name, SKIPPED, "the lock comparison could not run")
    return Finding("DR007", name, FAILED, "uv.lock differs from pyproject.toml", "run `uv lock` and commit the result")


def _is_known(key: str) -> bool:
    if key in _FIXED_KEYS or key.startswith(_SECRET_PREFIX):
        return True
    for field_name in ENV_FIELDS:
        suffix = f"_{field_name}"
        if key.endswith(suffix):
            env = key.removeprefix("BRICKSMITH_").removesuffix(suffix).lower()
            return bool(ENV_NAME.fullmatch(env))
    return False


def _known_keys() -> list[str]:
    return sorted(_FIXED_KEYS | {f"BRICKSMITH_{e}_{f}" for e in ("FREE", "CORPORATE") for f in ENV_FIELDS})


def unknown_key_message(key: str) -> str:
    """Return the error for an unknown or retired ``BRICKSMITH_`` key, with the suggested replacement."""
    if key in RETIRED_KEYS:
        return f"{key} is retired; use {RETIRED_KEYS[key]}"
    close = difflib.get_close_matches(key, _known_keys(), n=1, cutoff=0.6)
    hint = f"; did you mean {close[0]}?" if close else ""
    return f"{key} is not a known key{hint}"


def _env_keys(path: Path | None, root: Path) -> Finding:
    name = CODES["DR008"]
    target = path if path is not None else root / ".env"
    if not target.is_file():
        return Finding("DR008", name, SKIPPED, f"no environment file at {target}")
    try:
        values = parse_dotenv(target.read_text(encoding="utf-8"))
    except (OSError, ConfigError) as error:
        return Finding(
            "DR008", name, FAILED, f"cannot read {target}: {error}", "fix the file so every line is KEY=VALUE"
        )
    bad = [unknown_key_message(k) for k in sorted(values) if k.startswith("BRICKSMITH_") and not _is_known(k)]
    if bad:
        return Finding("DR008", name, FAILED, "; ".join(bad), f"edit {target.name}: rename or remove the listed keys")
    return Finding("DR008", name, OK, f"every BRICKSMITH_ key in {target.name} is known")


_REQUIREMENT = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?P<spec>[^;]*?)\s*(?:;(?P<marker>.*))?$"
)
_SPECIFIER = re.compile(r"^(?P<op>>=|<|==)\s*(?P<version>[0-9][0-9A-Za-z.]*)$")


def _release(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in version.split("."):
        digits = re.match(r"\d+", piece)
        if digits is None:
            break
        parts.append(int(digits.group()))
        if digits.group() != piece:
            break
    return tuple(parts)


def _satisfies(installed: str, specifier: str) -> bool:
    """Return whether ``installed`` meets every ``>=``, ``<`` and ``==`` clause; other clauses are not judged."""
    have = _release(installed)
    for clause in filter(None, (c.strip() for c in specifier.split(","))):
        match = _SPECIFIER.match(clause)
        if match is None:
            continue
        want = _release(match["version"])
        width = max(len(have), len(want))
        a = have + (0,) * (width - len(have))
        b = want + (0,) * (width - len(want))
        if (match["op"] == ">=" and a < b) or (match["op"] == "<" and a >= b) or (match["op"] == "==" and a != b):
            return False
    return True


def _ranges(p: Probes) -> Finding:
    name = CODES["DR009"]
    checked: list[str] = []
    outside: list[str] = []
    for requirement in p.requirements():
        match = _REQUIREMENT.match(requirement)
        if match is None or not (match["marker"] and "extra" in match["marker"]) or not match["spec"]:
            continue
        installed = p.installed_version(match["name"])
        if installed is None:
            continue
        checked.append(match["name"])
        if not _satisfies(installed, match["spec"]):
            outside.append(f"{match['name']} {installed} is outside {match['spec']}")
    if outside:
        return Finding(
            "DR009",
            name,
            FAILED,
            "; ".join(outside),
            "install a version inside the declared range, for example `uv sync --upgrade-package <name>`",
        )
    if not checked:
        return Finding("DR009", name, SKIPPED, "no extra's dependency is installed")
    return Finding("DR009", name, OK, f"{len(checked)} installed integration(s) are inside the declared ranges")


def run_doctor(
    root: str | Path = ".",
    *,
    profile: str | None = None,
    env_file: str | Path | None = None,
    probes: Probes | None = None,
) -> DoctorReport:
    """Run every check against the project at ``root``; read-only, nothing is installed."""
    p = probes or Probes()
    base = Path(root)
    return DoctorReport(
        (
            _python(p),
            _manager(p),
            _virtualenv(p),
            _platform_cli(p),
            _authentication(p, profile),
            _editable(p, base),
            _lock(p, base),
            _env_keys(Path(env_file) if env_file else None, base),
            _ranges(p),
        )
    )
