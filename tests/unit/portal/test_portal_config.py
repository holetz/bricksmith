"""The ``[portal]`` table: defaults, values, refusals and flag overrides."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.portal.config import PortalConfig, load, with_flags

if TYPE_CHECKING:
    from pathlib import Path


def _write(root: Path, text: str) -> Path:
    (root / "bricksmith.toml").write_text(text, encoding="utf-8")
    return root


def test_a_missing_file_or_table_yields_the_defaults(tmp_path: Path) -> None:
    assert load(tmp_path) == PortalConfig()
    assert load(_write(tmp_path, "[tasks]\n")) == PortalConfig(refresh_seconds=60)


def test_the_table_is_read(tmp_path: Path) -> None:
    root = _write(
        tmp_path,
        '[portal]\nprofile = "free"\nwarehouse = "abc"\npanels = ["about", "queue"]\nrefresh_seconds = 30\n',
    )
    config = load(root)
    assert config == PortalConfig("free", "abc", ("about", "queue"), 30)
    assert config.payload() == {
        "profile": "free", "warehouse": "abc", "panels": ["about", "queue"], "refresh_seconds": 30,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[portal]\nprofile = "DEFAULT"\n', "never DEFAULT"),
        ('[portal]\nprofile = "default"\n', "never DEFAULT"),
        ("[portal]\nrefresh_seconds = 1\n", "at least 5"),
        ('[portal]\nrefresh_seconds = "10"\n', "must be an integer"),
        ('[portal]\npanels = "about"\n', "list of panel ids"),
        ('[portal]\nwarehous = "abc"\n', "unknown keys: warehous"),
        ('[portal]\nwarehouse = ""\n', "non-empty string"),
        ('portal = "x"\n', "must be a table"),
        ("[portal\n", "bricksmith.toml"),
    ],
)
def test_bad_values_are_refused(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load(_write(tmp_path, text))


def test_flags_override_the_table() -> None:
    base = PortalConfig("free", "abc", ("about",), 30)
    assert with_flags(base) is base
    assert with_flags(base, profile="other", panels=["queue"], refresh_seconds=10) == PortalConfig(
        "other", "abc", ("queue",), 10
    )
    with pytest.raises(ConfigError, match="never DEFAULT"):
        with_flags(base, profile="DEFAULT")


def test_the_assistant_table_is_read_and_refuses_what_it_does_not_know(tmp_path: Path) -> None:
    root = _write(tmp_path, "[portal.assistant]\nmax_tokens = 256\nbudget_tokens = 9000\n")
    assert load(root).assistant == {"max_tokens": 256, "budget_tokens": 9000}
    assert load(tmp_path / "missing").assistant == {}
    for text, word in (
        ("[portal.assistant]\nmodel = 1\n", "unknown keys: model"),
        ("[portal.assistant]\nmax_tokens = 0\n", "positive number"),
        ('[portal.assistant]\nmax_tokens = "many"\n', "positive number"),
        ("[portal]\nassistant = 3\n", "must be a table"),
    ):
        with pytest.raises(ConfigError, match=word):
            load(_write(tmp_path, text))
