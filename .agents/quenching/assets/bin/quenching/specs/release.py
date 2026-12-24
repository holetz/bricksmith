"""The version lockstep's mechanical half — the version artifacts and the changelog
entry check, followed by the two-pass
bump that moves all of them or none.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from quenching.common.changelog import entry_body
from quenching.common.git import _git_run, path_text, status_records
from quenching.common.io import read_text, write_text
from quenching.common.modules import MANIFEST, distribution_findings, load_manifest, release_artifacts
from quenching.git.ignored import is_regenerable, literal


# --------------------------------------------------------------------------- #
# release — the mechanical half of /docs/standards/ci-cd/versioning-release.md
# --------------------------------------------------------------------------- #
# Compatibility export for readers of the bundled contract. Real releases derive the
# target repository's manifest instead, so an installed tool cannot miss a new consumer.
RELEASE_ARTIFACTS = release_artifacts(json.loads(
    (Path(__file__).resolve().parents[3] / "modules.json").read_text(encoding="utf-8")))
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_RELEASE_JSON_VERSION_RE = re.compile(r'("version"\s*:\s*")([^"]+)(")')
_RELEASE_PY_VERSION_RE = re.compile(r'^(VERSION\s*=\s*["\'])([^"\']+)(["\'])', re.M)
_CHANGELOG_ENTRY_RE = re.compile(r"^##\s+([^\s#]+)\s*$", re.MULTILINE)


def repo_release_artifacts(repo_root: str) -> tuple[tuple[str, str], ...]:
    return release_artifacts(load_manifest(Path(repo_root)))


def _read_versions(repo_root: str) -> dict:
    """`{manifest, reads}` of every version-carrying artifact, or `{error}`. Writes nothing."""
    reads: list[dict] = []
    try:
        manifest = load_manifest(Path(repo_root))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"error": f"module manifest refused: {exc}"}
    findings = distribution_findings(Path(repo_root), manifest)
    if findings:
        return {"error": "; ".join(findings)}
    for rel, kind in release_artifacts(manifest):
        path = os.path.join(repo_root, rel)
        text = read_text(path)
        if text is None:
            return {"error": f"missing or unreadable: {rel}"}
        if kind == "plain":
            old = text.strip()
        else:
            pat = _RELEASE_PY_VERSION_RE if kind == "py" else _RELEASE_JSON_VERSION_RE
            found = [m.group(2) for m in pat.finditer(text)]
            if not found:
                return {"error": f"no version found in: {rel}"}
            if kind == "jsonall":
                try:
                    entries = json.loads(text).get("plugins", [])
                except ValueError:
                    return {"error": f"not valid JSON: {rel}"}
                expected = {p["name"] for p in manifest.get("plugins", []) if p["marketplace"]}
                if (len(entries) != len(expected)
                        or {entry.get("name") for entry in entries} != expected):
                    return {
                            "error": f"{rel}: entries disagree with the marketplace plugins"}
                if len(found) != len(entries):
                    return {
                            "error": f"{rel}: {len(entries)} plugin entries but "
                                     f"{len(found)} versions — an entry has no version"}
                if len(set(found)) > 1:
                    return {
                            "error": f"{rel}: plugin entries disagree: {', '.join(found)}"}
            old = found[0]
        reads.append({"rel": rel, "kind": kind, "path": path, "text": text, "old": old})
    return {"manifest": manifest, "reads": reads}


def lockstep_error(repo_root: str, version: str) -> str | None:
    """Why the artifacts do not all carry `version`, else None; a repository with no module manifest
    publishes no artifact and has nothing to disagree."""
    if not os.path.isfile(os.path.join(repo_root, MANIFEST)):
        return None
    read = _read_versions(repo_root)
    if "error" in read:
        return read["error"]
    wrong = [f"{r['rel']}={r['old']}" for r in read["reads"] if r["old"] != version]
    return f"not at {version}: {', '.join(wrong)}" if wrong else None


def bump_release_artifacts(repo_root: str, new_version: str) -> dict:
    """Require a changelog entry, then move every artifact or change NOTHING.

    The changelog gate and the first pass only READ: every artifact's current version is
    collected before anything is written, so a lockstep that is ALREADY drifted — one
    artifact disagreeing with the rest — is refused outright rather than compounded with
    a fifth value. The second pass writes only once every artifact was read
    successfully and every one of them agreed."""
    changelog = read_text(os.path.join(repo_root, "CHANGELOG.md"))
    if changelog is None or new_version not in _CHANGELOG_ENTRY_RE.findall(changelog):
        return {"ok": False,
                "error": f"CHANGELOG.md has no release entry: ## {new_version}",
                "artifacts": []}
    if not entry_body(changelog, new_version):
        return {"ok": False, "error": f"the CHANGELOG.md entry ## {new_version} has no body",
                "artifacts": []}
    read = _read_versions(repo_root)
    if "error" in read:
        return {"ok": False, "error": read["error"], "artifacts": []}
    manifest, reads = read["manifest"], read["reads"]
    disagreeing = sorted({r["old"] for r in reads})
    if len(disagreeing) > 1:
        detail = ", ".join(f"{r['rel']}={r['old']}" for r in reads)
        return {"ok": False,
                "error": f"the lockstep already disagrees before this release: {detail}",
                "artifacts": []}
    old_version = disagreeing[0]
    if old_version == new_version:
        return {"ok": False, "error": f"already at {new_version}", "artifacts": []}

    artifacts = []
    for r in reads:
        if r["kind"] == "plain":
            new_text = new_version + ("\n" if r["text"].endswith("\n") else "")
        else:
            pat = _RELEASE_PY_VERSION_RE if r["kind"] == "py" else _RELEASE_JSON_VERSION_RE
            # every plugin entry of the marketplace, never just the first
            new_text = pat.sub(rf"\g<1>{new_version}\g<3>", r["text"],
                               count=0 if r["kind"] == "jsonall" else 1)
        write_text(r["path"], new_text)
        artifacts.append({"path": r["rel"], "old": r["old"], "new": new_version})
    return {"ok": True, "oldVersion": old_version, "newVersion": new_version,
            "artifacts": artifacts, "error": None}


_REGENERATE_STEPS = (
    # Last, so it copies sources already at the new version; only where a surface was deployed.
    ("deploy_surface", ("quenching/assets/bin/cq", "deploy", "--target", ".", "--write"),
     ("quenching/assets/bin/cq", ".agents/.quenching-deploy.json")),
)


def _changed(repo: str, *options: str) -> list[tuple[str, str]]:
    """`(XY, raw path)` of every change git reports. A failed read raises: an unreadable tree is
    never a clean one."""
    code, out, err = _git_run(repo, "status", "--porcelain", "-z", "--untracked-files=all", *options,
                              raw=True)
    if code != 0:
        raise OSError(f"git status failed: {err.strip()}")
    return [(xy, path) for xy, path, _old in status_records(out)]


def dirty_paths(repo: str) -> list[str]:
    """Paths `git status --porcelain` reports, untracked ones included, written for a reader
    (`path_text`): never a path to open or to hand back to git."""
    return [path_text(path) for _xy, path in _changed(repo)]


def _stamp(repo: str, rel: str) -> tuple[int, int, int] | None:
    try:
        st = os.lstat(os.path.join(repo, rel))
    except OSError:
        return None
    return st.st_mode, st.st_size, st.st_mtime_ns


def untracked_files(repo: str, rules: list[str]) -> dict[str, tuple[int, int, int] | None]:
    """Every file git does not track, ignored ones included, by raw path, with the stamp that
    tells whether it was written since. None for what no one compares: a cache `rules` covers, or
    a nested repository (`dir/`)."""
    code, out, err = _git_run(repo, "ls-files", "-z", "--others", raw=True)
    if code != 0:
        raise OSError(f"git ls-files failed: {err.strip()}")
    return {rel: None if rel.endswith("/") or is_regenerable(literal(rel), rules) else _stamp(repo, rel)
            for rel in out.split("\0") if rel}


def newly_tracked(repo: str, before: dict[str, tuple[int, int, int] | None]) -> list[str]:
    """The paths of `before`, untracked when the run started, that the index now holds: raw, with
    no final `/`, since the index names a nested repository `dir`."""
    code, out, err = _git_run(repo, "ls-files", "-z", raw=True)
    if code != 0:
        raise OSError(f"git ls-files failed: {err.strip()}")
    return sorted({rel.rstrip("/") for rel in before} & set(out.split("\0")))


def rollback_release(repo: str, changelog: bytes | None,
                     before: dict[str, tuple[int, int, int] | None] | None = None,
                     rules: list[str] | None = None) -> list[str]:
    """Undo what a refused release wrote: unstage, restore every tracked path to HEAD, delete the
    untracked ones the run created, and put CHANGELOG.md back to the exact bytes it had before the
    verb ran (the one edit the human brought).

    `before` is `untracked_files` read before the first write. A path in it is the human's file and
    is never deleted, even when the run changed the ignore rules that hid it; without it, only what git ignores is safe. Returns what failed
    or could not be undone, empty when the tree is back to its entry state."""
    known, before = before is not None, before or {}
    failures: list[str] = []
    seen = {"CHANGELOG.md"}

    def fail(rel: str, what: str) -> None:
        seen.add(rel)
        failures.append(what)

    code, _, err = _git_run(repo, "reset", "-q")
    if code != 0:
        failures.append(f"reset: {err.strip()}")
    try:
        # Tracked files first: the ignore rules are back before anything is judged untracked.
        for xy, rel in _changed(repo, "--no-renames"):
            if xy == "??" or rel in before or rel in seen:
                continue
            code, _, err = _git_run(repo, "--literal-pathspecs", "restore", "--source=HEAD",
                                    "--worktree", "--", rel)
            if code != 0:
                fail(rel, f"restore {path_text(rel)}: {err.strip()}")
        # Again until nothing new shows: deleting a generated .gitignore uncovers what it hid.
        while created := [rel for xy, rel in _changed(repo, "--no-renames")
                          if xy == "??" and rel not in before and rel not in seen]:
            for rel in created:
                try:
                    os.remove(os.path.join(repo, rel))
                except OSError as exc:
                    fail(rel, f"remove {path_text(rel)}: {exc.strerror}")
                seen.add(rel)
    except OSError as exc:
        failures.append(str(exc))
    if changelog is not None:
        try:
            with open(os.path.join(repo, "CHANGELOG.md"), "wb") as fh:
                fh.write(changelog)
        except OSError as exc:
            failures.append(f"CHANGELOG.md: {exc}")
    for rel, stamp in before.items():
        if stamp is not None and rel not in seen and _stamp(repo, rel) != stamp:
            gone = not os.path.lexists(os.path.join(repo, rel))
            fail(rel, f"untracked file {'deleted' if gone else 'rewritten'} during the run, "
                      f"not recoverable here: {path_text(rel)}")
    try:
        for _xy, rel in _changed(repo, "--no-renames"):
            if rel not in seen:
                fail(rel, f"still changed: {path_text(rel)}")
        for rel, stamp in untracked_files(repo, rules or []).items():
            if known and stamp is not None and rel not in before and rel not in seen:
                fail(rel, f"ignored file created during the run, kept: {path_text(rel)}")
    except OSError as exc:
        failures.append(str(exc))
    return failures


def stamp_released_version(backend, version: str) -> dict:
    """Write `version` into the `released` record of every spec that carries `released` without
    one (spec 2613): the specs the promotes carried to the release branch since the previous tag.

    Idempotent: a `released` that already names a version is never rewritten, and a spec without
    `released` (not yet in production) is never stamped. Returns the stamped ids and the ones a
    write refused, so the caller reports them without undoing the tag."""
    from quenching.specs.parse.fields import set_frontmatter_record

    stamped: list[str] = []
    failed: list[dict] = []
    pending: list[tuple[dict, str]] = []
    ids = [row["id"] for row in backend.list_specs()]
    for info in backend.read_specs(ids).values():
        if not info:
            continue
        current = info.get("frontmatter", {}).get("released")
        if not isinstance(current, dict) or not current.get("date") or current.get("version"):
            continue
        merged = {"date": str(current["date"]), "version": version}
        pending.append((info, set_frontmatter_record(info["text"], "released", merged)))
    writer = getattr(backend, "write_specs", None)
    if writer is not None and pending:
        try:
            writer(pending)
            stamped = [str(info["id"]) for info, _ in pending]
        except Exception as exc:  # noqa: BLE001 — the tag stands; the refusal is reported
            failed = [{"id": str(info["id"]), "message": str(exc)} for info, _ in pending]
    else:
        for info, text in pending:
            try:
                backend.write_spec(info, text)
                stamped.append(str(info["id"]))
            except Exception as exc:  # noqa: BLE001 — one refusal never hides the others
                failed.append({"id": str(info["id"]), "message": str(exc)})
    return {"version": version, "stamped": stamped, "failed": failed}


def regenerate_copies(repo: str) -> str | None:
    """Run each step whose guard paths all exist (by default its script); the failing step's
    name, else None."""
    for name, argv, *guard in _REGENERATE_STEPS:
        if not all(os.path.isfile(os.path.join(repo, p)) for p in (guard[0] if guard else argv[:1])):
            continue
        proc = subprocess.run([sys.executable, *argv], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            return f"{name}: {(proc.stderr or proc.stdout).strip()}"
    return None
