"""The operation scripts share one repository root and every entry point declares its lifecycle."""

from __future__ import annotations

import re
from pathlib import Path

import bootstrap
import changelog

SCRIPTS = Path(bootstrap.__file__).resolve().parent
ROW = re.compile(r"^\|\s*`(?P<name>[^`]+)`\s*\|.*\|\s*(?P<state>active|archived)\s*\|\s*$")


def test_changelog_takes_its_root_from_the_shared_bootstrap() -> None:
    assert changelog.ROOT is bootstrap.ROOT


def test_every_entry_point_declares_a_lifecycle_in_the_registry() -> None:
    lifecycle = (SCRIPTS / "registry.md").read_text(encoding="utf-8").split("## Inventory")[0]
    declared = {m["name"] for line in lifecycle.splitlines() if (m := ROW.match(line))}
    entry_points = {p.name for p in SCRIPTS.iterdir() if p.suffix in {".py", ".sh"} and not p.name.startswith("_")}
    assert entry_points - declared == set()
