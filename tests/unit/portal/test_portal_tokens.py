"""The portal serves the design build's own projection of the tokens, and names every value through it."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "src" / "bricksmith" / "portal" / "static"
APP = ROOT / "src" / "bricksmith" / "app" / "static"
#: What a colour may be written as: a hexadecimal value, a colour function, or one of the named colours of CSS.
#: `transparent` and `currentcolor` are no colour of their own.
HEX = r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b"
FUNCTION = r"\b(?:rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch|color|color-mix)\("
NAMES = frozenset(
    re.findall(
        r"\w+",
        """
    aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood
    cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod
    darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon
    darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray
    dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green
    greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon
    lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
    lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen magenta
    maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen
    mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite navy oldlace olive
    olivedrab orange orangered orchid palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru
    pink plum powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen
    seashell sienna silver skyblue slateblue slategray slategrey snow springgreen steelblue tan teal thistle tomato
    turquoise violet wheat white whitesmoke yellow yellowgreen
    """,
    )
)
#: A property, key, attribute or variable that holds a colour, by its name: `fill`, `borderTopColor`, `text-shadow`.
HOLDER = r"[\w-]*(?:colou?r|background|fill|stroke|shadow|border|outline|gradient)[\w-]*"
STRING = r"\"[^\"\n]*\"|'[^'\n]*'|`[^`$]*`"
#: The names that are also the words of a light: a state, unless a constant holds the word by itself.
LIGHTS = frozenset({"red", "yellow", "green"})


def _named(value: str) -> list[str]:
    """Return the named colours among the words of a CSS value; a custom property's name is no colour."""
    words = re.findall(r"(?<![\w-])[a-zA-Z]+(?![\w(-])", re.sub(r"--[\w-]+|url\([^)]*\)|\"[^\"]*\"", " ", value))
    return [word for word in words if word.lower() in NAMES]


def _in_sheet(css: str) -> list[str]:
    """Return the named colours in the values of a sheet, never the ones in a selector or a property's name."""
    return [name for value in re.findall(r"[\w-]+\s*:([^;{}]*)(?=[;}]|$)", css) for name in _named(value)]


def _expression(text: str) -> str:
    """Return the start of ``text`` that is one value: to the comma, semicolon, bracket or line end that closes it."""
    if attribute := re.match(rf"\s*(?:{STRING})(?=[\s/>])", text):
        return attribute[0]
    depth, at = 0, 0
    while at < len(text):
        if quoted := re.compile(STRING).match(text, at):
            at = quoted.end()
            continue
        letter = text[at]
        depth += (letter in "([{") - (letter in ")]}")
        if depth < 0 or (depth == 0 and letter in ",;>\n"):
            break
        at += 1
        if depth == 0 and letter == "}" and text.startswith("${"):
            break
    return text[:at]


def _in_script(text: str) -> list[str]:
    """Return the named colours a script or a page gives to something that holds a colour.

    A word such as ``"red"`` is also the name of a light, so it counts only as the value of a :data:`HOLDER` (a key, an
    attribute, an assignment, a ``setAttribute``) or inside a declaration written as text (``"color: red"``).
    """
    found = []
    for given in re.finditer(rf"(?<![\w-]){HOLDER}[\"']?(?:\s*[:=](?![=>])|\s*,(?=\s*[\"'`]))", text, re.IGNORECASE):
        value = _expression(text[given.end() :])
        # what a value is compared with, or looked up by, is a word and not a colour
        value = re.sub(rf"[=!]==?\s*(?:{STRING})|(?:{STRING})\s*[=!]==?|(?<=[\w)\]])\[(?:{STRING})\]", " ", value)
        found += [name for quoted in re.findall(STRING, value) for name in _named(quoted[1:-1])]
    for quoted in re.findall(STRING, text):
        for value in re.findall(rf"(?<![\w-]){HOLDER}\s*:([^;:]*)", quoted[1:-1], re.IGNORECASE):
            found += _named(value)
    for sheet in re.findall(r"<style[^>]*>(.*?)</style>", text, re.DOTALL):
        found += _in_sheet(sheet)
    return found


def _held(text: str) -> list[str]:
    """Return the named colours a script holds in a text of their own: in a constant, a list or an argument of a call.

    Nothing here says the text is a colour, so the name of a light counts only when a constant holds it by itself; a
    text that is compared with or looked up by is a word.
    """
    text = re.sub(rf"[=!]==?\s*(?:{STRING})|(?:{STRING})\s*[=!]==?|(?<=[\w)\]])\[(?:{STRING})\]", " ", text)
    constants = re.findall(rf"\b(?:const|let|var)\s+[\w$]+\s*=\s*({STRING})", text)
    found = [value[1:-1] for value in constants if value[1:-1].lower() in LIGHTS]
    return found + [v[1:-1] for v in re.findall(STRING, text) if v[1:-1].lower() in NAMES - LIGHTS]


