"""The portal serves the design build's own projection of the tokens, and names every value through it."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "src" / "bricksmith" / "portal" / "static"
APP = ROOT / "src" / "bricksmith" / "app" / "static"
#: What a colour may be written as: a hexadecimal value, a colour function, or a named colour given to a property.
HEX = r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b"
FUNCTION = r"\b(?:rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch|color|color-mix)\("
NAMED = (
    r"\b(?:color|background|background-color|border(?:-\w+)*|outline|fill|stroke|box-shadow)\s*[:=]\s*[\"']?"
    r"[^;{}\"']*\b(?:white|black|red|green|blue|gr[ae]y|silver|gold|yellow|orange|purple|navy|teal)\b(?![\w-])"
)


def colours(name: str, text: str) -> list[str]:
    """Return the colours ``text`` writes itself; a named colour counts in a sheet, a property's name never."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    if name.endswith(".js"):
        text = re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)
    found = re.findall(f"{HEX}|{FUNCTION}", text)
    if name.endswith(".css"):
        found += re.findall(NAMED, re.sub(r"var\(--[\w-]+\)|--[\w-]+(?=\s*:)", "", text))
    return found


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


def test_no_colour_is_written_outside_the_token_source() -> None:
    files = [
        path
        for root in (STATIC, APP)
        for path in sorted(root.rglob("*"))
        if path.suffix in {".css", ".js", ".html"} and path.name != "tokens.css" and "vendor" not in path.parts
    ]
    assert len(files) > 50
    found = {str(p.relative_to(ROOT)): c for p in files if (c := colours(p.name, p.read_text(encoding="utf-8")))}
    assert found == {}


def test_the_colour_check_finds_every_way_to_write_one() -> None:
    for text in ("a { color: #fff }", "a { background: rgb(0 0 0 / 45%) }", "a { border: 1px solid white }",
                 "a { fill: oklch(0.5 0.1 20) }", ":root { --x: #40403e }"):  # fmt: skip
        assert colours("x.css", text), text
    assert colours("x.js", 'const ink = "#ffffff";')
    for text in ("a { color: var(--red) }", ":root { --green: var(--ok) }", "/* #fff */ a { color: inherit }"):
        assert colours("x.css", text) == [], text
