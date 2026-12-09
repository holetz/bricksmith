"""Changelog fragments: one Markdown file per unreleased change, rendered into CHANGELOG.md at release.

Parallel branches that each add a file under ``changelog.d/`` never touch the same lines, so the pull requests
merge without conflicts (an edit to the top of ``## Unreleased`` always conflicted).

A fragment is ``changelog.d/<name>.md`` or ``changelog.d/<name>.security.md`` holding one entry: the bullet text
without its leading ``- ``, continuation lines unindented. ``<name>`` is lowercase ``[a-z0-9-]``; a leading integer
(the spec id) orders entries, newest first. Security entries render first, entries without an id follow by name.

    python scripts/changelog.py check             # validate every fragment (exit 1 lists findings)
    python scripts/changelog.py render            # print the bullet list the fragments make
    python scripts/changelog.py release 0.1.0     # preview the release section; --apply writes it and
                                                  # deletes the consumed fragments
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bootstrap import ROOT

if TYPE_CHECKING:
    from pathlib import Path

FRAGMENTS = "changelog.d"
CHANGELOG = "CHANGELOG.md"
NAME = re.compile(r"^(?P<stem>[a-z0-9][a-z0-9-]*)(?P<security>\.security)?\.md$")
VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")
LEADING_ID = re.compile(r"^(\d+)(?:-|$)")
RESERVED = {"README.md"}


@dataclass(frozen=True)
class Fragment:
    """One validated fragment file."""

    path: Path
    security: bool
    lines: tuple[str, ...]

    @property
    def sort_key(self) -> tuple[int, int, int, str]:
        """Security first, then entries with a leading id (newest first), then by name."""
        match = LEADING_ID.match(self.path.name)
        number = int(match.group(1)) if match else 0
        return (0 if self.security else 1, 0 if match else 1, -number, self.path.name)

    def bullet(self) -> str:
        """Return the entry as a Markdown bullet with two-space continuation lines."""
        head, *rest = self.lines
        return "\n".join([f"- {head}", *(f"  {line}" if line else "" for line in rest)])


def fragment_files(root: Path) -> list[Path]:
    """Return the files under ``changelog.d`` that are fragments (the README and dotfiles are not)."""
    directory = root / FRAGMENTS
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.iterdir() if p.is_file() and p.name not in RESERVED and not p.name.startswith(".")
    )


def problems(path: Path, text: str) -> list[str]:
    """Return the findings for one fragment's name and text."""
    found: list[str] = []
    if not NAME.match(path.name):
        found.append(f"{path.name}: the name must be lowercase [a-z0-9-] and end in .md or .security.md")
    body = text.rstrip("\n")
    if not body.strip():
        return [*found, f"{path.name}: the fragment is empty"]
    lines = body.split("\n")
    if lines[0].lstrip().startswith(("- ", "* ")) or lines[0] != lines[0].lstrip():
        found.append(f"{path.name}: write the entry text without a leading bullet marker or indent")
    if any(not line.strip() for line in lines):
        found.append(f"{path.name}: one fragment is one entry, with no blank line inside")
    if any("\t" in line or line != line.rstrip() for line in lines):
        found.append(f"{path.name}: no tabs or trailing whitespace")
    return found


def load(root: Path) -> tuple[list[Fragment], list[str]]:
    """Return the fragments in render order and every finding."""
    fragments: list[Fragment] = []
    findings: list[str] = []
    seen: dict[str, str] = {}
    for path in fragment_files(root):
        text = path.read_text(encoding="utf-8")
        issues = problems(path, text)
        findings.extend(issues)
        match = NAME.match(path.name)
        if issues or match is None:
            continue
        body = text.rstrip("\n")
        if body in seen:
            findings.append(f"{path.name}: the same entry already exists in {seen[body]}")
            continue
        seen[body] = path.name
        fragments.append(Fragment(path, security=match.group("security") is not None, lines=tuple(body.split("\n"))))
    return sorted(fragments, key=lambda f: f.sort_key), findings


def render(fragments: list[Fragment]) -> str:
    """Return the bullet list the fragments make, one bullet per fragment."""
    return "\n".join(fragment.bullet() for fragment in fragments) + "\n" if fragments else ""


def release_text(changelog: str, version: str, bullets: str) -> str:
    """Insert ``## <version>`` below ``## Unreleased`` (before the next release heading, or at the end)."""
    lines = changelog.split("\n")
    if any(line == f"## {version}" for line in lines):
        msg = f"{CHANGELOG} already has a ## {version} section"
        raise ValueError(msg)
    try:
        start = lines.index("## Unreleased")
    except ValueError:
        msg = f"{CHANGELOG} has no ## Unreleased section"
        raise ValueError(msg) from None
    following = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), None)
    cut = len(lines) if following is None else following
    while cut > start + 1 and not lines[cut - 1].strip():
        cut -= 1
    section = ["", f"## {version}", "", *bullets.rstrip("\n").split("\n")]
    tail = [""] if following is None else ["", *lines[following:]]
    return "\n".join([*lines[:cut], *section, *tail])


def release(root: Path, version: str, fragments: list[Fragment], *, apply: bool) -> int:
    """Preview the release section, or with ``apply`` write it and delete the consumed fragments."""
    if not VERSION.match(version):
        print(f"{version!r} is not a version like 1.2.3", file=sys.stderr)
        return 1
    if not fragments:
        print(f"no fragments under {FRAGMENTS}/ to release", file=sys.stderr)
        return 1
    changelog = root / CHANGELOG
    try:
        updated = release_text(changelog.read_text(encoding="utf-8"), version, render(fragments))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if not apply:
        sys.stdout.write(f"## {version}\n\n{render(fragments)}")
        print(
            f"preview only: pass --apply to write {CHANGELOG} and delete {len(fragments)} fragment(s)", file=sys.stderr
        )
        return 0
    changelog.write_text(updated, encoding="utf-8")
    for fragment in fragments:
        fragment.path.unlink()
    print(f"released {version}: {len(fragments)} fragment(s) moved into {CHANGELOG}")
    return 0


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """Run one verb; return its exit code."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="validate every fragment")
    sub.add_parser("render", help="print the bullets the fragments make")
    parser_release = sub.add_parser("release", help="build the release section (preview unless --apply)")
    parser_release.add_argument("version")
    parser_release.add_argument("--apply", action="store_true", help="write CHANGELOG.md and delete the fragments")
    args = parser.parse_args(argv)

    fragments, findings = load(root)
    for finding in findings:
        print(finding, file=sys.stderr)
    if findings:
        return 1
    if args.command == "release":
        return release(root, args.version, fragments, apply=args.apply)
    if args.command == "render":
        sys.stdout.write(render(fragments))
    else:
        print(f"{len(fragments)} fragment(s) valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
