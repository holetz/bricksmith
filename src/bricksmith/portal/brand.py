"""The portal's brand, ``[portal.brand]``: a logo, a name and an accent, checked and turned into CSS.

The package carries no brand: a project declares its own. The logo is one declared file inside the project (an SVG or a
PNG, by extension and by content, of at most :data:`MAX_LOGO` bytes, whose real path does not leave the project), read
once when the portal starts and served at a fixed route, so no request names a path. The accent reaches the page as a
generated stylesheet (the content security policy allows no inline style) with the variants the shell needs, each moved
toward black or white only as far as it takes for its text pairs to reach 4.5:1 in both themes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

MAX_LOGO = 256 * 1024
TYPES = {".svg": "image/svg+xml", ".png": "image/png"}
ACCENT = re.compile(r"#[0-9a-fA-F]{6}")
KEYS = ("logo", "name", "accent")
TEXT_RATIO = 4.5
_WHERE = "bricksmith.toml: [portal.brand]"
_PNG = b"\x89PNG\r\n\x1a\n"

# The surfaces and inks of the design tokens the derived colours are read over (a test holds them to tokens.json).
GRAPHITE = "#272525"
LIGHT_SURFACES = ("#ffffff", "#f2f2f2", "#f7f7f7")  # card, content, card head
LIGHT_INKS = ("#272525", "#525252")  # text, muted
DARK_SURFACES = ("#3d3d3d", "#333333", "#454545")
DARK_INKS = ("#ffffff", "#d9d9d9")


@dataclass(frozen=True)
class BrandConfig:
    """The values ``[portal.brand]`` declares; ``None`` keeps the default."""

    logo: str | None = None
    name: str | None = None
    accent: str | None = None


@dataclass(frozen=True)
class Logo:
    """The declared logo's bytes and content type."""

    data: bytes
    media_type: str


def _refuse(reason: str) -> ConfigError:
    return ConfigError(f"{_WHERE} {reason}")


def parse(table: object) -> BrandConfig:
    """Check the shape of the ``[portal.brand]`` table; the logo file itself is read by :func:`read_logo`."""
    if table is None:
        return BrandConfig()
    if not isinstance(table, dict):
        msg = "must be a table"
        raise _refuse(msg)
    unknown = sorted(set(table) - set(KEYS))
    if unknown:
        msg = f"has unknown keys: {', '.join(unknown)} (known: {', '.join(KEYS)})"
        raise _refuse(msg)
    values: dict[str, str] = {}
    for key in KEYS:
        value = table.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            msg = f"{key} must be a non-empty string without null characters"
            raise _refuse(msg)
        values[key] = value.strip()
    accent = values.get("accent")
    if accent is not None:
        if not ACCENT.fullmatch(accent):
            msg = "accent must be a colour written #rrggbb"
            raise _refuse(msg)
        values["accent"] = accent.lower()
    logo = values.get("logo")
    if logo is not None and not logo.lower().endswith(tuple(TYPES)):
        msg = f"logo {logo!r} is not an .svg or .png file"
        raise _refuse(msg)
    return BrandConfig(**values)


def read_logo(project: Path, declared: str) -> Logo:
    """Read the declared logo of ``project``, refusing anything but a small SVG or PNG that stays inside it."""
    named = f"logo {declared!r}"
    media_type = TYPES.get(declared[declared.rfind(".") :].lower())
    if media_type is None or "\0" in declared:
        msg = f"{named} is not an .svg or .png file"
        raise _refuse(msg)
    try:
        home = project.resolve()
        path = (home / declared).resolve()
        if declared.startswith(("/", "\\")) or not path.is_relative_to(home):
            msg = f"{named} is outside the project"
            raise _refuse(msg)
        if not path.is_file():
            msg = f"{named} is not a file of the project"
            raise _refuse(msg)
        with path.open("rb") as stream:
            data = stream.read(MAX_LOGO + 1)
    except (OSError, RuntimeError, ValueError) as error:
        msg = f"{named} cannot be read ({type(error).__name__})"
        raise _refuse(msg) from None
    if len(data) > MAX_LOGO:
        msg = f"{named} is larger than {MAX_LOGO // 1024} KB"
        raise _refuse(msg)
    png = data.startswith(_PNG)
    if (media_type == "image/png") != png or (not png and b"<svg" not in data):
        msg = f"the content of {named} does not match its extension"
        raise _refuse(msg)
    return Logo(data, media_type)


