"""The surgical ``bricksmith.toml`` editor: managed keys change, everything else stays the user's."""

# ruff: noqa: FBT003 - TOML literals are the values under test

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.portal.tomledit import apply, diff, render, set_key, validate, write_atomic

if TYPE_CHECKING:
    from pathlib import Path

SAMPLE = """# project file
[project]
name = "demo"

[portal]
# the workspace
profile = "free"
panels = [
  "home",
  "tasks",
]
refresh_seconds = 30

[ai]
default = "local"

[ai.providers.local]
kind = "openai"
base_url = "http://x"
model = "m1"
"""


def test_render_writes_toml_literals() -> None:
    assert render(True) == "true"
    assert render(7) == "7"
    assert render('a"b') == '"a\\"b"'
    assert render(["a", "b"]) == '["a", "b"]'
    with pytest.raises(ConfigError):
        render(1.5)


def test_a_key_is_replaced_in_place_and_comments_survive() -> None:
    out = set_key(SAMPLE, "portal", "refresh_seconds", 45)
    assert "refresh_seconds = 45" in out
    assert "refresh_seconds = 30" not in out
    assert "# the workspace" in out
    assert "# project file" in out
    assert validate(out)["portal"]["refresh_seconds"] == 45


def test_a_multiline_array_is_replaced_whole() -> None:
    out = set_key(SAMPLE, "portal", "panels", ["jobs"])
    assert 'panels = ["jobs"]' in out
    assert '"tasks",' not in out
    assert validate(out)["portal"]["panels"] == ["jobs"]


def test_removing_a_key_and_a_missing_key() -> None:
    out = set_key(SAMPLE, "portal", "panels", None)
    assert "panels" not in validate(out)["portal"]
    assert set_key(SAMPLE, "portal", "warehouse", None) == SAMPLE.rstrip("\n") + "\n"


def test_a_new_key_goes_under_its_header_and_a_missing_table_is_appended() -> None:
    out = set_key(SAMPLE, "portal", "warehouse", "abc")
    assert validate(out)["portal"]["warehouse"] == "abc"
    bare = set_key("[project]\nname = 'x'\n", "portal", "notifications", False)
    assert bare.endswith("\n\n[portal]\nnotifications = false\n")
    assert validate(bare)["portal"]["notifications"] is False
    assert set_key("", "portal", "notifications", True) == "[portal]\nnotifications = true\n"


def test_a_subtable_is_not_mistaken_for_its_parent() -> None:
    out = set_key(SAMPLE, "ai.providers.local", "model", "m2")
    data = validate(out)
    assert data["ai"]["providers"]["local"]["model"] == "m2"
    assert data["ai"]["default"] == "local"
    assert set_key(SAMPLE, "ai", "default", "local") == SAMPLE.rstrip("\n") + "\n"


def test_apply_runs_changes_in_order() -> None:
    out = apply(SAMPLE, [("portal", "profile", "other"), ("portal", "notifications", False)])
    portal = validate(out)["portal"]
    assert (portal["profile"], portal["notifications"]) == ("other", False)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("portal", "profile", "DEFAULT"), "never DEFAULT"),
        (("portal", "refresh_seconds", 1), "at least 5"),
        (("ai", "default", "ghost"), "must name a configured provider"),
    ],
)
def test_validate_refuses_what_would_not_load(change: tuple[str, str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        validate(apply(SAMPLE, [change]))


def test_validate_refuses_broken_toml() -> None:
    with pytest.raises(ConfigError, match="not be valid TOML"):
        validate("[portal\n")


def test_diff_is_readable_and_empty_when_equal() -> None:
    out = set_key(SAMPLE, "portal", "refresh_seconds", 45)
    text = diff(SAMPLE, out)
    assert "-refresh_seconds = 30" in text
    assert "+refresh_seconds = 45" in text
    assert text.startswith("--- a/bricksmith.toml")
    assert diff(SAMPLE, SAMPLE) == ""


def test_write_atomic_replaces_the_file(tmp_path: Path) -> None:
    target = tmp_path / "bricksmith.toml"
    target.write_text("old", encoding="utf-8")
    write_atomic(target, "new\n")
    assert target.read_text(encoding="utf-8") == "new\n"
    assert list(tmp_path.iterdir()) == [target]


def test_escaped_quote_and_bracket_keep_the_rest_of_the_table() -> None:
    text = '[portal]\nprofile = "a\\"[b"\nwarehouse = "w"\n'
    assert set_key(text, "portal", "profile", "x") == '[portal]\nprofile = "x"\nwarehouse = "w"\n'


def test_literal_string_backslash_is_not_an_escape() -> None:
    text = "[portal]\nprofile = 'a\\'\nwarehouse = \"w\"\n"
    assert set_key(text, "portal", "profile", "x") == '[portal]\nprofile = "x"\nwarehouse = "w"\n'
