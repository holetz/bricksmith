"""The ``settings`` panel: the current values, the validated dry run and the atomic save."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.app.guards import Refused
from bricksmith.portal.config import PortalConfig, load
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.settings import PANEL, Settings
from bricksmith.portal.registry import BUILTINS

if TYPE_CHECKING:
    from pathlib import Path

TEXT = """# mine
[portal]
profile = "free"
refresh_seconds = 30

[ai]
default = "local"

[ai.providers.local]
kind = "openai"
base_url = "http://x"
model = "m1"
"""


def _ctx(root: Path, config: PortalConfig | None = None, **extras: object) -> PortalContext:
    return PortalContext(root, config or PortalConfig(), extras=extras)


def _project(tmp_path: Path, text: str = TEXT) -> Path:
    (tmp_path / "bricksmith.toml").write_text(text, encoding="utf-8")
    return tmp_path


def test_the_panel_keeps_the_contract_and_asks_an_approver_to_save() -> None:
    assert check(PANEL) is None
    assert "bricksmith.portal.panels.settings" in BUILTINS
    assert (PANEL.section, PANEL.screen is not None) == ("support", True)
    assert PANEL.writes()["save"].role == "approver"


def test_summary_names_the_profile_and_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))
    wrong = PANEL.summary(_ctx(tmp_path, PortalConfig(profile="other", refresh_seconds=20)))
    assert wrong.text == "profile is a wrong setting · refresh every 20 s"
    summary = PANEL.summary(_ctx(tmp_path, PortalConfig(profile="free", refresh_seconds=20)))
    assert (summary.state, summary.text) == ("ok", "profile free · refresh every 20 s")


def test_current_reads_the_file_and_the_choices(tmp_path: Path) -> None:
    root = _project(tmp_path)
    data = Settings.current(_ctx(root, load(root), read_only=True), {})
    assert data["exists"] is True
    assert data["read_only"] is True
    assert data["portal"]["profile"] == "free"
    assert data["restart"] is False
    assert data["ai"] == {
        "default": "local",
        "providers": [{"name": "local", "kind": "openai", "model": "m1"}],
        "model": "m1",
    }
    assert "about" in {p["id"] for p in data["panels"]}
    assert "[portal]" in data["text"]


def test_current_shows_no_restart_when_the_file_is_what_runs(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert Settings.current(_ctx(root, PortalConfig("free", None, None, 30)), {})["restart"] is False


def test_current_without_a_file_and_with_a_broken_one(tmp_path: Path) -> None:
    empty = Settings.current(_ctx(tmp_path), {})
    assert (empty["exists"], empty["text"], empty["ai"]["providers"]) == (False, "", [])
    bad = Settings.current(_ctx(_project(tmp_path, "[portal\n")), {})
    assert "not be valid TOML" in bad["problem"]


def test_a_dry_run_returns_the_diff_and_writes_nothing(tmp_path: Path) -> None:
    root = _project(tmp_path)
    out = Settings.save(_ctx(root), {"refresh_seconds": 45, "notifications": False, "dry_run": True})
    assert (out["changed"], out["written"]) == (True, False)
    assert "+refresh_seconds = 45" in out["diff"]
    assert "+notifications = false" in out["diff"]
    assert (root / "bricksmith.toml").read_text(encoding="utf-8") == TEXT


def test_a_save_writes_the_file_and_keeps_the_rest(tmp_path: Path) -> None:
    root = _project(tmp_path)
    out = Settings.save(_ctx(root), {"refresh_seconds": 45, "warehouse": "wh1", "panels": ["about"], "ai_model": "m2"})
    assert out["written"] is True
    written = (root / "bricksmith.toml").read_text(encoding="utf-8")
    assert "# mine" in written
    config = load(root)
    assert (config.refresh_seconds, config.warehouse, config.panels, config.profile) == (45, "wh1", ("about",), "free")
    assert 'model = "m2"' in written


def test_a_null_removes_a_key_and_no_change_writes_nothing(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert Settings.save(_ctx(root), {"profile": None})["written"] is True
    assert load(root).profile is None
    again = Settings.save(_ctx(root), {"profile": None})
    assert (again["changed"], again["written"], again["diff"]) == (False, False, "")


def test_a_save_creates_the_file_when_there_is_none(tmp_path: Path) -> None:
    Settings.save(_ctx(tmp_path), {"refresh_seconds": 20})
    assert load(tmp_path).refresh_seconds == 20


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"profile": "DEFAULT"}, "never DEFAULT"),
        ({"refresh_seconds": 1}, "at least 5"),
        ({"refresh_seconds": "9"}, "refresh_seconds must be a int"),
        ({"refresh_seconds": True}, "refresh_seconds must be a int"),
        ({"notifications": "yes"}, "notifications must be a bool"),
        ({"panels": ["ghost"]}, "unknown panel ids: ghost"),
        ({"panels": [1]}, "list of panel ids"),
        ({"ai_default": "ghost"}, "must name a configured provider"),
        ({"ai_model": None}, "needs model"),
        ({"surprise": 1}, "unknown settings: surprise"),
        ({"dry_run": "yes"}, "dry_run must be true or false"),
    ],
)
def test_an_invalid_change_is_refused_and_nothing_is_written(
    tmp_path: Path, body: dict[str, object], message: str
) -> None:
    root = _project(tmp_path)
    with pytest.raises(Refused, match=message) as caught:
        Settings.save(_ctx(root), body)
    assert caught.value.status == 422
    assert (root / "bricksmith.toml").read_text(encoding="utf-8") == TEXT


def test_a_model_needs_a_default_provider(tmp_path: Path) -> None:
    with pytest.raises(Refused, match="no default AI provider"):
        Settings.save(_ctx(_project(tmp_path, "[portal]\nrefresh_seconds = 20\n")), {"ai_model": "m"})


def test_current_shows_the_brand_in_effect_and_a_logo_that_no_longer_loads(tmp_path: Path) -> None:
    root = _project(tmp_path, '[portal.brand]\nlogo = "logo.svg"\nname = "Acme"\naccent = "#0a7d55"\n')
    (root / "logo.svg").write_text("<svg/>", encoding="utf-8")
    config = load(root)
    data = Settings.current(_ctx(root, config), {})
    assert data["brand"] == {"name": "Acme", "accent": "#0a7d55", "logo": "/brand/logo", "file": "logo.svg"}
    assert (data["problem"], data["restart"]) == ("", False)
    (root / "logo.svg").unlink()
    assert "not a file of the project" in Settings.current(_ctx(root, config), {})["problem"]
    plain = Settings.current(_ctx(tmp_path / "other"), {})["brand"]
    assert plain == {"name": "other", "accent": None, "logo": None, "file": None}
