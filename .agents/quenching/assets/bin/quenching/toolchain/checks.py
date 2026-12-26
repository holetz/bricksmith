"""Static finding checks over one toolchain inventory."""
from __future__ import annotations

import posixpath
import re
from itertools import combinations
from pathlib import Path

from quenching.common.front import register_checks
from quenching.git.slots import location
from quenching.toolchain.inventory import _read_text, _read_toml
from quenching.toolchain.model import Artifact, Finding, ToolchainInventory


_LOCK_MANIFEST = {
    "uv.lock": "pyproject.toml",
    "poetry.lock": "pyproject.toml",
    "package-lock.json": "package.json",
    "yarn.lock": "package.json",
    "pnpm-lock.yaml": "package.json",
    "Cargo.lock": "Cargo.toml",
}
_ECOSYSTEM_MANIFEST = {"python": "pyproject.toml", "node": "package.json"}
_ARBITER_KEYS = {"project.scripts", "tool.coverage", "tool.pytest"}


def _finding(code: str, message: str, path: str) -> Finding:
    band = "Mechanical" if code in {
        "tc-lock-stale", "tc-config-duplicate", "tc-generated-stale"
    } else "Structural"
    return Finding(code, "error", message, path=path, band=band)


def check_manifest_unreadable(inventory: ToolchainInventory) -> list[Finding]:
    findings = []
    for artifact in inventory.manifests:
        reason = artifact.details.get("parse")
        # `tomllib`, which pip and hatchling read `pyproject.toml` with, rejects the mark.
        if reason == "ok" and artifact.details.get("byteOrderMark"):
            reason = "byte-order mark, which Python's `tomllib` rejects"
        if reason != "ok":
            findings.append(_finding("tc-manifest-unreadable",
                                     f"manifest `{artifact.path}` could not be read: {reason}",
                                     artifact.path))
    return findings


def check_lock_stale(inventory: ToolchainInventory) -> list[Finding]:
    manifests = {item.path for item in inventory.manifests}
    return [
        _finding("tc-lock-stale", f"lock `{lock.path}` is missing, invalid or has no matching manifest",
                 lock.path)
        for lock in inventory.locks
        if lock.details.get("parse") != "ok"
        or _LOCK_MANIFEST.get(Path(lock.path).name) not in manifests
    ]


def check_config_duplicate(inventory: ToolchainInventory) -> list[Finding]:
    owners: dict[str, list[str]] = {}
    for artifact in inventory.manifests:
        for key in artifact.details.get("semanticKeys", []):
            owners.setdefault(key, []).append(artifact.path)
    for artifact in inventory.tool_configurations:
        for key in artifact.details.get("keys", []):
            owners.setdefault(str(key), []).append(artifact.path)
    return [
        _finding("tc-config-duplicate", f"configuration key `{key}` is declared in multiple homes",
                 paths[0])
        for key, paths in sorted(owners.items())
        if len(paths) > 1
    ]


def check_generated_stale(inventory: ToolchainInventory) -> list[Finding]:
    findings = []
    for artifact in inventory.manifests:
        declared = artifact.details.get("arbiterDigest")
        expected = artifact.details.get("arbiterDigestExpected")
        if declared and declared != expected:
            findings.append(_finding(
                "tc-generated-stale", "generated configuration arbitration block is stale",
                artifact.path))
    return findings


_NUMBER = r"(\d+(?:\.\d+)?)"
_EXACT = re.compile(r"={0,3}\s*(?:v|(?:cpython|pypy|python)[-@]?)?" + _NUMBER + r"[-+.\w*]*")
_MAJOR = re.compile(r"[~^]\s*v?(\d+)[-+.\w*]*")
_PIN_TAIL = re.compile(r"\s*#.*|/envs/.*")
_FLOOR = re.compile(r"(?:>=?|\^|~[=>]?)\s*v?" + _NUMBER)

_Declaration = tuple[str, str, tuple[int, ...], str]


def _declaration(path: str, value: object, *, pin: bool = False) -> _Declaration | None:
    """`(path, text, version, kind)`, or None for a value this check cannot compare.

    `^N…` and `~N…` alone are compared as the exact major `N`. Elsewhere,
    every operator of `_FLOOR` demands at least its version, so a lower pin is a sure error. An
    upper bound is not read, and alternatives (`||`) are never compared.
    """
    if not isinstance(value, str):
        return None
    text = (_PIN_TAIL.sub("", value) if pin else value).strip()
    if "||" in text:
        return None
    match, kind = _EXACT.fullmatch(text), "exact"
    if match is None and not pin:
        match = _MAJOR.fullmatch(text)
    if match is None and not pin:
        match, kind = _FLOOR.search(text), "floor"
    if match is None:
        return None
    return path, text, tuple(int(part) for part in match.group(1).split(".")), kind


