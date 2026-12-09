"""The deploy guard through ``bundle plan --save``, ``bundle apply --apply``, the Genie preflight, ``bundle status``."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith import protection
from bricksmith.cli.main import main
from bricksmith.dab import deploy
from bricksmith.dab import genie_preflight as preflight
from bricksmith.dab.build import build_resources
from bricksmith.dab.genie_promotion import fingerprint
from bricksmith.dab.guard import Marker

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

TOML = (
    '[targets.dev]\n\n[targets.prod]\nprotected = true\norigins = ["svc"]\nbranch = "main"\nmarker = "/Shared/m.json"\n'
)
DOCUMENT: dict[str, Any] = {"plan_version": 2, "plan": {"resources.jobs.a": {"action": "create"}}}


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


class Workspace:
    """A fake Databricks CLI holding the marker file and recording the deploys."""

    def __init__(self, marker: Marker | None = None) -> None:
        self.marker = marker
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        match list(args[:2]):
            case ["bundle", "plan"]:
                return deploy.CliResult(0, json.dumps(DOCUMENT), "")
            case ["workspace", "export"]:
                if self.marker is None or args[2].endswith(".genie.json"):
                    return deploy.CliResult(1, "", "RESOURCE_DOES_NOT_EXIST")
                return deploy.CliResult(0, json.dumps(self.marker.to_dict()), "")
            case ["workspace", "import"] if not args[2].endswith(".genie.json"):
                with open(args[args.index("--file") + 1], encoding="utf-8") as handle:  # noqa: PTH123
                    data = json.load(handle)
                self.marker = Marker(data["revision"], data["branch"], data["deployed_at"])
                return deploy.CliResult(0, "", "")
            case _:
                return deploy.CliResult(0, "ok", "")

    @property
    def deploys(self) -> list[list[str]]:
        return [call for call in self.calls if call[:2] == ["bundle", "deploy"]]


@pytest.fixture(autouse=True)
def guard_cli_clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(protection, "workspace_principal", lambda _: "svc")


@pytest.fixture
def guard_cli_repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-b", "main", str(work))
    git(work, "remote", "add", "origin", str(origin))
    (work / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    (work / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-m", "one")
    git(work, "push", "origin", "main")
    return work


def plan_args(guard_cli_repo: Path, saved: Path) -> list[str]:
    return [
        "--profile",
        "p",
        "--target",
        "prod",
        "bundle",
        "plan",
        "--project",
        str(guard_cli_repo),
        "--save",
        str(saved),
    ]


def apply_args(saved: Path, *extra: str) -> list[str]:
    return ["--profile", "p", "--target", "prod", "bundle", "apply", str(saved), *extra]


def test_a_forward_deploy_updates_the_marker_and_status_reads_it(
    guard_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    saved = tmp_path / "plan.json"
    assert main(plan_args(guard_cli_repo, saved)) == 0
    head = git(guard_cli_repo, "rev-parse", "HEAD")
    assert json.loads(saved.read_text(encoding="utf-8"))["revision"] == head
    assert main(apply_args(saved, "--apply")) == 0
    assert len(workspace.deploys) == 1
    assert workspace.marker is not None
    assert workspace.marker.revision == head
    capsys.readouterr()
    assert (
        main(["--profile", "p", "--target", "prod", "bundle", "status", "--project", str(guard_cli_repo), "--json"])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["marker"]["revision"] == head


def test_a_dirty_tree_blocks_the_deploy_before_anything_runs(
    guard_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    saved = tmp_path / "plan.json"
    assert main(plan_args(guard_cli_repo, saved)) == 0
    (guard_cli_repo / "stray.txt").write_text("x", encoding="utf-8")
    capsys.readouterr()
    assert main(apply_args(saved, "--apply")) == 4
    assert "deploy_guard_refused" in capsys.readouterr().err
    assert not workspace.deploys
    assert workspace.marker is None


def test_a_plan_from_an_older_head_is_stale(
    guard_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    saved = tmp_path / "plan.json"
    assert main(plan_args(guard_cli_repo, saved)) == 0
    (guard_cli_repo / "b.txt").write_text("b", encoding="utf-8")
    git(guard_cli_repo, "add", "b.txt")
    git(guard_cli_repo, "commit", "-m", "two")
    git(guard_cli_repo, "push", "origin", "main")
    capsys.readouterr()
    assert main(apply_args(saved, "--apply")) == 4
    assert "saved plan was made at" in capsys.readouterr().err
    assert not workspace.deploys


def test_a_plan_saved_outside_the_guard_has_no_revision_and_is_refused(
    guard_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    saved = tmp_path / "plan.json"
    deploy.save_plan(saved, DOCUMENT, project=guard_cli_repo, target="prod", profile="p")
    assert main(apply_args(saved, "--apply")) == 4
    assert "records no revision" in capsys.readouterr().err


def test_a_preview_touches_neither_git_nor_the_marker(
    guard_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    saved = tmp_path / "plan.json"
    assert main(plan_args(guard_cli_repo, saved)) == 0
    (guard_cli_repo / "stray.txt").write_text("x", encoding="utf-8")
    assert main(apply_args(saved)) == 0
    assert not any(call[:1] == ["workspace"] for call in workspace.calls)


def test_an_unprotected_target_is_not_guarded(
    guard_cli_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    (guard_cli_repo / "stray.txt").write_text("x", encoding="utf-8")
    saved = tmp_path / "plan.json"
    args = [
        "--profile",
        "p",
        "--target",
        "dev",
        "bundle",
        "plan",
        "--project",
        str(guard_cli_repo),
        "--save",
        str(saved),
    ]
    assert main(args) == 0
    assert (
        main(
            [
                "--profile",
                "p",
                "--target",
                "dev",
                "bundle",
                "apply",
                str(saved),
                "--project",
                str(guard_cli_repo),
                "--apply",
            ]
        )
        == 0
    )
    assert len(workspace.deploys) == 1
    assert workspace.marker is None


def test_status_without_a_recorded_deploy(
    guard_cli_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(deploy, "run_cli", Workspace())
    assert main(["--profile", "p", "--target", "prod", "bundle", "status", "--project", str(guard_cli_repo)]) == 0
    assert "no deploy recorded" in capsys.readouterr().out


def test_status_needs_a_target(guard_cli_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deploy, "run_cli", Workspace())
    assert main(["--profile", "p", "bundle", "status", "--project", str(guard_cli_repo)]) == 2


class EverythingExists:
    """A workspace where every table, function and folder exists, so only the guard can stop a deploy."""

    def table_exists(self, name: str) -> bool:  # noqa: ARG002
        return True

    function_exists = folder_exists = table_exists

    def make_folder(self, path: str) -> None:
        raise AssertionError(path)

    def spaces(self) -> list[tuple[str, str]]:
        return []


GENIE_SPACE = """
from bricksmith.dab.genie import GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",
    title="Sales questions",
    warehouse_id="w1",
    parent_path="/Workspace/Shared/genie",
    sources=(TableSource(identifier="ref.shared.calendar"),),
)
"""


def test_the_genie_preflight_deploy_is_guarded_and_marks_the_revision(
    guard_cli_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (guard_cli_repo / "genie").mkdir()
    (guard_cli_repo / "genie/spaces.py").write_text(GENIE_SPACE, encoding="utf-8")
    (guard_cli_repo / "bricksmith.toml").write_text(
        TOML + '[bundle]\ngenie_spaces = ["genie/spaces.py"]\n', encoding="utf-8"
    )
    (guard_cli_repo / ".gitignore").write_text("__pycache__/\n.bricksmith/\n", encoding="utf-8")
    git(guard_cli_repo, "add", ".")
    git(guard_cli_repo, "commit", "-m", "genie")
    git(guard_cli_repo, "push", "origin", "main")
    evidence = guard_cli_repo / ".bricksmith/genie/sales/rehearsal/candidate"
    evidence.mkdir(parents=True)
    body = fingerprint(build_resources(guard_cli_repo, target="prod").resources.genie_spaces[0])
    run = {
        "revision": git(guard_cli_repo, "rev-parse", "HEAD"),
        "target": "prod",
        "status": "DONE",
        "verdicts": {"q": "pass"},
        "fingerprint": body,
    }
    (evidence / "20261207T000000Z-r.json").write_text(json.dumps(run), encoding="utf-8")
    workspace = Workspace()
    monkeypatch.setattr(deploy, "run_cli", workspace)
    monkeypatch.setattr(preflight, "connect", lambda context: EverythingExists())  # noqa: ARG005
    args = [
        "--profile",
        "p",
        "--target",
        "prod",
        "bundle",
        "genie-preflight",
        "--project",
        str(guard_cli_repo),
        "--apply",
    ]
    (guard_cli_repo / "stray.txt").write_text("x", encoding="utf-8")
    assert main(args) == 4
    assert not workspace.deploys
    (guard_cli_repo / "stray.txt").unlink()
    capsys.readouterr()
    assert main(args) == 0
    assert len(workspace.deploys) == 1
    assert workspace.marker is not None
    assert workspace.marker.revision == git(guard_cli_repo, "rev-parse", "HEAD")
