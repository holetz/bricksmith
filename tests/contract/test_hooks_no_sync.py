"""The git hooks run the leak check without letting uv lock or sync the project environment."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOKS = ("pre-commit", "pre-push")
UV_RUN = re.compile(r"^\s*uv run\b.*$", re.MULTILINE)


@pytest.mark.parametrize("hook", HOOKS)
def test_every_uv_invocation_skips_the_project(hook: str) -> None:
    """Each ``uv run`` line carries ``--no-project``, so uv discovers, locks and syncs nothing."""
    lines = UV_RUN.findall((ROOT / ".githooks" / hook).read_text(encoding="utf-8"))
    assert lines
    for line in lines:
        assert "--no-project" in line, line


def git(repo: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=False)


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
def test_hooks_leave_lock_and_environment_untouched(tmp_path: Path) -> None:
    """A commit and a push scan through the hooks do not rewrite ``uv.lock`` or create ``.venv``.

    The throwaway project depends on a package that cannot be resolved, so any sync attempt would fail or rewrite files.
    """
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / ".githooks").mkdir()
    shutil.copy(ROOT / "scripts" / "leak_check.py", repo / "scripts" / "leak_check.py")
    for hook in HOOKS:
        shutil.copy(ROOT / ".githooks" / hook, repo / ".githooks" / hook)
        (repo / ".githooks" / hook).chmod(0o755)
    pyproject = '[project]\nname = "sentinel"\nversion = "0"\ndependencies = ["no-such-package-bricksmith-sentinel"]\n'
    (repo / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    lock = b"# sentinel lock, never rewritten\n"
    (repo / "uv.lock").write_bytes(lock)
    denylist = tmp_path / "denylist.txt"
    denylist.write_text("acme-corp\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"BRICKSMITH_DENYLIST_FILE": str(denylist), "UV_OFFLINE": "1"})
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org"})
    env.update({"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"})
    git(repo, "init", "-q", "-b", "scratch", env=env)
    git(repo, "config", "core.hooksPath", ".githooks", env=env)
    git(repo, "config", "user.email", "t@example.org", env=env)
    (repo / "ok.txt").write_text("clean\n", encoding="utf-8")
    git(repo, "add", "ok.txt", env=env)

    commit = git(repo, "commit", "-q", "-m", "add ok", env=env)
    assert commit.returncode == 0, commit.stderr
    sha = git(repo, "rev-parse", "HEAD", env=env).stdout.strip()
    push = subprocess.run(
        [str(repo / ".githooks" / "pre-push")],
        cwd=repo,
        env=env,
        input=f"refs/heads/scratch {sha} refs/heads/scratch {'0' * 40}\n",
        capture_output=True,
        text=True,
        check=False,
    )

    assert push.returncode == 0, push.stderr
    assert (repo / "uv.lock").read_bytes() == lock
    assert not (repo / ".venv").exists()