def _runtime(inventory: ToolchainInventory) -> dict[str, list[_Declaration]]:
    values: dict[str, list[_Declaration]] = {}
    for artifact in inventory.manifests:
        details = artifact.details
        if artifact.kind in {"pyproject", "setup-cfg"}:
            group, raw = "python", details.get("requiresPython")
        elif artifact.kind == "package-json":
            group, raw = "node", details.get("engines", {}).get("node")
        elif artifact.kind == "cargo-toml":
            group, raw = "rust", details.get("rustVersion")
        else:
            continue
        declared = _declaration(artifact.path, raw)
        if declared:
            values.setdefault(group, []).append(declared)
    for pin in inventory.language_pins:
        group = "python" if pin.path == ".python-version" else "node"
        declared = _declaration(pin.path, pin.details.get("value"), pin=True)
        if declared:
            values.setdefault(group, []).append(declared)
    return values


def _disagree(declarations: list[_Declaration]) -> bool:
    exact = [version for _, _, version, kind in declarations if kind == "exact"]
    floors = {(*version, 0)[:2] for _, _, version, kind in declarations if kind == "floor"}
    # `20` covers every 20.x, so an exact version is compared only as far as both sides go.
    return (len(floors) > 1
            or any(a[:len(b)] != b[:len(a)] for a, b in combinations(exact, 2))
            or any(version < floor[:len(version)] for version in exact for floor in floors))


def check_runtime_drift(inventory: ToolchainInventory) -> list[Finding]:
    findings = []
    for declarations in _runtime(inventory).values():
        if _disagree(declarations):
            rendered = ", ".join(f"{path}={text}" for path, text, _, _ in declarations)
            findings.append(_finding("tc-runtime-drift", f"runtime declarations disagree: {rendered}",
                                     declarations[-1][0]))
    return findings


def _has_lock(inventory: ToolchainInventory, ecosystem: str) -> bool:
    manifest = _ECOSYSTEM_MANIFEST.get(ecosystem, "Cargo.toml")
    return any(_LOCK_MANIFEST.get(Path(item.path).name) == manifest for item in inventory.locks)


def _is_exact_pin(ecosystem: object, spec: str) -> bool:
    if re.fullmatch(r"\s*(?:==|=)\s*\d+(?:\.\d+){1,2}\s*", spec):
        return True
    return ecosystem == "node" and re.fullmatch(r"\s*\d+\.\d+\.\d+\s*", spec) is not None


def check_tool_unpinned(inventory: ToolchainInventory) -> list[Finding]:
    findings = []
    for artifact in inventory.manifests:
        ecosystem = artifact.details.get("ecosystem")
        specs = artifact.details.get("devDependencySpecs", {})
        if not isinstance(specs, dict) or not specs or _has_lock(inventory, ecosystem):
            continue
        unpinned = [name for name, spec in specs.items()
                    if not _is_exact_pin(ecosystem, str(spec))]
        if unpinned:
            findings.append(_finding("tc-tool-unpinned",
                                     f"development tools lack exact pins: {', '.join(sorted(unpinned))}",
                                     artifact.path))
    return findings


def check_build_backend(inventory: ToolchainInventory) -> list[Finding]:
    findings = []
    for artifact in inventory.manifests:
        if artifact.kind != "pyproject" or artifact.details.get("buildBackend"):
            continue
        if artifact.details.get("uvPackage") is False:
            continue
        # An unreadable manifest is accused here too: nothing proves it is not buildable.
        if artifact.details.get("parse") == "ok" and not artifact.details.get("hasProject"):
            continue
        findings.append(_finding("tc-build-backend-missing",
                                 "buildable pyproject.toml has no build backend", artifact.path))
    return findings


def check_key_unarbitered(inventory: ToolchainInventory) -> list[Finding]:
    findings = []
    for artifact in inventory.manifests:
        semantic = set(artifact.details.get("semanticKeys", []))
        declared = {item.get("key") for item in artifact.details.get("arbiterEntries", [])}
        for key in sorted(semantic & _ARBITER_KEYS - declared):
            findings.append(_finding("tc-key-unarbitered",
                                     f"shared configuration key `{key}` has no arbiter", artifact.path))
    return findings


