"""``run submit``: a saved load sheet runs as a one-off job with a named compute profile and its ceiling.

Synthetic projects in ``tmp_path`` and an in-memory submitter: no Spark and no workspace.
"""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.compute_policy import ComputePolicyError
from bricksmith.context import ExecutionContext
from bricksmith.dab.spec import BundleSettings, ClusterSpec
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION, UsageError, ValidationError
from bricksmith.runner import service
from bricksmith.runner import submit as launcher
from bricksmith.runner.entrypoint import run_entrypoint
from bricksmith.runner.load import LoadSheet, PeriodLoad, TaskLoad
from bricksmith.runner.submit import DuplicateRunError, built_tasks, prepare_submit, run_name, submit
from tests.unit.execution.test_load_sheet_cli import PROJECT, RANGE, RowsIO, fresh

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

ROOT = "/Workspace/Users/someone/.bundle/demo/dev/files"
WHEEL = "/Volumes/main/libs/wheels/demo-1.0-py3-none-any.whl"
CLUSTERS = {"big": ClusterSpec("big", "15.4.x-scala2.12", "m5.xlarge", num_workers=4)}


class FakeSubmitter:
    def __init__(self, active: Mapping[str, int] | None = None) -> None:
        self.active = dict(active or {})
        self.uploads: list[tuple[str, bytes]] = []
        self.bodies: list[Mapping[str, Any]] = []

    def active_runs(self) -> Mapping[str, int]:
        return self.active

    def upload(self, path: str, data: bytes) -> None:
        self.uploads.append((path, data))

    def submit(self, body: Mapping[str, Any]) -> int:
        self.bodies.append(body)
        return 42


def sheet(verdict: str = "run", ceiling: int | None = 600) -> LoadSheet:
    tasks = (
        TaskLoad("main.sales.daily", (PeriodLoad("2026-01-31", "build", "no history"),), 120.0),
        TaskLoad("main.sales.monthly", (PeriodLoad("2026-01-31", "fresh", "write w1"),), 60.0),
    )
    return LoadSheet(verdict, "the load fits", tasks, (), 120.0, ceiling)


def context(target: str = "dev") -> ExecutionContext:
    return ExecutionContext(environment="free", bundle_target=target)


def test_the_run_name_digests_the_target_and_the_tasks_built() -> None:
    built = built_tasks(sheet())
    assert built == ("main.sales.daily",)
    name = run_name("dev", built)
    assert name.startswith("bricksmith-submit dev ") and len(name.rsplit(" ", 1)[-1]) == 12
    assert name == run_name("dev", built) != run_name("prod", built) != run_name("dev", ("other",))


def test_a_serverless_request_runs_the_entrypoint_with_the_sheet_under_the_ceiling() -> None:
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT, env="free")
    body = request.body
    assert body["timeout_seconds"] == 600
    assert body["run_name"] == request.run_name
    (task,) = body["tasks"]
    assert task["environment_key"] == "bricksmith" and "new_cluster" not in task
    assert body["environments"][0]["spec"] == {"environment_version": "3", "dependencies": [WHEEL]}
    assert task["python_wheel_task"]["entry_point"] == "bricksmith-run"
    parameters = task["python_wheel_task"]["parameters"]
    assert parameters[:6] == ["--project", ROOT, "--target", "dev", "--env", "free"]
    assert parameters[-2:] == ["--sheet", request.sheet_path]
    assert request.sheet_path.startswith(f"{ROOT}/.bricksmith/submit/")
    assert request.problems() == ()


def test_a_declared_cluster_gets_a_new_cluster_and_libraries_instead_of_environments() -> None:
    settings = BundleSettings(wheel=WHEEL, clusters=CLUSTERS)
    request = prepare_submit(sheet(), settings, target="dev", compute="big", root=ROOT)
    (task,) = request.body["tasks"]
    assert "environments" not in request.body and "environment_key" not in task
    assert task["new_cluster"]["node_type_id"] == "m5.xlarge" and task["new_cluster"]["num_workers"] == 4
    assert task["libraries"] == [{"whl": WHEEL}]
    assert request.body["timeout_seconds"] == 600


