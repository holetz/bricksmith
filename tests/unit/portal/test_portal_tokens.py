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


def unused(sheets: list[str], scripts: str, promised: str) -> list[str]:
    """Return the classes no script writes and the custom properties nothing reads.

    A class built from a prefix (``"tone-" + tone``) counts as written by its prefix. A property the guide promises to
    a project's own screens (``promised``) stays, read here or not.
    """
    css = re.sub(r"/\*.*?\*/", "", "\n".join(sheets), flags=re.DOTALL)
    dead = []
    for name in sorted(set(re.findall(r"\.([a-zA-Z][\w-]*)", " ".join(re.findall(r"([^{}]+)\{", css))))):
        prefixes = [name[: i + 1] for i, letter in enumerate(name) if letter == "-"]
        built = any(re.search(rf"(?<![\w-]){re.escape(p)}(?:[\"'`]|\$\{{)", scripts) for p in prefixes)
        if not built and not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", scripts):
            dead.append(f".{name}")
    for name in sorted(set(re.findall(r"(?<![\w-])(--[a-z][\w-]*)\s*:", css))):
        prefix = re.sub(r"\d+$", "", name)
        read = re.search(rf"(?<![\w-]){name}(?![\w-])(?!\s*:)", css + scripts) or f'"{prefix}" +' in scripts
        if not read and f"`{name}`" not in promised:
            dead.append(name)
    return dead


def _text(paths: list[Path]) -> list[str]:
    return [p.read_text(encoding="utf-8") for p in sorted(paths) if p.name != "tokens.css" and "vendor" not in p.parts]


def test_no_rule_and_no_property_is_left_that_nothing_uses() -> None:
    guide = (ROOT / "docs" / "how-to" / "portal-screens.md").read_text(encoding="utf-8")
    shell = "\n".join([*_text(list(STATIC.rglob("*.js"))), *_text(list((STATIC.parent).glob("*.py")))])
    assert unused(_text(list(STATIC.rglob("*.css"))), shell, guide) == []
    pages = "\n".join(_text([*APP.rglob("*.js"), *APP.rglob("*.html"), STATIC / "screens" / "monitoring.js"]))
    assert unused(_text(list(APP.rglob("*.css"))), pages, "") == []


def test_the_sweep_sees_a_dead_rule_and_a_dead_property() -> None:
    sheet = ":root { --old: 1px; --kept: 2px; --promised: 3px } .gone { top: var(--kept) } .tone-ok { top: 0 }"
    assert unused([sheet], 'const c = "tone-" + tone;', "`--promised`") == [".gone", "--old"]


def test_a_screen_s_rules_reach_no_other_screen() -> None:
    # The sheets of the screens already opened stay loaded, so a rule for a class that another sheet styles too would
    # make a screen look different by the way a person came to it.
    def selectors(path: Path) -> list[str]:
        css = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        found = [
            part.strip() for block in re.findall(r"([^{}]+)\{", css) if "@" not in block for part in block.split(",")
        ]
        return [part for part in found if not part.startswith(".screen[data-panel=")]

    sheets = {p: selectors(p) for p in [*(STATIC / "screens").rglob("*.css"), STATIC / "portal.css", APP / "app.css"]}
    styled = {p: set(re.findall(r"\.([a-zA-Z][\w-]*)", " ".join(found))) for p, found in sheets.items()}
    leaks = [
        f"{path.name}: {selector}"
        for path, found in sheets.items()
        if path.parent.name != "static"
        for selector in found
        if (first := re.match(r"\.([a-zA-Z][\w-]*)", selector))
        and any(first[1] in names for other, names in styled.items() if other != path)
    ]
    assert leaks == []