_SDIST_RULES = {"/.worktrees/**", ".worktrees/**"}
# Unanchored is not one: a build inside a slot matches it and hatch drops the whole `.gitignore`.
_GITIGNORE_RULES = {"/.worktrees", "/.worktrees/", "/.worktrees/**"}
_DOCKER_RULES = {".worktrees", ".worktrees/**", "**/.worktrees", "**/.worktrees/**", "*", "**"}


def _table(data: object, *keys: str) -> dict:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def _strings(value: object) -> list[str]:
    """The string items of a TOML list; any other shape reads as absent."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _listed_reaches_slots(path: str) -> bool:
    """Whether an `only-include` or `packages` path is the root or lies in `.worktrees/`."""
    return posixpath.normpath(path).strip("/").split("/")[0] in {"", ".", ".worktrees"}


def _pattern_skips_slots(pattern: str) -> bool:
    """Whether an `include` pattern is anchored at a literal first segment outside `.worktrees/`."""
    first = pattern[1:].split("/")[0]
    return pattern.startswith("/") and first != ".worktrees" and not set(first) & set("*?[")


def _sdist_carries_slots(root: Path) -> bool:
    """Whether the root's hatch sdist has nothing keeping `.worktrees/` out."""
    project, error = _read_toml(root / "pyproject.toml")
    if error or _table(project, "build-system").get("build-backend") != "hatchling.build":
        return False
    hatch = _table(project, "tool", "hatch")
    if (root / "hatch.toml").is_file():  # replaces `[tool.hatch]`
        hatch = _read_toml(root / "hatch.toml")[0] or {}
    build = _table(hatch, "build")
    options = {**build, **_table(build, "targets", "sdist")}
    # An exclusion beats every selection below.
    if _SDIST_RULES & set(_strings(options.get("exclude"))):
        return False
    if options.get("ignore-vcs") is not True:
        ignored = (_read_text(root / ".gitignore") or "").splitlines()
        if _GITIGNORE_RULES & {line.rstrip() for line in ignored}:
            return False
    # A listed selection makes hatch skip `include`.
    listed = _strings(options.get("only-include") or options.get("packages"))
    if listed:
        return any(_listed_reaches_slots(path) for path in listed)
    include = _strings(options.get("include"))
    return not (include and all(_pattern_skips_slots(item) for item in include))


def _context_carries_slots(root: Path) -> str | None:
    """The ignore file a root `Dockerfile` builds under when it lets `.worktrees/` in."""
    if not (root / "Dockerfile").is_file():
        return None
    name = "Dockerfile.dockerignore"
    if not (root / name).is_file():
        name = ".dockerignore"
    rules = {line.strip().strip("/") for line in (_read_text(root / name) or "").splitlines()}
    return None if _DOCKER_RULES & rules else name


def check_slots_packaged(inventory: ToolchainInventory) -> list[Finding]:
    """Advisory: slots inside the checkout are hidden from git, not from a packer."""
    if location(inventory.repo_root) != "inside":
        return []
    root = Path(inventory.repo_root)
    carriers = []
    if _sdist_carries_slots(root):
        carriers.append(("pyproject.toml",
                         "the hatch sdist packs `.worktrees/`; add `\"/.worktrees/**\"` to its "
                         "`exclude`, anchored: unanchored, a build inside a slot packs its `.env`"))
    ignore = _context_carries_slots(root)
    if ignore:
        carriers.append((ignore, "the root Docker context carries `.worktrees/`; "
                                 "add `/.worktrees/` to this file"))
    return [Finding("tc-slots-packaged", "warn", message, path=path, band="Judgement")
            for path, message in carriers]


def run_checks(inventory: ToolchainInventory) -> list[Finding]:
    return CHECK_REGISTRY.run(inventory)


CHECK_REGISTRY = register_checks(
    ("manifest-unreadable", check_manifest_unreadable),
    ("lock-stale", check_lock_stale),
    ("config-duplicate", check_config_duplicate),
    ("generated-stale", check_generated_stale),
    ("runtime-drift", check_runtime_drift),
    ("tool-unpinned", check_tool_unpinned),
    ("build-backend", check_build_backend),
    ("key-unarbitered", check_key_unarbitered),
    ("slots-packaged", check_slots_packaged),
)
