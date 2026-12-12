"""The shipped pack: the six router skills exist as package data and lint clean against the real CLI."""

from __future__ import annotations

from bricksmith.agentpack import lint_pack, shipped_pack

SKILLS = {
    "bricksmith-deploy-review",
    "bricksmith-diagnose",
    "bricksmith-panel-check",
    "bricksmith-registry",
    "bricksmith-run",
    "bricksmith-sustain",
}


def test_shipped_pack_holds_the_six_skills() -> None:
    pack = shipped_pack()
    assert {path.parent.name for path in pack.glob("*/SKILL.md")} == SKILLS


def test_shipped_pack_lints_clean() -> None:
    report = lint_pack(shipped_pack())
    assert report.findings == ()
    assert report.files == 21
