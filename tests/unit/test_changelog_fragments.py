"""The repository's own changelog fragments are valid, and Unreleased keeps no loose bullets."""

from __future__ import annotations

from pathlib import Path

import changelog
import pytest

pytestmark = pytest.mark.docs

ROOT = Path(__file__).resolve().parents[2]


def test_repository_fragments_are_valid() -> None:
    fragments, findings = changelog.load(ROOT)
    assert findings == []
    assert fragments


def test_unreleased_section_holds_no_bullets() -> None:
    lines = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("\n")
    start = lines.index("## Unreleased")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    assert [line for line in lines[start:end] if line.startswith("- ")] == []
