"""Cross-unit contracts through the CLI: name resolution at deploy time and the deploy order; the CLI is faked."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import deploy
from bricksmith.dab.adapter import JOB_IDS_ENV

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

TASKS = {
    "catalogs/main/raw/pull.py": 'class Pull(Task):\n    outputs = "a"\n    def run(self, ctx): ...\n',
    "catalogs/main/sales/orders.py": (
        'class Orders(Task):\n    outputs = "orders"\n    reads = "raw.a"\n    def run(self, ctx): ...\n'
    ),
}

TOML = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"

[jobs.load]
name = "Load raw"
select = ["main.raw.*"]

[jobs.report]
select = ["main.sales.*"]
contracts = { "main.raw.pull" = "run_job:load" }

[units.ingest]
select = ["main.raw.*"]

[units.serve]
select = ["main.sales.*"]
"""

ME = "someone@example.com"


def write_project(root: Path, toml: str = TOML) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("from bricksmith.tasks import Task\n" + text, encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(toml), encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def unit_contracts_cli_clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "BRICKSMITH_TARGET",
        "BRICKSMITH_TEST_ENV",
        "DATABRICKS_HOST",
        "DATABRICKS_CONFIG_PROFILE",
        JOB_IDS_ENV,
    ):
        monkeypatch.delenv(key, raising=False)


def job(name: str, job_id: int, creator: str = "deployer@example.com") -> dict[str, Any]:
    return {"creator_user_name": creator, "job_id": job_id, "settings": {"name": name}}


class Fake:
    """Answers ``jobs list``, ``current-user me``, ``bundle plan`` and ``bundle deploy``; records env per call."""

    def __init__(self, jobs: list[dict[str, Any]], planned: str = "jobs.report") -> None:
        self.jobs = jobs
        self.planned = planned
        self.calls: list[tuple[list[str], Mapping[str, str]]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:
        del cwd
        self.calls.append((list(args), env))
        if args[:2] == ["jobs", "list"]:
            return deploy.CliResult(0, json.dumps(self.jobs), "")
        if args[:2] == ["current-user", "me"]:
            return deploy.CliResult(0, json.dumps({"userName": ME}), "")
        if args[:2] == ["bundle", "plan"]:
            return deploy.CliResult(0, json.dumps({"plan": {f"resources.{self.planned}": {"action": "create"}}}), "")
        return deploy.CliResult(0, "deployed", "")

    def env_of(self, command: str) -> Mapping[str, str]:
        return next(env for args, env in self.calls if args[:2] == ["bundle", command])

    def commands(self) -> list[str]:
        return [" ".join(args[:2]) for args, _ in self.calls]


def plan(root: Path, unit: str, *extra: str) -> int:
    return main(["--profile", "p", "--target", "dev", "bundle", "plan", "--project", str(root), "--unit", unit, *extra])


def test_plan_resolves_a_started_job_of_another_unit_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake([job("Load raw", 11), job("Something else", 12)])
    monkeypatch.setattr(deploy, "run_cli", fake)
    root = write_project(tmp_path)
    before = (root / "bricksmith.toml").read_text(encoding="utf-8")
    assert plan(root, "serve") == 0, capsys.readouterr().err
    assert json.loads(fake.env_of("plan")[JOB_IDS_ENV]) == {"Load raw": 11}
    assert next(args for args, _ in fake.calls if args[:2] == ["jobs", "list"])[-2:] == ["-p", "p"]
    assert (root / "bricksmith.toml").read_text(encoding="utf-8") == before  # no identifier enters a project file


def test_a_development_copy_of_the_current_user_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake([job("Load raw", 11), job("[dev someone] Load raw", 21, ME), job("[dev other] Load raw", 31)])
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert plan(write_project(tmp_path), "serve") == 0, capsys.readouterr().err
    assert json.loads(fake.env_of("plan")[JOB_IDS_ENV]) == {"Load raw": 21}


def test_a_started_job_that_is_not_deployed_names_the_unit_to_deploy_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake([job("[dev other] Load raw", 31)])
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert plan(write_project(tmp_path), "serve") == 4
    assert "deploy unit ingest first" in capsys.readouterr().err
    assert "bundle plan" not in fake.commands()


def test_an_ambiguous_name_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(deploy, "run_cli", Fake([job("Load raw", 11), job("Load raw", 12)]))
    assert plan(write_project(tmp_path), "serve") == 4
    assert "2 jobs are named 'Load raw'" in capsys.readouterr().err


def test_a_unit_that_starts_no_other_unit_resolves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake([], planned="jobs.load")
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert plan(write_project(tmp_path), "ingest") == 0, capsys.readouterr().err
    assert fake.commands() == ["bundle plan"]
    assert JOB_IDS_ENV not in fake.env_of("plan")


def test_apply_resolves_again_for_the_freshness_check_and_the_deploy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake([job("Load raw", 11)])
    monkeypatch.setattr(deploy, "run_cli", fake)
    root = write_project(tmp_path)
    saved = tmp_path / "plan.json"
    assert plan(root, "serve", "--save", str(saved)) == 0
    fake.calls.clear()
    assert main(["--profile", "p", "--target", "dev", "bundle", "apply", str(saved), "--apply"]) == 0
    capsys.readouterr()
    assert json.loads(fake.env_of("plan")[JOB_IDS_ENV]) == {"Load raw": 11}
    assert json.loads(fake.env_of("deploy")[JOB_IDS_ENV]) == {"Load raw": 11}


def test_units_lists_contracts_and_the_deploy_order(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--json", "bundle", "units", "--project", str(write_project(tmp_path))])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["order"] == ["ingest", "serve"]
    assert {unit["name"]: unit["after"] for unit in payload["units"]} == {"ingest": [], "serve": ["ingest"]}
    assert payload["contracts"] == [
        {
            "consumer": "jobs.report",
            "kind": "run_job",
            "producer": "jobs.load",
            "producer_unit": "ingest",
            "unit": "serve",
        }
    ]
    assert main(["bundle", "units", "--project", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "deploy order: ingest, serve" in text
    assert "contract run_job: jobs.report (serve) -> jobs.load (ingest)" in text


def test_an_uncontracted_cross_unit_edge_fails_validate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = write_project(tmp_path, TOML.replace('contracts = { "main.raw.pull" = "run_job:load" }\n', ""))
    assert main(["--json", "bundle", "validate", "--project", str(root)]) == 4
    codes = {item["code"] for item in json.loads(capsys.readouterr().out)["diagnostics"]}
    assert "cross_unit_edge" in codes
