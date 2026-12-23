"""The portal serves the design build's own projection of the tokens, and names every value through it."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "src" / "bricksmith" / "portal" / "static"


def test_the_served_tokens_are_the_design_build_projection() -> None:
    built = (ROOT / ".design" / "build" / "tokens.css").read_text(encoding="utf-8")
    assert (STATIC / "tokens.css").read_text(encoding="utf-8") == built, (
        "copy .design/build/tokens.css to src/bricksmith/portal/static/tokens.css after `cq design build`"
    )


def test_every_token_a_stylesheet_names_exists() -> None:
    declared = set(re.findall(r"(--design-[\w-]+):", (STATIC / "tokens.css").read_text(encoding="utf-8")))
    for sheet in STATIC.rglob("*.css"):
        named = set(re.findall(r"var\((--design-[\w-]+)", sheet.read_text(encoding="utf-8")))
        assert named <= declared, f"{sheet.name}: {sorted(named - declared)}"
