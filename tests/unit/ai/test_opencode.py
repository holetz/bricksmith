"""``bricksmith ai configure opencode``: print the provider entry or merge it into a config file."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.ai.opencode import merge_entry, opencode_entry
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_USAGE, ConfigError

if TYPE_CHECKING:
    from pathlib import Path


def test_entry_points_at_the_loopback_proxy() -> None:
    entry = opencode_entry(9000, ["route-a", "route-b"])
    provider = entry["provider"]["bricksmith"]  # type: ignore[index]
    assert provider["npm"] == "@ai-sdk/openai-compatible"
    assert provider["options"] == {"baseURL": "http://127.0.0.1:9000/v1", "apiKey": "unused"}
    assert provider["models"] == {"route-a": {"name": "route-a"}, "route-b": {"name": "route-b"}}


def test_merge_keeps_other_keys_and_providers(tmp_path: Path) -> None:
    target = tmp_path / "opencode.json"
    existing = {"model": "x/y", "provider": {"other": {"npm": "z"}, "bricksmith": {"old": True}}}
    target.write_text(json.dumps(existing), encoding="utf-8")
    merged = merge_entry(target, opencode_entry(8787, ["route"]))

    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk == merged
    assert on_disk["model"] == "x/y"
    assert on_disk["provider"]["other"] == {"npm": "z"}
    assert "old" not in on_disk["provider"]["bricksmith"]
    assert on_disk["$schema"] == "https://opencode.ai/config.json"


def test_merge_refuses_commented_json(tmp_path: Path) -> None:
    target = tmp_path / "opencode.json"
    target.write_text('{\n  // a comment\n  "model": "x"\n}\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="not plain JSON"):
        merge_entry(target, opencode_entry(8787, ["route"]))
    assert "// a comment" in target.read_text(encoding="utf-8")


def test_cli_prints_with_models_from_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[ai.providers.gw]\nkind = "databricks"\nprofile = "dev"\nmodel = "chat-route"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    assert main(["ai", "configure", "opencode", "--port", "9001"]) == EXIT_OK
    entry = json.loads(capsys.readouterr().out)
    assert entry["provider"]["bricksmith"]["models"] == {"chat-route": {"name": "chat-route"}}
    assert entry["provider"]["bricksmith"]["options"]["baseURL"] == "http://127.0.0.1:9001/v1"


def test_cli_writes_and_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "opencode.json"
    args = ["ai", "configure", "opencode", "--model", "m", "--write", str(target), "--project", str(tmp_path)]
    assert main([*args, "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["written"] == str(target)
    assert "bricksmith" in json.loads(target.read_text(encoding="utf-8"))["provider"]


def test_cli_without_models_is_a_usage_error(tmp_path: Path) -> None:
    assert main(["ai", "configure", "opencode", "--project", str(tmp_path)]) == EXIT_USAGE


def test_cli_commented_file_is_a_config_error(tmp_path: Path) -> None:
    target = tmp_path / "opencode.json"
    target.write_text("// nope\n", encoding="utf-8")
    args = ["ai", "configure", "opencode", "--model", "m", "--write", str(target), "--project", str(tmp_path)]
    assert main(args) == EXIT_CONFIG