# ---- colour ------------------------------------------------------------------------------------------------------


def _rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def _luminance(colour: str) -> float:
    # sRGB to linear light, as WCAG 2 writes it
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in _rgb(colour))]  # noqa: PLR2004
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(one: str, other: str) -> float:
    """Return the WCAG contrast ratio of two ``#rrggbb`` colours."""
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _mix(colour: str, into: str, share: float) -> str:
    """Return ``colour`` with ``share`` of ``into`` in it."""
    return "#" + "".join(f"{round(a + (b - a) * share):02x}" for a, b in zip(_rgb(colour), _rgb(into), strict=True))


def text_over(colour: str) -> str:
    """Return the first of white, graphite and black that reads over ``colour`` (black does when white does not)."""
    return next(c for c in ("#ffffff", GRAPHITE, "#000000") if contrast(c, colour) >= TEXT_RATIO)


def _toward(colour: str, into: str, *surfaces: str) -> str:
    """Return ``colour`` moved toward ``into`` only as far as it needs to read over every one of ``surfaces``."""
    for step in range(101):
        moved = _mix(colour, into, step / 100)
        if all(contrast(moved, surface) >= TEXT_RATIO for surface in surfaces):
            return moved
    return into


def _tint(surface: str, accent: str, share: float, inks: tuple[str, ...]) -> str:
    """Return ``surface`` tinted with at most ``share`` of ``accent``, weaker when its inks would not read on it."""
    for step in range(round(share * 100), -1, -1):
        tint = _mix(surface, accent, step / 100)
        if all(contrast(ink, tint) >= TEXT_RATIO for ink in inks):
            return tint
    return surface


def derive(accent: str) -> dict[str, dict[str, str]]:
    """Return the custom properties of ``accent``: ``root`` for both themes' constants and light, ``dark`` for dark."""
    chrome = _toward(accent, "#ffffff", GRAPHITE)

    def theme(surfaces: tuple[str, ...], inks: tuple[str, ...], away: str, share: float) -> dict[str, str]:
        soft = _tint(surfaces[0], accent, share, inks)
        ink = _toward(accent, away, *surfaces, soft)
        return {
            "--accent-ink": ink,
            "--focus": ink,
            "--accent-soft": soft,
            "--on-accent-soft": _toward(accent, away, soft),
            "--accent-pale": _mix(surfaces[0], accent, min(1.0, share * 2)),
        }

    return {
        "root": {
            "--primary": accent,
            "--on-primary": text_over(accent),
            "--accent-chrome": chrome,
            "--on-accent-chrome": text_over(chrome),
            **theme(LIGHT_SURFACES, LIGHT_INKS, "#000000", 0.18),
        },
        "dark": theme(DARK_SURFACES, DARK_INKS, "#ffffff", 0.25),
    }


def css(accent: str | None) -> str:
    """Return the stylesheet that replaces the accent tokens of ``portal.css``; without an accent it has no rule."""
    if accent is None or not ACCENT.fullmatch(accent):
        return "/* no [portal.brand] accent: the default accent of portal.css applies */\n"
    found = derive(accent)

    def block(selector: str, values: dict[str, str]) -> str:
        return f"{selector} {{ " + " ".join(f"{name}: {value};" for name, value in values.items()) + " }\n"

    sheet = block(":root", found["root"]) + block(':root[data-theme="dark"]', found["dark"])
    if found["root"]["--on-primary"] != "#ffffff":  # darkening a button with dark text would lose contrast
        sheet += ".btn.primary:hover { filter: none; text-decoration: underline; }\n"
    return sheet


__all__ = ["ACCENT", "MAX_LOGO", "BrandConfig", "Logo", "contrast", "css", "derive", "parse", "read_logo", "text_over"]
