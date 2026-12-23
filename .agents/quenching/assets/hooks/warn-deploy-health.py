"""SessionStart hook: say once, at the start, that the per-user bootstrap did not run or that the
deployed surface of this checkout is not whole.

Two cheap questions, both answered without a `cq` process and without a `fetch`:

- the bootstrap: is the `cq` launcher resolvable on the session's `PATH`?
- the deploy lockstep, the file-level equivalent of `cq deploy --check`: does `.agents/.quenching-deploy.json`
  still describe the install (its `version` equal to `.agents/quenching/VERSION`, every recorded file
  present, every recorded sha256 matching the bytes)? In the source repository, whose manifest records
  `source` instead of hashes, `quenching/VERSION` must equal the deployed one.

A divergence returns a constant `additionalContext` with the exact command that fixes it. A repository
with no deploy manifest, a healthy one or any failure prints `{}`. It only warns: never blocks, never writes.

Runs under Claude Code and the GitHub Copilot harness. Fails open: any crash prints `{}`.
"""
import hashlib
import json
import os
import shutil
import sys

MANIFEST = os.path.join(".agents", ".quenching-deploy.json")
VERSION = os.path.join(".agents", "quenching", "VERSION")
SOURCE_VERSION = os.path.join("quenching", "VERSION")
SOURCE_CQ = os.path.join("quenching", "assets", "bin", "cq")
BOOTSTRAP = os.path.join(".quenching", "bootstrap", "bootstrap.py")
SOURCE_DERIVED = "source"
LISTED = 5


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().strip() or None
    except OSError:
        return None


def _cwd(event: dict) -> str:
    for key in ("cwd", "workingDirectory", "working_directory"):
        value = event.get(key)
        if isinstance(value, str) and os.path.isdir(value):
            return value
    return os.getcwd()


def _root(cwd: str) -> str | None:
    walk = os.path.realpath(cwd)
    while not os.path.exists(os.path.join(walk, ".git")):
        parent = os.path.dirname(walk)
        if parent == walk:
            return None
        walk = parent
    return walk


def _digests(data: bytes) -> set[str]:
    """The raw hash and the one over CRLF folded to LF: the two the deploy accepts."""
    return {hashlib.sha256(data).hexdigest(), hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()}


def _drift(root: str, manifest: dict) -> list[str]:
    """What no longer matches the manifest, the first few paths named; empty when whole."""
    found: list[str] = []
    deployed = _read(os.path.join(root, VERSION))
    if deployed is not None and str(manifest.get("version", deployed)) != deployed:
        found.append(f"manifest {manifest.get('version')} but {VERSION.replace(os.sep, '/')} {deployed}")
    source = _read(os.path.join(root, SOURCE_VERSION))
    if source is not None and deployed is not None and source != deployed:
        found.append(f"{SOURCE_VERSION.replace(os.sep, '/')} {source} but deployed {deployed}")
    files = manifest.get("files")
    for rel, recorded in sorted(files.items()) if isinstance(files, dict) else []:
        if len(found) >= LISTED:
            break
        path = os.path.join(root, *rel.split("/"))
        if not os.path.isfile(path):
            found.append(f"{rel} is missing")
        elif recorded != SOURCE_DERIVED and isinstance(recorded, str):
            try:
                with open(path, "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            if recorded not in _digests(data):
                found.append(f"{rel} differs from the deploy")
    return found


def _deploy_command(root: str) -> str:
    if os.path.isfile(os.path.join(root, SOURCE_CQ)):
        return "python3 quenching/assets/bin/cq deploy --target . --write"
    return "python3 <quenching checkout>/quenching/assets/bin/cq deploy --target . --write"


def decide(raw: str) -> dict:
    try:
        event = json.loads(raw) if raw.strip() else {}
        root = _root(_cwd(event if isinstance(event, dict) else {}))
        if root is None:
            return {}
        text = _read(os.path.join(root, MANIFEST))
        manifest = json.loads(text) if text else None
        if not isinstance(manifest, dict):
            return {}
        notes = []
        if shutil.which("cq") is None:
            fix = (f"python3 {BOOTSTRAP.replace(os.sep, '/')} --write"
                   if os.path.isfile(os.path.join(root, BOOTSTRAP)) else _deploy_command(root))
            notes.append("the `cq` launcher is not on PATH, so the per-user bootstrap did not run; "
                         f"run `{fix}`.")
        drift = _drift(root, manifest)
        if drift:
            notes.append("the deployed surface is not the one the deploy recorded ("
                         + "; ".join(drift) + f"); refresh it with `{_deploy_command(root)}`.")
        if not notes:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                       "additionalContext": "quenching: " + " Also, ".join(notes)}}
    except Exception:
        return {}


def main() -> None:
    try:
        out = decide(sys.stdin.read())
    except Exception:
        out = {}
    print(json.dumps(out))
    sys.exit(0)


if __name__ == "__main__":
    main()