def test_an_unknown_compute_names_the_declared_profiles() -> None:
    with pytest.raises(UsageError, match=r"declared: big"):
        prepare_submit(sheet(), BundleSettings(clusters=CLUSTERS), target="dev", compute="huge")


def test_the_cost_is_the_rate_times_the_estimate_and_the_ceiling() -> None:
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT, rate=36.0)
    assert request.cost == (1.2, 6.0)
    assert prepare_submit(sheet(), BundleSettings(), target="dev").cost is None


@pytest.mark.parametrize(
    ("built", "match"),
    [
        (lambda: prepare_submit(sheet("reduce"), BundleSettings(wheel=WHEEL), target="d", root=ROOT), "says reduce"),
        (lambda: prepare_submit(sheet(ceiling=None), BundleSettings(wheel=WHEEL), target="d", root=ROOT), "ceiling"),
        (lambda: prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="d"), "--root"),
        (lambda: prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="d", root="/Users/x"), "/Workspace/"),
        (lambda: prepare_submit(sheet(), BundleSettings(), target="d", root=ROOT), "no wheel"),
        (lambda: prepare_submit(sheet(), BundleSettings(wheel="./dist/*.whl"), target="d", root=ROOT), "glob"),
    ],
)
def test_a_request_that_cannot_run_is_refused_before_any_remote_call(built: Any, match: str, tmp_path: Path) -> None:  # noqa: ANN401
    submitter = FakeSubmitter()
    with pytest.raises(ValidationError, match=match):
        submit(built(), sheet(), project_root=tmp_path, context=context(), submitter=submitter)
    assert submitter.uploads == [] and submitter.bodies == []


def test_apply_uploads_the_sheet_and_submits_the_body(tmp_path: Path) -> None:
    submitter = FakeSubmitter()
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT)
    assert submit(request, sheet(), project_root=tmp_path, context=context(), submitter=submitter) == 42
    assert submitter.uploads[0][0] == request.sheet_path
    assert LoadSheet.from_json(submitter.uploads[0][1].decode()).ceiling_seconds == 600
    assert submitter.bodies == [request.body]


def test_a_second_active_run_of_the_same_target_is_refused(tmp_path: Path) -> None:
    request = prepare_submit(sheet(), BundleSettings(wheel=WHEEL), target="dev", root=ROOT)
    submitter = FakeSubmitter({request.run_name: 7})
    with pytest.raises(DuplicateRunError, match=r"run 7 of the same target is still active") as raised:
        submit(request, sheet(), project_root=tmp_path, context=context(), submitter=submitter)
    assert raised.value.code == "duplicate_run"
    assert submitter.uploads == [] and submitter.bodies == []


def test_a_disallowed_compute_is_refused_by_the_compute_policy(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[targets.dev]\ncompute = ["serverless"]\n', encoding="utf-8")
    settings = BundleSettings(wheel=WHEEL, clusters=CLUSTERS)
    request = prepare_submit(sheet(), settings, target="dev", compute="big", root=ROOT)
    submitter = FakeSubmitter()
    with pytest.raises(ComputePolicyError, match=r"job-cluster:big") as raised:
        submit(request, sheet(), project_root=tmp_path, context=context(), submitter=submitter)
    assert raised.value.code == "compute_not_allowed"
    assert submitter.uploads == [] and submitter.bodies == []
    serverless = prepare_submit(sheet(), settings, target="dev", root=ROOT)
    assert submit(serverless, sheet(), project_root=tmp_path, context=context(), submitter=submitter) == 42


@pytest.fixture
def submit_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, RowsIO]:
    path = tmp_path / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    io = RowsIO()
    monkeypatch.setattr(service, "default_table_io", lambda *_args, **_kwargs: io)
    monkeypatch.setattr("bricksmith.runner.load.git_code_check", lambda _root: lambda _rev, _path: False)
    return tmp_path, io


def saved_sheet(root: Path, monkeypatch: pytest.MonkeyPatch, *fresh_periods: str) -> Path:
    fresh(monkeypatch, *fresh_periods)
    out = root / "sheet.json"
    args = ["run", "plan", "--project", str(root), "--period", RANGE, "--sheet", "--budget", "600", "--out", str(out)]
    assert main(args) == EXIT_OK
    return out


