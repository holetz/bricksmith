"""``bricksmith bundle units`` and ``--unit`` on a synthetic two-unit project; the Databricks CLI is faked."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import deploy

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

TASKS = {
    "catalogs/main/raw/pull.py": 'class Pull(Task):\n    outputs = "a"\n    def run(self, ctx): ...\n',
    "catalogs/main/sales/orders.py": 'class Orders(Task):\n    outputs = "orders"\n    def run(self, ctx): ...\n',
}

TOML = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"

[jobs.load]
select = ["main.raw.*"]

[jobs.report]
select = ["main.sales.*"]

[units.ingest]
select = ["main.raw.*"]

[units.serve]
root = "deploy/serve"
select = ["main.sales.*"]
"""

INGEST = {"jobs.load", "schemas.main_raw"}
SERVE = {"jobs.report", "schemas.main_sales"}


def write_project(root: Path, toml: str = TOML) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("from bricksmith.tasks import Task\n" + text, encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(toml), encoding="utf-8")
    return root


def run_json(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, Any]:
    code = main(["--json", *argv])
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)


def test_units_lists_every_address_under_exactly_one_unit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, payload = run_json(capsys, "bundle", "units", "--project", str(write_project(tmp_path)))
    assert code == 0
    owned = {unit["name"]: {item["address"] for item in unit["owns"]} for unit in payload["units"]}
    assert owned == {"ingest": INGEST, "serve": SERVE}
    assert [unit["root"] for unit in payload["units"]] == ["units/ingest", "deploy/serve"]
    assert main(["bundle", "units", "--project", str(tmp_path)]) == 0
    assert "  jobs.report  (1 of 1 tasks)" in capsys.readouterr().out


def test_units_without_declared_units(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = write_project(tmp_path, TOML.split("[units.ingest]", maxsplit=1)[0])
    assert main(["bundle", "units", "--project", str(root)]) == 0
    assert "no deployment units declared" in capsys.readouterr().out


def test_resources_for_one_unit_list_no_other_units_resource(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path)
    code, payload = run_json(capsys, "bundle", "resources", "--project", str(root), "--unit", "ingest")
    assert code == 0
    assert payload["unit"] == "ingest"
    listed = {f"jobs.{j['key']}" for j in payload["jobs"]} | {f"schemas.{s['key']}" for s in payload["schemas"]}
    assert listed == INGEST
    assert set(payload["owners"]) == INGEST | SERVE
    code, payload = run_json(capsys, "bundle", "validate", "--project", str(root), "--unit", "serve")
    assert (code, payload["ok"], payload["counts"]["jobs"], payload["unit"]) == (0, True, 1, "serve")


def test_ownership_errors_fail_validation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = write_project(tmp_path, TOML.replace('serve"\nselect = ["main.sales.*"]', 'serve"\nselect = ["main.*"]'))
    code, payload = run_json(capsys, "bundle", "validate", "--project", str(root))
    assert code == 4
    assert "unit_overlap" in {item["code"] for item in payload["diagnostics"]}


@pytest.mark.parametrize(
    ("toml", "message"),
    [(TOML, "unknown deployment unit 'nope'"), (TOML.split("[units.ingest]", maxsplit=1)[0], "declares no units")],
)
def test_unit_option_is_checked(tmp_path: Path, capsys: pytest.CaptureFixture[str], toml: str, message: str) -> None:
    root = write_project(tmp_path, toml)
    assert main(["bundle", "resources", "--project", str(root), "--unit", "nope"]) == 2
    assert message in capsys.readouterr().err


class Fake:
    """Answer ``bundle plan`` with ``document`` and record each call's arguments and working directory."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self.stdout = json.dumps(document)
        self.calls: list[tuple[list[str], Path]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:
        del env
        self.calls.append((list(args), cwd))
        return deploy.CliResult(0, self.stdout if args[:2] == ["bundle", "plan"] else "deployed", "")


def plan_of(*keys: str) -> dict[str, Any]:
    return {"plan_version": 2, "plan": {f"resources.{key}": {"action": "create"} for key in keys}}


def test_plan_of_a_unit_runs_in_its_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path)
    fake = Fake(plan_of("jobs.report", "schemas.main_sales"))
    monkeypatch.setattr(deploy, "run_cli", fake)
    code, payload = run_json(capsys, "bundle", "plan", "--project", str(root), "--unit", "serve")
    assert code == 0
    assert payload["unit"] == "serve"
    assert {item["key"] for item in payload["resources"]} == {f"resources.{a}" for a in SERVE}
    assert fake.calls[0][1] == root.resolve() / "deploy" / "serve"


def test_plan_of_a_unit_fails_on_another_units_resource(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path)
    monkeypatch.setattr(deploy, "run_cli", Fake(plan_of("jobs.report", "jobs.load")))
    assert main(["bundle", "plan", "--project", str(root), "--unit", "serve"]) == 4
    assert "resources.jobs.load (unit ingest)" in capsys.readouterr().err


def test_plan_of_a_project_with_units_needs_a_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake(plan_of())
    monkeypatch.setattr(deploy, "run_cli", fake)
    assert main(["bundle", "plan", "--project", str(write_project(tmp_path))]) == 2
    assert "plan one with --unit" in capsys.readouterr().err
    assert fake.calls == []


def test_apply_of_a_saved_unit_plan_deploys_from_the_unit_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path)
    fake = Fake(plan_of("jobs.load"))
    monkeypatch.setattr(deploy, "run_cli", fake)
    saved = tmp_path / "plan.json"
    scope = ["--profile", "p", "--target", "dev", "bundle"]
    assert main([*scope, "plan", "--project", str(root), "--unit", "ingest", "--save", str(saved)]) == 0
    capsys.readouterr()
    assert deploy.load_plan(saved).unit == "ingest"
    code, payload = run_json(capsys, *scope, "apply", str(saved), "--apply")
    assert (code, payload["applied"], payload["unit"]) == (0, True, "ingest")
    deploy_call = fake.calls[-1]
    assert deploy_call[0][:2] == ["bundle", "deploy"]
    assert deploy_call[1] == root.resolve() / "units" / "ingest"
