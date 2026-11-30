"""Refresh or check the interface libraries vendored under ``src/bricksmith/app/static/vendor/``.

The monitoring app page has no JavaScript build step (decision 0028): its two libraries are plain files shipped in
the wheel. ``manifest.json`` beside them pins each file's package, version, tarball member and SHA-256.

    uv run python scripts/vendor_app_assets.py            # download the pinned versions and verify the manifest
    uv run python scripts/vendor_app_assets.py --check    # verify the files already on disk (no network)
    uv run python scripts/vendor_app_assets.py --bump htm=3.1.1 echarts=6.1.0   # re-pin, then rewrite the manifest
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import tarfile
import urllib.request
from pathlib import Path

VENDOR = Path(__file__).resolve().parent.parent / "src" / "bricksmith" / "app" / "static" / "vendor"
MANIFEST = VENDOR / "manifest.json"
REGISTRY = "https://registry.npmjs.org"


def sha256(data: bytes) -> str:
    """Return the hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def load() -> dict:
    """Read the committed manifest."""
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def check_files(manifest: dict, root: Path = VENDOR) -> list[str]:
    """Return one problem per manifest file that is missing or differs from its pinned SHA-256."""
    problems = []
    for entry in manifest["files"]:
        path = root / entry["file"]
        if not path.is_file():
            problems.append(f"{entry['file']}: missing")
        elif sha256(path.read_bytes()) != entry["sha256"]:
            problems.append(f"{entry['file']}: SHA-256 differs from the manifest")
    return problems


def tarball(package: str, version: str) -> bytes:
    """Download the npm tarball of ``package@version``."""
    name = package.rsplit("/", 1)[-1]
    url = f"{REGISTRY}/{package}/-/{name}-{version}.tgz"
    with urllib.request.urlopen(url, timeout=120) as reply:  # noqa: S310 - the pinned npm registry
        return reply.read()


def member(archive: bytes, path: str) -> bytes:
    """Return the bytes of ``package/<path>`` inside an npm tarball."""
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        found = tar.extractfile(f"package/{path}")
        if found is None:
            message = f"package/{path} is not in the tarball"
            raise SystemExit(message)
        return found.read()


def refresh(manifest: dict, *, rewrite: bool) -> list[str]:
    """Download every pinned file, write it, and verify (or, with ``rewrite``, record) its SHA-256."""
    problems = []
    cache: dict[tuple[str, str], bytes] = {}
    for entry in manifest["files"]:
        key = (entry["package"], entry["version"])
        if key not in cache:
            cache[key] = tarball(*key)
        data = member(cache[key], entry["member"])
        digest = sha256(data)
        if rewrite:
            entry["sha256"] = digest
        elif digest != entry["sha256"]:
            problems.append(f"{entry['file']}: downloaded SHA-256 {digest} differs from the manifest")
            continue
        (VENDOR / entry["file"]).write_bytes(data)
    if rewrite:
        MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return problems


def main(argv: list[str] | None = None) -> int:
    """Run the refresh or the check; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="verify the files on disk only")
    parser.add_argument("--bump", nargs="+", metavar="PACKAGE=VERSION", help="re-pin packages and rewrite the manifest")
    args = parser.parse_args(argv)
    manifest = load()
    if args.check:
        problems = check_files(manifest)
    else:
        if args.bump:
            pins = dict(item.split("=", 1) for item in args.bump)
            for entry in manifest["files"]:
                entry["version"] = pins.get(entry["package"], entry["version"])
        problems = refresh(manifest, rewrite=bool(args.bump))
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