def test_run_submit_previews_by_default_and_submits_nothing(
    submit_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = submit_project
    monkeypatch.setattr(service, "past_durations", lambda _project: {"main.sales.monthly_sales": 120.0})
    out = saved_sheet(root, monkeypatch, "2026-01-31", "2026-02-28")
    (root / "bricksmith.toml").write_text(f'[bundle]\nwheel = "{WHEEL}"\n', encoding="utf-8")
    capsys.readouterr()
    submitter = FakeSubmitter()
    monkeypatch.setattr(launcher, "sdk_submitter", lambda _context: submitter)
    base = ["run", "submit", "--project", str(root), "--sheet", str(out), "--target", "dev", "--root", ROOT]
    assert main([*base, "--rate", "36"]) == EXIT_OK
    text = capsys.readouterr().out
    assert "ceiling 240 s (the run's timeout)" in text and "compute  serverless" in text
    assert "cost     ~1.20 (at most 2.40) at 36 per hour" in text and "preview  nothing submitted" in text
    assert submitter.uploads == [] and submitter.bodies == []
    assert main([*base, "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["body"]["timeout_seconds"] == 240 and payload["run_id"] is None


def test_run_submit_apply_submits_once_and_refuses_the_duplicate(
    submit_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = submit_project
    out = saved_sheet(root, monkeypatch, "2026-01-31", "2026-02-28")
    submitter = FakeSubmitter()
    monkeypatch.setattr(launcher, "sdk_submitter", lambda _context: submitter)
    base = ["run", "submit", "--project", str(root), "--sheet", str(out), "--target", "dev", "--root", ROOT]
    assert main([*base, "--wheel", WHEEL, "--apply"]) == EXIT_OK
    assert "submitted run 42" in capsys.readouterr().out
    assert submitter.bodies[0]["timeout_seconds"] == 600
    submitter.active[str(submitter.bodies[0]["run_name"])] = 42
    assert main([*base, "--wheel", WHEEL, "--apply"]) == EXIT_VALIDATION
    assert "error[duplicate_run]: run 42 of the same target is still active" in capsys.readouterr().err
    assert len(submitter.bodies) == 1 and len(submitter.uploads) == 1


def test_run_submit_preview_reports_what_apply_would_refuse(
    submit_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = submit_project
    out = saved_sheet(root, monkeypatch, "2026-01-31", "2026-02-28", "2026-03-31")
    capsys.readouterr()
    assert main(["run", "submit", "--project", str(root), "--sheet", str(out), "--target", "dev"]) == EXIT_VALIDATION
    text = capsys.readouterr().out
    assert "refused  the load sheet says do-not-run" in text and "refused  --root" in text
    assert main(["run", "submit", "--project", str(root), "--sheet", str(out)]) == EXIT_USAGE


def test_the_entrypoint_runs_a_saved_sheet_under_its_ceiling(
    submit_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, io = submit_project
    out = saved_sheet(root, monkeypatch, "2026-01-31", "2026-02-28")
    seen: list[object] = []
    original = service.apply_plan

    def spy(*args: object, **kwargs: object) -> object:
        seen.append(kwargs.get("ceiling"))
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "apply_plan", spy)
    assert run_entrypoint(["--project", str(root), "--sheet", str(out), "--no-input-check"], table_io=io) == EXIT_OK
    assert io.periods == ["2026-03-31"]
    assert seen and all(isinstance(c, float) and 0 < c <= 600 for c in seen)


def test_the_entrypoint_refuses_a_sheet_whose_verdict_is_not_run(
    submit_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, io = submit_project
    fresh(monkeypatch, "2026-01-31", "2026-02-28", "2026-03-31")
    out = root / "sheet.json"
    assert main(["run", "plan", "--project", str(root), "--period", RANGE, "--sheet", "--out", str(out)]) == EXIT_OK
    assert run_entrypoint(["--project", str(root), "--sheet", str(out)], table_io=io) == EXIT_VALIDATION
    assert io.periods == []
