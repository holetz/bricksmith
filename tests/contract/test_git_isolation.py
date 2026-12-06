"""The test suite isolates git from settings the caller's environment injects."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.conftest import isolate_git_environment

INJECTED = {
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "core.hooksPath",
    "GIT_CONFIG_VALUE_0": "/nonexistent/hooks",
    "GIT_CONFIG_KEY_1": "user.name",
    "GIT_CONFIG_VALUE_1": "Injected",
    "GIT_CONFIG_PARAMETERS": "'core.editor=false'",
    "GIT_DIR": "/nonexistent/git-dir",
    "GIT_WORK_TREE": "/nonexistent/tree",
    "GIT_INDEX_FILE": "/nonexistent/index",
}


def test_isolation_strips_injected_variables(tmp_path: Path) -> None:
    """Every injected git variable is removed and global/system config point at the empty file."""
    empty = tmp_path / "empty"
    empty.write_text("", encoding="utf-8")
    env = {**INJECTED, "PATH": "/bin", "GIT_CONFIG_GLOBAL": "/home/someone/.gitconfig"}

    isolate_git_environment(env, empty)

    assert env == {"PATH": "/bin", "GIT_CONFIG_GLOBAL": str(empty), "GIT_CONFIG_SYSTEM": str(empty)}


def test_suite_session_is_already_isolated() -> None:
    """The session fixture ran: no injected variable survives and global config is an empty file."""
    assert not [name for name in os.environ if name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))]
    for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        assert name not in os.environ
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        assert Path(os.environ[name]).stat().st_size == 0


def test_injected_hooks_path_does_not_reach_a_test_repository(tmp_path: Path) -> None:
    """A rejecting hook injected through ``GIT_CONFIG_*`` stops a commit unless the isolation is applied first."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    reject = hooks / "pre-commit"
    reject.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    reject.chmod(0o755)
    repo = tmp_path / "repo"
    repo.mkdir()
    base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    base.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid"})
    base.update({"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})
    injected = {
        **base,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": str(hooks),
    }

    def commit(env: dict[str, str]) -> int:
        subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
        (repo / "f").write_text(str(len(list(repo.iterdir()))), encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "f"], check=True, env=env)
        return subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], env=env, check=False).returncode

    assert commit(injected) != 0
    empty = tmp_path / "empty"
    empty.write_text("", encoding="utf-8")
    isolate_git_environment(injected, empty)
    assert commit(injected) == 0
