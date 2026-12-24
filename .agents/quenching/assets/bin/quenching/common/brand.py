"""The portal's brand: `shared.portal.brand.{logo,name,accent}` read, checked and turned into CSS.

The portal serves what `read` accepts and `cq doctor` prints the `problems` it found, so both say the
same thing about a refused value. The logo is one declared file inside the repository: an SVG or a
PNG, by extension and by content, of at most `MAX_LOGO` bytes, whose real path does not leave the
root. The accent reaches the page as generated CSS, so it is matched against `ACCENT` here again,
whatever wrote the configuration file."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from quenching.common.config import load_config, namespace

MAX_LOGO = 256 * 1024
TYPES = {".svg": "image/svg+xml", ".png": "image/png"}
ACCENT = re.compile(r"#[0-9a-fA-F]{6}")
KEY = "shared.portal.brand"
CHROME = "#272525"
TEXT_RATIO = 4.5


@dataclass(frozen=True)
class Brand:
    """What the portal may show: `logo` holds the bytes, empty when none is served."""

    name: str
    accent: str = ""
    logo: bytes = b""
    logo_type: str = ""
    declared: bool = False
    problems: list[str] = field(default_factory=list)


def _encodable(text: str) -> bool:
    """False for a lone surrogate, which JSON spells and no page or terminal can receive."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _logo(root: str, declared: object) -> tuple[bytes, str, str]:
    """`(bytes, content type, "")` of the declared logo, or `(b"", "", why it is refused)`."""
    key = f"{KEY}.logo"
    if not isinstance(declared, str) or not declared.strip():
        return b"", "", f"{key} takes a repo-relative path"
    if "\0" in declared or not _encodable(declared):
        return b"", "", f"{key} takes a path without null characters or lone surrogates"
    kind = TYPES.get(os.path.splitext(declared)[1].lower())
    if kind is None:
        return b"", "", f"{key}: {declared} is not an .svg or .png file"
    home = os.path.realpath(root)
    path = os.path.realpath(os.path.join(home, declared))
    if os.path.isabs(declared) or not path.startswith(home + os.sep):
        return b"", "", f"{key}: {declared} is outside the repository"
    if not os.path.isfile(path):
        return b"", "", f"{key}: {declared} does not exist"
    try:
        with open(path, "rb") as stream:
            data = stream.read(MAX_LOGO + 1)
    except OSError as exc:
        return b"", "", f"{key}: {declared} cannot be read ({exc.strerror})"
    if len(data) > MAX_LOGO:
        return b"", "", f"{key}: {declared} is larger than {MAX_LOGO // 1024} KB"
    is_png = data.startswith(b"\x89PNG\r\n\x1a\n")
    if is_png if kind == TYPES[".svg"] else not is_png:
        return b"", "", f"{key}: the content of {declared} does not match its extension"
    if kind == TYPES[".svg"] and b"<svg" not in data:
        return b"", "", f"{key}: the content of {declared} does not match its extension"
    return data, kind, ""


def read(root: str) -> Brand:
    """The brand the repository at `root` declares, every refused value left out and explained."""
    fallback = os.path.basename(os.path.normpath(root)) or root
    portal = namespace(load_config(root, detect_provider_info=False), "shared").get("portal")
    block = portal.get("brand") if isinstance(portal, dict) else None
    if block is None:
        return Brand(fallback)
    if not isinstance(block, dict):
        return Brand(fallback, declared=True, problems=[f"{KEY} takes an object"])
    problems = []
    name, accent = block.get("name"), block.get("accent")
    if name is not None and not (isinstance(name, str) and name.strip()):
        problems.append(f"{KEY}.name takes a non-empty string")
        name = None
    elif name is not None and not _encodable(name):
        problems.append(f"{KEY}.name takes text without lone surrogates")
        name = None
    if accent is not None and not (isinstance(accent, str) and ACCENT.fullmatch(accent)):
        problems.append(f"{KEY}.accent takes a color like #2456d6")
        accent = None
    logo, kind = b"", ""
    if block.get("logo") is not None:
        logo, kind, why = _logo(root, block["logo"])
        if why:
            problems.append(why)
    return Brand(name.strip() if name else fallback, (accent or "").lower(), logo, kind, True, problems)


def line(brand: Brand) -> str:
    """The doctor's one line about a declared brand."""
    if brand.problems:
        return "portal brand: " + "; ".join(brand.problems)
    logo = f"logo of {len(brand.logo)} byte(s)" if brand.logo else "no logo"
    return f"portal brand: {brand.name}, {logo}, accent {brand.accent or 'default'}"


# ── color ────────────────────────────────────────────────────────────────────────────────
def _rgb(color: str) -> tuple[int, ...]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _luminance(color: str) -> float:
    parts = [c / 255 for c in _rgb(color)]
    red, green, blue = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: str, other: str) -> float:
    """The WCAG contrast ratio of two `#rrggbb` colors."""
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _mix(color: str, into: str, share: float) -> str:
    """`color` with `share` of `into` in it."""
    return "#" + "".join(f"{round(a + (b - a) * share):02x}" for a, b in zip(_rgb(color), _rgb(into)))


def text_over(color: str) -> str:
    """The first of white, graphite and black that reads over `color`; black always does when white
    does not."""
    return next(c for c in ("#ffffff", CHROME, "#000000") if contrast(c, color) >= TEXT_RATIO)


def _toward(color: str, into: str, over: str) -> str:
    """`color` moved toward `into` only as far as it needs to read over `over`."""
    for step in range(21):
        moved = _mix(color, into, step / 20)
        if contrast(moved, over) >= TEXT_RATIO:
            return moved
    return into


def css(accent: str) -> str:
    """The stylesheet that replaces the accent tokens of `portal.css`; empty of rules without one."""
    if not ACCENT.fullmatch(accent):
        return "/* no shared.portal.brand.accent: the default accent of portal.css applies */\n"
    chrome = _toward(accent, "#ffffff", CHROME)

    def tokens(surface: str, ink: str, soft: float) -> str:
        tint = _mix(surface, accent, soft)
        return (f"--accent-ink: {_toward(accent, ink, surface)}; --accent-soft: {tint}; "
                f"--on-accent-soft: {_toward(accent, ink, tint)}; --accent-pale: {_mix(surface, accent, soft * 2)};")

    return (f":root {{ --primary: {accent}; --on-primary: {text_over(accent)}; --accent-chrome: {chrome}; "
            f"--on-accent-chrome: {text_over(chrome)}; {tokens('#ffffff', '#000000', 0.18)} }}\n"
            f':root[data-theme="dark"] {{ {tokens("#3d3d3d", "#ffffff", 0.25)} }}\n')
