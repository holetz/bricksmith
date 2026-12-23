"""Static finding checks over one toolchain inventory."""
from __future__ import annotations

import re
from itertools import combinations
from pathlib import Path

from quenching.common.front import register_checks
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
        # An unreadable manifest stays accused: no other finding reports it.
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


def run_checks(inventory: ToolchainInventory) -> list[Finding]:
    return CHECK_REGISTRY.run(inventory)


CHECK_REGISTRY = register_checks(
    ("lock-stale", check_lock_stale),
    ("config-duplicate", check_config_duplicate),
    ("generated-stale", check_generated_stale),
    ("runtime-drift", check_runtime_drift),
    ("tool-unpinned", check_tool_unpinned),
    ("build-backend", check_build_backend),
    ("key-unarbitered", check_key_unarbitered),
)
