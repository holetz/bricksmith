"""``bricksmith bundle plan`` with the Databricks CLI replaced by a fake runner."""

from __future__ import annotations

import json
import stat
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import budget, deploy
from tests.unit.dab.test_dab import project

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

PLAN: dict[str, Any] = {
    "plan_version": 2,
    "plan": {
        "resources.jobs.a": {"action": "create", "new_state": {"value": {"path": "/Workspace/Users/someone"}}},
        "resources.jobs.b": {"action": "update"},
    },
}


class Fake:
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.result = deploy.CliResult(returncode, stdout, "boom" if returncode else "")
        self.calls: list[tuple[list[str], Path, dict[str, str]]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:
        self.calls.append((list(args), cwd, dict(env)))
        return self.result


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


def test_plan_prints_diff_and_passes_profile_and_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake(json.dumps(PLAN))
    monkeypatch.setattr(deploy, "run_cli", fake)
    code = main(["--profile", "prof", "--target", "dev", "bundle", "plan", "--project", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "+ resources.jobs.a  (create)" in out
    assert "plan: 1 create, 1 update" in out
    assert "/Workspace/Users/someone" not in out
    args, cwd, env = fake.calls[0]
    assert args == ["bundle", "plan", "-o", "json", "-t", "dev", "-p", "prof"]
    assert cwd == tmp_path.resolve()
    assert env["DATABRICKS_CONFIG_PROFILE"] == "prof"


def test_plan_json_output_has_no_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(deploy, "run_cli", Fake(json.dumps(PLAN)))
    assert main(["--json", "--profile", "p", "bundle", "plan", "--project", str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"create": 1, "update": 1}
    assert "someone" not in json.dumps(payload)


def test_destroy_fails_by_default_and_warns_on_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    risky = {"plan": {"resources.jobs.gone": {"action": "recreate"}}}
    monkeypatch.setattr(deploy, "run_cli", Fake(json.dumps(risky)))
    base = ["--profile", "p", "bundle", "plan", "--project", str(tmp_path)]
    assert main(base) == 4
    assert "resources.jobs.gone (recreate)" in capsys.readouterr().err
    assert main([*base, "--on-destroy", "warn"]) == 0
    out = capsys.readouterr().out
    assert "-/+ resources.jobs.gone  (recreate)" in out
    assert "warning:" in out
    assert main([*base, "--on-destroy", "allow"]) == 0
    assert "warning:" not in capsys.readouterr().out


def test_save_writes_an_owner_only_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(deploy, "run_cli", Fake(json.dumps(PLAN)))
    target = tmp_path / "plan.json"
    assert (
        main(["--profile", "p", "--target", "dev", "bundle", "plan", "--project", str(tmp_path), "--save", str(target)])
        == 0
    )
    capsys.readouterr()
    saved = json.loads(target.read_text())
    assert saved["plan"] == PLAN
    assert (saved["profile"], saved["target"], saved["bricksmith_plan"]) == ("p", "dev", 1)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_cli_failure_and_bad_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["--profile", "p", "bundle", "plan", "--project", str(tmp_path)]
    monkeypatch.setattr(deploy, "run_cli", Fake("", returncode=1))
    assert main(base) == 3
    assert "(exit 1): boom" in capsys.readouterr().err
    monkeypatch.setattr(deploy, "run_cli", Fake("not json"))
    assert main(base) == 4
    assert "did not print JSON" in capsys.readouterr().err


def test_missing_cli_is_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(deploy, "CLI", "definitely-not-a-databricks-cli")
    assert main(["--profile", "p", "bundle", "plan", "--project", str(tmp_path)]) == 3
    assert "not installed" in capsys.readouterr().err


JOB_WITH_POLICY = (
    '[jobs.nightly]\nselect = ["main.sales.raw"]\nrun_as_service_principal = "sp-1"\nbudget_policy = "p1"\n'
)


class FakePolicies:
    def __init__(self, access: budget.Access) -> None:
        self.answer = access
        self.asked: list[tuple[str, str]] = []

    def access(self, policy_id: str, identity: str) -> budget.Access:
        self.asked.append((policy_id, identity))
        return self.answer


def policy_project(tmp_path: Path) -> Path:
    return project(tmp_path, JOB_WITH_POLICY)


@pytest.mark.parametrize(("access", "code"), [(budget.Access.DENIED, 4), (budget.Access.ALLOWED, 0)])
def test_plan_fails_when_the_run_as_identity_cannot_use_the_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    access: budget.Access,
    code: int,
) -> None:
    root = policy_project(tmp_path)
    fake = FakePolicies(access)
    monkeypatch.setattr(deploy, "run_cli", Fake(json.dumps(PLAN)))
    monkeypatch.setattr(budget, "connect", lambda _context: fake)
    assert main(["--profile", "p", "bundle", "plan", "--project", str(root)]) == code
    captured = capsys.readouterr()
    assert fake.asked == [("p1", "sp-1")]
    if code:
        assert "job nightly: sp-1 cannot use budget policy p1" in captured.err
    else:
        assert "plan: 1 create, 1 update" in captured.out


def test_plan_warns_when_the_permission_cannot_be_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = policy_project(tmp_path)
    monkeypatch.setattr(deploy, "run_cli", Fake(json.dumps(PLAN)))
    monkeypatch.setattr(budget, "connect", lambda _context: FakePolicies(budget.Access.UNKNOWN))
    assert main(["--json", "--profile", "p", "bundle", "plan", "--project", str(root)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["budget_policies"] == [{"access": "unknown", "identity": "sp-1", "job": "nightly", "policy": "p1"}]


def test_a_denied_plan_is_not_saved_and_a_project_without_policies_never_connects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_context: object) -> None:
        pytest.fail("connected without a declared policy")

    monkeypatch.setattr(deploy, "run_cli", Fake(json.dumps(PLAN)))
    monkeypatch.setattr(budget, "connect", refuse)
    assert main(["--profile", "p", "bundle", "plan", "--project", str(tmp_path)]) == 0
    monkeypatch.setattr(budget, "connect", lambda _context: FakePolicies(budget.Access.DENIED))
    saved = tmp_path / "plan.json"
    root = policy_project(tmp_path / "proj")
    assert main(["--profile", "p", "bundle", "plan", "--project", str(root), "--save", str(saved)]) == 4
    assert not saved.exists()
