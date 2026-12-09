"""The deploy guard: four refusals, the marker, and a forward deploy (real git, local origin, fake Databricks CLI)."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.dab import deploy, guard
from bricksmith.dab.guard import DeployGuardError, Marker
from bricksmith.errors import ConfigError
from bricksmith.tasks.project import TargetNames, load_project

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

DECLARED = TargetNames(name="prod", protected=True, origins=("svc",), branch="main")
CONTEXT = ExecutionContext(environment="test", bundle_target="prod", profile="p")


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def guard_repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-b", "main", str(work))
    git(work, "remote", "add", "origin", str(origin))
    (work / "a.txt").write_text("1", encoding="utf-8")
    git(work, "add", "a.txt")
    git(work, "commit", "-m", "one")
    git(work, "push", "origin", "main")
    return work


def commit(work: Path, name: str, *, push: bool = True) -> str:
    (work / name).write_text(name, encoding="utf-8")
    git(work, "add", name)
    git(work, "commit", "-m", name)
    if push:
        git(work, "push", "origin", "main")
    return git(work, "rev-parse", "HEAD")


class FakeCli:
    """A workspace holding at most one marker file."""

    def __init__(self, marker: Marker | None = None, *, fail_write: bool = False, read_error: str = "") -> None:
        self.marker = marker
        self.fail_write = fail_write
        self.read_error = read_error
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        if args[:2] == ["workspace", "export"]:
            if self.read_error:
                return deploy.CliResult(1, "", self.read_error)
            if self.marker is None:
                return deploy.CliResult(1, "", "Error: Path (/x) doesn't exist: RESOURCE_DOES_NOT_EXIST")
            return deploy.CliResult(0, json.dumps(self.marker.to_dict()), "")
        if args[:2] == ["workspace", "mkdirs"]:
            return deploy.CliResult(0, "", "")
        if args[:2] == ["workspace", "import"]:
            if self.fail_write:
                return deploy.CliResult(1, "", "denied")
            data = json.loads(open(args[args.index("--file") + 1], encoding="utf-8").read())  # noqa: SIM115, PTH123
            self.marker = Marker(data["revision"], data["branch"], data["deployed_at"])
            return deploy.CliResult(0, "", "")
        raise AssertionError(args)


def check(guard_repo: Path, cli: FakeCli, plan: str | None, **extra: object) -> str:
    return guard.check_deploy(guard_repo, CONTEXT, DECLARED, plan_revision=plan, cli=cli, **extra)  # type: ignore[arg-type]


def test_a_clean_level_head_with_a_fresh_plan_passes(guard_repo: Path) -> None:
    head = git(guard_repo, "rev-parse", "HEAD")
    assert check(guard_repo, FakeCli(), head) == head


def test_a_dirty_tree_is_refused_with_the_files(guard_repo: Path) -> None:
    (guard_repo / "a.txt").write_text("changed", encoding="utf-8")
    (guard_repo / "new.txt").write_text("x", encoding="utf-8")
    with pytest.raises(DeployGuardError, match=r"working tree is not clean \(.*a\.txt"):
        check(guard_repo, FakeCli(), git(guard_repo, "rev-parse", "HEAD"))


def test_a_head_behind_or_ahead_of_the_branch_is_refused(guard_repo: Path) -> None:
    old = git(guard_repo, "rev-parse", "HEAD")
    commit(guard_repo, "b.txt")
    git(guard_repo, "reset", "--hard", old)
    with pytest.raises(DeployGuardError, match=r"not level with origin/main"):
        check(guard_repo, FakeCli(), old)
    commit(guard_repo, "c.txt", push=False)
    with pytest.raises(DeployGuardError, match=r"not level with origin/main"):
        check(guard_repo, FakeCli(), git(guard_repo, "rev-parse", "HEAD"))


def test_a_stale_or_unrecorded_plan_is_refused(guard_repo: Path) -> None:
    old = git(guard_repo, "rev-parse", "HEAD")
    commit(guard_repo, "b.txt")
    with pytest.raises(DeployGuardError, match=r"saved plan was made at"):
        check(guard_repo, FakeCli(), old)
    with pytest.raises(DeployGuardError, match=r"records no revision"):
        check(guard_repo, FakeCli(), None)
    assert check(guard_repo, FakeCli(), None, check_plan=False)


def test_a_backward_move_is_refused_and_a_forward_one_allowed(guard_repo: Path) -> None:
    old = git(guard_repo, "rev-parse", "HEAD")
    new = commit(guard_repo, "b.txt")
    ahead = FakeCli(Marker(new, "main", "t"))
    git(guard_repo, "reset", "--hard", old)
    git(guard_repo, "push", "--force", "origin", "main")
    with pytest.raises(DeployGuardError, match=r"backwards"):
        check(guard_repo, ahead, old)
    behind = FakeCli(Marker(old, "main", "t"))
    git(guard_repo, "pull", "origin", "main")
    forward = commit(guard_repo, "c.txt")
    assert check(guard_repo, behind, forward) == forward
    assert check(guard_repo, FakeCli(Marker(forward, "main", "t")), forward) == forward


def test_a_marker_revision_unknown_locally_is_refused(guard_repo: Path) -> None:
    head = git(guard_repo, "rev-parse", "HEAD")
    with pytest.raises(DeployGuardError, match=r"unknown to this checkout"):
        check(guard_repo, FakeCli(Marker("f" * 40, "main", "t")), head)


def test_an_undeclared_branch_is_refused() -> None:
    bare = TargetNames(name="prod", protected=True, origins=("svc",))
    with pytest.raises(DeployGuardError, match=r"declares no branch"):
        guard.check_deploy(None, CONTEXT, bare, plan_revision=None)  # type: ignore[arg-type]


def test_an_unreadable_marker_refuses_instead_of_deploying(guard_repo: Path) -> None:
    head = git(guard_repo, "rev-parse", "HEAD")
    with pytest.raises(ConfigError, match=r"cannot read the deploy marker"):
        check(guard_repo, FakeCli(read_error="permission denied"), head)


def test_the_marker_round_trips_and_a_failed_write_says_so(guard_repo: Path) -> None:
    head = git(guard_repo, "rev-parse", "HEAD")
    cli = FakeCli()
    written = guard.write_marker(guard_repo, CONTEXT, DECLARED, head, cli)
    assert written.revision == head
    assert guard.read_marker(guard_repo, CONTEXT, DECLARED, cli) == written
    assert any("--overwrite" in call for call in cli.calls)
    with pytest.raises(ConfigError, match=r"deploy succeeded but the marker"):
        guard.write_marker(guard_repo, CONTEXT, DECLARED, head, FakeCli(fail_write=True))


def test_the_default_marker_path_names_project_and_target(tmp_path: Path) -> None:
    assert guard.marker_path(tmp_path, DECLARED) == f"/Shared/.bricksmith/deployed/{tmp_path.name}-prod.json"
    custom = TargetNames(name="prod", protected=True, origins=("svc",), marker="/Shared/x.json")
    assert guard.marker_path(tmp_path, custom) == "/Shared/x.json"


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ('branch = "main"\n', "apply only to a protected target"),
        ('protected = true\norigins = ["s"]\nmarker = "rel/path"\n', "absolute workspace path"),
        ('protected = true\norigins = ["s"]\nbranch = 3\n', "must be strings"),
    ],
)
def test_the_declaration_is_validated(tmp_path: Path, table: str, message: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(f"[targets.prod]\n{table}", encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_project(tmp_path)


def test_branch_and_marker_are_parsed(tmp_path: Path) -> None:
    text = '[targets.prod]\nprotected = true\norigins = ["s"]\nbranch = "release"\nmarker = "/Shared/m.json"\n'
    (tmp_path / "bricksmith.toml").write_text(text, encoding="utf-8")
    declared = load_project(tmp_path).targets["prod"]
    assert (declared.branch, declared.marker) == ("release", "/Shared/m.json")


def test_an_absent_marker_is_read_as_nothing_recorded_with_the_live_cli_message(tmp_path: Path) -> None:
    # The Databricks CLI reports a missing workspace file this way, with no error code.
    cli = FakeCli(read_error="Error: Path (/Shared/.bricksmith/deployed/p-prod.json) doesn't exist.")
    assert guard.read_marker(tmp_path, CONTEXT, DECLARED, cli) is None
