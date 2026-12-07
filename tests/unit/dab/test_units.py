"""Deployment units: declaration, deterministic ownership and per-unit resources on synthetic projects."""

from __future__ import annotations

import tomllib

import pytest

from bricksmith.dab.spec import UnitSpec, parse_settings
from bricksmith.errors import ConfigError


def settings(text: str) -> tuple[UnitSpec, ...]:
    return parse_settings(tomllib.loads(text)).units


def test_no_units_table_declares_no_unit() -> None:
    assert settings("[bundle]\nwheel = 'x.whl'\n") == ()


def test_units_parse_with_default_root_and_overrides() -> None:
    units = settings(
        """
        [units.ingest]
        select = ["main.raw.*"]

        [units.serve]
        root = "deploy/serve/"
        select = "main.sales.*"
        owns = { "jobs.nightly" = "runs beside its caller" }
        """
    )
    assert units == (
        UnitSpec("ingest", "units/ingest", ("main.raw.*",)),
        UnitSpec("serve", "deploy/serve", ("main.sales.*",), {"jobs.nightly": "runs beside its caller"}),
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[units.a]\nroot = 'x'\n", "select"),
        ("[units.a]\nselect = ['m.s.*']\nroot = '/abs'\n", "relative directory"),
        ("[units.a]\nselect = ['m.s.*']\nroot = '../out'\n", "relative directory"),
        ("[units.a]\nselect = ['m.s.*']\nroot = '.'\n", "relative directory"),
        ("[units.a]\nselect = ['m.s.*']\nowns = { 'jobs.x' = '  ' }\n", "justification"),
        ("[units.a]\nselect = ['m.s.*']\nowns = { 'nightly' = 'why' }\n", "resource address"),
        ("[units.a]\nselect = ['m.s.*']\ncolour = 'red'\n", "unknown key"),
        ("[units.1a]\nselect = ['m.s.*']\n", "unit name"),
        ("[units.a]\nselect = ['m.s.*']\nroot = 'u'\n[units.b]\nselect = ['m.t.*']\nroot = 'u'\n", "already the root"),
    ],
)
def test_malformed_units_are_config_errors(text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        settings(text)