def colours(name: str, text: str) -> list[str]:
    """Return the colours ``text`` writes itself, in the sheet, script or page called ``name``."""
    text = re.sub(r"/\*.*?\*/|<!--.*?-->", "", text, flags=re.DOTALL)
    if name.endswith(".js"):
        text = re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)
    if name.endswith(".css"):
        return re.findall(f"{HEX}|{FUNCTION}", text) + _in_sheet(text)
    # the two readings of a script see the same colour, so it counts once
    named = Counter(_in_script(text)) | Counter(_held(text) if name.endswith(".js") else [])
    return re.findall(f"{HEX}|{FUNCTION}", text) + list(named.elements())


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
                 "a { fill: oklch(0.5 0.1 20) }", ":root { --x: #40403e }", ":root { --x: crimson }",
                 "a { background: linear-gradient(var(--a), Tomato) }"):  # fmt: skip
        assert colours("x.css", text), text
    for text in ("a { color: var(--red) }", ":root { --green: var(--ok) }", "/* #fff */ a { color: inherit }",
                 ".red, .tan:hover { white-space: nowrap; background: transparent }",
                 "a { color: currentColor }"):  # fmt: skip
        assert colours("x.css", text) == [], text


@pytest.mark.parametrize("name", sorted(NAMES))
def test_the_colour_check_knows_every_named_colour(name: str) -> None:
    assert colours("x.css", f"a {{ outline: 2px solid {name} }}") == [name]
    assert colours("x.js", f'const style = {{ color: "{name}" }};') == [name]
    assert colours("x.html", f'<rect fill="{name}" />') == [name]


@pytest.mark.parametrize(
    "text",
    [
        'const ink = "#ffffff";',
        'el.style.backgroundColor = "white";',
        'el.style.border = on ? "1px solid peru" : "";',
        "const o = { itemStyle: { color: late ? t.red : 'tomato' } };",
        'const o = { color: [t.accent, "plum"] };',
        "const colour = { 0: t.surface, 1: `snow` };",
        'el.setAttribute("stroke", "navy");',
        'html`<rect class="bar" fill=${on ? "gold" : t.bar} />`',
        'const css = "display: flex; color: linen";',
        'const LATE = "tomato";',
        'const LATE = "red";',
        'const INKS = ["plum", "x"];',
        'draw(context, "navy");',
    ],
)
def test_the_colour_check_reads_scripts(text: str) -> None:
    assert len(colours("x.js", text)) == 1


@pytest.mark.parametrize(
    "text",
    [
        '<p style="color: teal">',
        "<style>a { color: teal }</style>",
        '<meta name="theme-color" content="x"><path stroke="teal">',
    ],
)
def test_the_colour_check_reads_pages(text: str) -> None:
    assert colours("x.html", text) == ["teal"]


@pytest.mark.parametrize(
    "text",
    [
        'const LIGHTS = { red: "red", warning: "yellow" };',
        'const o = { color: light === "red" ? t.red : t.green };',
        'const o = { color: colours["red"], name: "red" };',
        'html`<rect fill=${t.bar} class="red" />`',
        'html`<p title="border">The red limit, in snow and linen</p>`',
        'const o = { fill: "none", stroke: "currentColor", color: "transparent" };',
        'const help = "green up to: 3, red beyond: 4";',
        'const LIST = ["name", "red", "yellow"]; count("green"); const late = tone === "red";',
        'const tone = found ? "plum-coloured" : "";',
    ],
)
def test_the_colour_check_leaves_ordinary_words(text: str) -> None:
    assert colours("x.js", text) == []


def test_figures_and_titles_keep_the_sizes_of_the_brand_standard() -> None:
    tokens = (STATIC / "tokens.css").read_text(encoding="utf-8")
    sizes = {name: re.findall(rf"--design-text-size-{name}: (\d+)px", tokens) for name in ("figure", "title")}
    assert sizes == {"figure": ["26"], "title": ["28"]}
    written = {}
    for sheet in [*STATIC.rglob("*.css"), APP / "app.css"]:
        css = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.DOTALL)
        for selector, size in re.findall(r"([^{}]*(?:\.kpi-value|\bh1))\s*\{[^}]*?font-size:\s*(\d+)px", css):
            written[f"{sheet.name}: {selector.strip()}"] = int(size)
    assert len(written) > 5
    assert {rule: size for rule, size in written.items() if not 24 <= size <= 30} == {}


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
