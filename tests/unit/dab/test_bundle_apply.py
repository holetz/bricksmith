"""``bricksmith bundle apply``: stale refusal, preview by default and an exact reviewed deploy."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import deploy

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

PLAN: dict[str, Any] = {
    "plan_version": 2,
    "plan": {
        "resources.jobs.a": {"action": "update", "remote_state": {"name": "a"}},
        "resources.jobs.b": {"action": "create"},
    },
}


class Fake:
    """Answer ``bundle plan`` with ``plans`` in turn and record every call."""

    def __init__(self, *plans: dict[str, Any], deploy_code: int = 0) -> None:
        self.plans = list(plans)
        self.deploy_code = deploy_code
        self.calls: list[list[str]] = []
        self.deployed: dict[str, Any] | None = None

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:  # noqa: ARG002
        self.calls.append(list(args))
        if args[:2] == ["bundle", "plan"]:
            return deploy.CliResult(0, json.dumps(self.plans.pop(0)), "")
        with Path(args[args.index("--plan") + 1]).open(encoding="utf-8") as handle:
            self.deployed = json.load(handle)
        return deploy.CliResult(self.deploy_code, "deployed", "deploy broke" if self.deploy_code else "")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


def save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any] = PLAN) -> Path:
    monkeypatch.setattr(deploy, "run_cli", Fake(document))
    saved = tmp_path / "plan.json"
    assert (
        main(
            [
                "--profile",
                "p",
                "--target",
                "dev",
                "bundle",
                "plan",
                "--project",
                str(tmp_path),
                "--save",
                str(saved),
                "--on-destroy",
                "allow",
            ]
        )
        == 0
    )
    return saved


def scope(*extra: str) -> list[str]:
    return ["--profile", "p", "--target", "dev", "bundle", "apply", *extra]


def test_apply_previews_by_default_and_deploys_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = save(tmp_path, monkeypatch)
    capsys.readouterr()
    fake = Fake(PLAN)
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert main(scope(str(saved))) == 0
    out = capsys.readouterr().out
    assert "nothing deployed" in out
    assert [call[:2] for call in fake.calls] == [["bundle", "plan"]]


def test_apply_deploys_the_reviewed_plan_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = save(tmp_path, monkeypatch)
    fresh = copy.deepcopy(PLAN)
    fresh["plan"]["resources.jobs.b"]["new_state"] = {"value": "local-only difference"}
    fake = Fake(fresh)
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert main(scope(str(saved), "--apply")) == 0
    assert "applied the saved plan" in capsys.readouterr().out
    deployed = fake.calls[-1]
    assert deployed[:2] == ["bundle", "deploy"]
    assert deployed[deployed.index("-t") + 1] == "dev"
    assert "--auto-approve" not in deployed
    assert fake.deployed == PLAN


def test_a_remote_change_refuses_and_deploys_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = save(tmp_path, monkeypatch)
    capsys.readouterr()
    drifted = copy.deepcopy(PLAN)
    drifted["plan"]["resources.jobs.a"]["remote_state"] = {"name": "edited remotely"}
    fake = Fake(drifted)
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert main(scope(str(saved), "--apply")) == 4
    err = capsys.readouterr().err
    assert "stale_plan" in err
    assert "resources.jobs.a" in err
    assert all(call[:2] != ["bundle", "deploy"] for call in fake.calls)


def test_a_destructive_saved_plan_needs_allow_destroy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    risky = {"plan": {"resources.schemas.s": {"action": "recreate"}}}
    saved = save(tmp_path, monkeypatch, risky)
    capsys.readouterr()
    fake = Fake(risky, risky)
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert main(scope(str(saved), "--apply")) == 4
    assert "--allow-destroy" in capsys.readouterr().err
    assert all(call[:2] != ["bundle", "deploy"] for call in fake.calls)
    assert main(scope(str(saved), "--apply", "--allow-destroy")) == 0
    assert "--auto-approve" in fake.calls[-1]


def test_another_profile_or_target_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = save(tmp_path, monkeypatch)
    capsys.readouterr()
    fake = Fake(PLAN)
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert main(["--profile", "other", "--target", "dev", "bundle", "apply", str(saved)]) == 4
    assert main(["--profile", "p", "--target", "prod", "bundle", "apply", str(saved)]) == 4
    assert "plan again for this scope" in capsys.readouterr().err
    assert fake.calls == []


def test_not_a_saved_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = Fake()
    monkeypatch.setattr(deploy, "run_cli", fake)
    other = tmp_path / "other.json"
    other.write_text(json.dumps(PLAN))
    assert main(scope(str(other))) == 4
    assert main(scope(str(tmp_path / "missing.json"))) == 4
    assert "not a bricksmith bundle plan" in capsys.readouterr().err
    assert fake.calls == []


def test_deploy_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = save(tmp_path, monkeypatch)
    capsys.readouterr()
    monkeypatch.setattr(deploy, "run_cli", Fake(PLAN, deploy_code=1))
    assert main(scope(str(saved), "--apply")) == 1
    assert "deploy broke" in capsys.readouterr().err
