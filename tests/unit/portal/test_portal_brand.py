"""``[portal.brand]``: the declared values, the logo's checks and the accent's derived colours."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from bricksmith.errors import ConfigError
from bricksmith.portal import brand
from bricksmith.portal.config import PortalConfig, load

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
TOKENS = Path(__file__).parents[3] / ".design" / "tokens.json"


def _project(root: Path, table: str, **files: bytes) -> Path:
    (root / "bricksmith.toml").write_text(f"[portal.brand]\n{table}\n", encoding="utf-8")
    for name, data in files.items():
        (root / name.replace("_", ".")).write_bytes(data)
    return root


def test_no_table_keeps_the_defaults(tmp_path: Path) -> None:
    config = load(tmp_path)
    assert (config.brand, config.logo) == (brand.BrandConfig(), None)
    assert "no [portal.brand] accent" in brand.css(config.brand.accent)
    assert "{" not in brand.css(None)


@pytest.mark.parametrize(
    ("name", "data", "media"), [("logo_png", PNG, "image/png"), ("logo_svg", SVG, "image/svg+xml")]
)
def test_a_png_and_an_svg_are_read(tmp_path: Path, name: str, data: bytes, media: str) -> None:
    table = f'logo = "{name.replace("_", ".")}"\nname = " Acme "\naccent = "#AABBCC"'
    config = load(_project(tmp_path, table, **{name: data}))
    assert config.logo == brand.Logo(data, media)
    assert config.brand == brand.BrandConfig(name.replace("_", "."), "Acme", "#aabbcc")
    assert config.payload()["brand"] == {"name": "Acme", "accent": "#aabbcc", "logo": name.replace("_", ".")}


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ('colour = "#000000"', "unknown keys: colour"),
        ('name = ""', "non-empty string"),
        ("name = 3", "non-empty string"),
        ('accent = "blue"', "#rrggbb"),
        ('accent = "#abc"', "#rrggbb"),
        ('accent = "#000000; } body { display: none"', "#rrggbb"),
        ('logo = "logo.gif"', "not an .svg or .png"),
        ('logo = "a\\u0000.svg"', "null characters"),
        ('logo = "missing.svg"', "not a file"),
        ('logo = "../outside.svg"', "outside the project"),
        ('logo = "/etc/outside.svg"', "outside the project"),
    ],
)
def test_a_bad_value_is_refused(tmp_path: Path, table: str, message: str) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (tmp_path / "outside.svg").write_bytes(SVG)
    with pytest.raises(ConfigError, match=message):
        load(_project(root, table))


def test_a_brand_that_is_not_a_table_is_refused(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[portal]\nbrand = "acme"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="must be a table"):
        load(tmp_path)


def test_an_escaping_symlink_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (tmp_path / "secret.svg").write_bytes(SVG)
    try:
        (root / "logo.svg").symlink_to(tmp_path / "secret.svg")
    except OSError:
        pytest.skip("this platform does not allow symlinks here")
    with pytest.raises(ConfigError, match="outside the project"):
        load(_project(root, 'logo = "logo.svg"'))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"<svg>" + b" " * brand.MAX_LOGO, "larger than 256 KB"),
        (PNG, "does not match"),
        (b"just text", "does not match"),
    ],
)
def test_a_wrong_content_or_size_is_refused(tmp_path: Path, data: bytes, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load(_project(tmp_path, 'logo = "logo.svg"', logo_svg=data))


def test_a_logo_of_exactly_the_limit_is_read(tmp_path: Path) -> None:
    data = b"<svg>" + b" " * (brand.MAX_LOGO - 5)
    assert load(_project(tmp_path, 'logo = "logo.svg"', logo_svg=data)).logo == brand.Logo(data, "image/svg+xml")


def test_the_repr_of_the_config_leaves_the_bytes_out() -> None:
    assert "secret-bytes" not in repr(PortalConfig(logo=brand.Logo(b"secret-bytes", "image/png")))


def test_the_surfaces_are_the_design_tokens() -> None:
    tokens = json.loads(TOKENS.read_text(encoding="utf-8"))

    def values(group: str, *names: str) -> tuple[str, ...]:
        return tuple(tokens[group][name]["$value"]["hex"].lower() for name in names)

    assert values("frame", "background") == (brand.GRAPHITE,)
    assert values("content", "card", "background", "card-head") == brand.LIGHT_SURFACES
    assert values("content", "text", "muted") == brand.LIGHT_INKS
    assert values("content-dark", "card", "background", "card-head") == brand.DARK_SURFACES
    assert values("content-dark", "text", "muted") == brand.DARK_INKS


LEVELS = (0, 51, 102, 119, 153, 204, 255)


@pytest.mark.parametrize("red", LEVELS)
def test_every_accent_keeps_its_text_pairs_readable(red: int) -> None:
    for green, blue in itertools.product(LEVELS, LEVELS):
        accent = f"#{red:02x}{green:02x}{blue:02x}"
        found = brand.derive(accent)
        root, dark = found["root"], found["dark"]
        pairs = [(root["--on-primary"], accent), (root["--on-accent-chrome"], root["--accent-chrome"])]
        pairs.append((root["--accent-chrome"], brand.GRAPHITE))
        for theme, surfaces, inks in (
            (root, brand.LIGHT_SURFACES, brand.LIGHT_INKS),
            (dark, brand.DARK_SURFACES, brand.DARK_INKS),
        ):
            soft = theme["--accent-soft"]
            pairs += [(theme["--accent-ink"], surface) for surface in (*surfaces, soft)]
            pairs.append((theme["--on-accent-soft"], soft))
            pairs += [(ink, soft) for ink in inks]
        low = [(one, other) for one, other in pairs if brand.contrast(one, other) < brand.TEXT_RATIO]
        assert not low, (accent, low)


def test_the_stylesheet_names_both_themes_and_keeps_a_dark_text_button_readable() -> None:
    light = brand.css("#ffee00")
    assert ":root {" in light
    assert ':root[data-theme="dark"] {' in light
    assert "filter: none" in light
    assert "filter: none" not in brand.css("#2456d6")
