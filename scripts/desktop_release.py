"""Release helpers for the desktop app: the tag/version guard, checksums, the portable zip and the updater manifest.

Usage: ``python scripts/desktop_release.py <command>``. The workflow in ``.github/workflows/desktop-release.yml`` calls
each command so the logic is tested here instead of living as shell in YAML. Standard library only, no network.

``check-version TAG`` fails unless ``desktop-v<version>`` matches the version in ``tauri.conf.json``.
``checksums DIR`` writes ``SHA256SUMS`` for the files in DIR. ``portable-zip`` zips the release executable with the
notice and the README. ``manifest`` writes the updater's ``latest.json`` from the ``.sig`` files beside the bundles.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from bootstrap import ROOT

CONFIG = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
TAG_PREFIX = "desktop-v"
# Updater platform key -> the bundle suffix that carries its signature.
PLATFORMS = {"linux-x86_64": ".AppImage", "windows-x86_64": "-setup.exe"}


def config_version(config: Path = CONFIG) -> str:
    """Return the app version declared in ``tauri.conf.json``."""
    return str(json.loads(config.read_text(encoding="utf-8"))["version"])


def check_version(tag: str, config: Path = CONFIG) -> str:
    """Return the version when ``tag`` is ``desktop-v<version>`` and matches the config; else raise ``ValueError``."""
    if not tag.startswith(TAG_PREFIX):
        msg = f"tag {tag!r} does not start with {TAG_PREFIX!r}"
        raise ValueError(msg)
    version = tag.removeprefix(TAG_PREFIX)
    declared = config_version(config)
    if version != declared:
        msg = f"tag version {version!r} differs from tauri.conf.json version {declared!r}"
        raise ValueError(msg)
    return version


def write_checksums(directory: Path) -> Path:
    """Write ``SHA256SUMS`` (``<hex>  <name>``, sorted) for every file in ``directory``; the file itself is excluded."""
    files = sorted(p for p in directory.iterdir() if p.is_file() and p.name != "SHA256SUMS")
    lines = [f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}" for path in files]
    out = directory / "SHA256SUMS"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def portable_zip(exe: Path, out: Path, extras: list[Path]) -> Path:
    """Zip the executable and the extra files flat into ``out``."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in [exe, *extras]:
            archive.write(path, path.name)
    return out


def build_manifest(directory: Path, tag: str, repo: str, notes: str = "") -> dict[str, object]:
    """Return the static updater manifest for the signed bundles in ``directory``; raise when none is signed."""
    version = tag.removeprefix(TAG_PREFIX)
    platforms: dict[str, dict[str, str]] = {}
    for platform, suffix in PLATFORMS.items():
        for bundle in sorted(directory.glob(f"*{suffix}")):
            signature = bundle.with_name(bundle.name + ".sig")
            if signature.is_file():
                url = f"https://github.com/{repo}/releases/download/{tag}/{bundle.name}"
                platforms[platform] = {"signature": signature.read_text(encoding="utf-8").strip(), "url": url}
                break
    if not platforms:
        msg = f"no signed bundle (*.sig) found in {directory}"
        raise ValueError(msg)
    pub_date = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"version": version, "notes": notes, "pub_date": pub_date, "platforms": platforms}


def main(argv: list[str] | None = None) -> int:
    """Run one command; a refusal prints its reason and returns 1."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-version", help="the tag must be desktop-v<version> of tauri.conf.json")
    check.add_argument("tag")
    sums = sub.add_parser("checksums", help="write SHA256SUMS for a directory")
    sums.add_argument("directory", type=Path)
    zipper = sub.add_parser("portable-zip", help="zip the executable with the notice and the README")
    zipper.add_argument("--exe", type=Path, required=True)
    zipper.add_argument("--out", type=Path, required=True)
    zipper.add_argument("extras", nargs="*", type=Path)
    manifest = sub.add_parser("manifest", help="write latest.json from the signed bundles in a directory")
    manifest.add_argument("directory", type=Path)
    manifest.add_argument("--tag", required=True)
    manifest.add_argument("--repo", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "check-version":
            print(check_version(args.tag))
        elif args.command == "checksums":
            print(write_checksums(args.directory))
        elif args.command == "portable-zip":
            print(portable_zip(args.exe, args.out, args.extras))
        else:
            out = args.directory / "latest.json"
            out.write_text(json.dumps(build_manifest(args.directory, args.tag, args.repo), indent=2) + "\n", "utf-8")
            print(out)
    except (ValueError, OSError, KeyError) as exc:
        print(f"desktop_release: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
