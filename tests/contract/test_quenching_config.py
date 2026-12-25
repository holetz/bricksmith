"""The spec-store config file must select the git backend."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_quenching_config_selects_git_backend() -> None:
    config = json.loads((ROOT / ".agents/quenching.json").read_text(encoding="utf-8"))

    assert isinstance(config, dict)
    assert config["backend"] == "git"


def test_the_desktop_build_folders_do_not_hold_a_worktree() -> None:
    """A release discards them: they are Cargo's output and tauri-build's, both ignored by ``desktop/.gitignore``."""
    config = json.loads((ROOT / ".agents/quenching.json").read_text(encoding="utf-8"))
    ignored = (ROOT / "desktop/.gitignore").read_text(encoding="utf-8").splitlines()

    for folder in ("src-tauri/target/", "src-tauri/gen/"):
        assert f"desktop/{folder}" in config["shared"]["regenerablePaths"]
        assert folder in ignored
