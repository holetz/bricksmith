"""``bricksmith bundle units migrate``: a preview by default, ordered unbind and bind with ``--apply``; a fake CLI."""

from __future__ import annotations

import json
import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import deploy, migrate
from bricksmith.dab.adapter import UNIT_KEEP_ENV
from bricksmith.dab.model import GenieSpaceResource
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

TASKS = {
    "catalogs/main/raw/pull.py": 'class Pull(Task):\n    outputs = "a"\n    def run(self, ctx): ...\n',
    "catalogs/main/sales/orders.py": 'class Orders(Task):\n    outputs = "orders"\n    def run(self, ctx): ...\n',
}

JOBS = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"

[jobs.load]
select = ["main.raw.*"]

[jobs.report]
select = ["main.sales.*"]
"""

ONE_UNIT = """
[units.ingest]
select = ["main.*"]
"""

TWO_UNITS = """
[units.ingest]
select = ["main.raw.*"]

[units.serve]
root = "deploy/serve"
select = ["main.sales.*"]
"""


class FakeCli:
    def __init__(self, fail_at: int | None = None) -> None:
        self.fail_at = fail_at
        self.calls: list[tuple[list[str], Path, dict[str, str]]] = []

    def __call__(self, args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> deploy.CliResult:
        self.calls.append((list(args), cwd, dict(env)))
        if len(self.calls) == self.fail_at:
            return deploy.CliResult(1, "", "resource is not bound")
        return deploy.CliResult(0, "", "")


@pytest.fixture(autouse=True)
def unit_migrate_cli_clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv(UNIT_KEEP_ENV, raising=False)


def write_project(root: Path, units: str) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("from bricksmith.tasks import Task\n" + text, encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(JOBS) + textwrap.dedent(units), encoding="utf-8")
    return root


def split(root: Path, capsys: pytest.CaptureFixture[str], first: str = ONE_UNIT) -> Path:
    """Save `bundle units --json` of the deployed revision, then change the working tree to two units."""
    write_project(root, first)
    assert main(["--json", "bundle", "units", "--project", str(root)]) == 0
    before = root / "before.json"
    before.write_text(capsys.readouterr().out, encoding="utf-8")
    write_project(root, TWO_UNITS)
    return before


def run(
    root: Path,
    before: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cli: FakeCli,
    *flags: str,
) -> tuple[int, dict[str, Any], str]:
    def resolve_jobs(wanted: Mapping[str, str], context: object) -> dict[str, int]:
        del context
        if "missing" in wanted:
            msg = "job 'missing' is not deployed in this workspace"
            raise ValidationError(msg)
        return {name: 100 + index for index, name in enumerate(sorted(wanted))}

    monkeypatch.setattr(deploy, "run_cli", cli)
    monkeypatch.setattr(deploy, "resolve_jobs", resolve_jobs)
    argv = ["--json", "--profile", "p", "bundle", "units", "migrate", "--from", str(before), "--project", str(root)]
    code = main([*argv, *flags])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or "{}"), captured.err


def test_the_preview_reports_zero_recreations_and_calls_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = split(tmp_path, capsys)
    cli = FakeCli()
    code, payload, _ = run(tmp_path, before, monkeypatch, capsys, cli)
    assert code == 0
    assert payload["recreations"] == 0
    assert payload["applied"] is False
    assert [(m["address"], m["source"], m["destination"]) for m in payload["moves"]] == [
        ("jobs.report", "ingest", "serve"),
        ("schemas.main_sales", "ingest", "serve"),
    ]
    assert [(s["action"], s["address"]) for s in payload["steps"]] == [
        ("unbind", "jobs.report"),
        ("unbind", "schemas.main_sales"),
        ("bind", "jobs.report"),
        ("bind", "schemas.main_sales"),
    ]
    assert cli.calls == []
    assert main(["bundle", "units", "migrate", "--from", str(before), "--project", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("do not deploy a source unit before the migration")
    assert "recreations: 0\npreview: nothing unbound or bound (pass --apply)" in out


def test_apply_unbinds_from_the_source_then_binds_into_the_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = split(tmp_path, capsys)
    cli = FakeCli()
    code, payload, _ = run(tmp_path, before, monkeypatch, capsys, cli, "--apply")
    assert code == 0
    assert [(args, cwd) for args, cwd, _ in cli.calls] == [
        (["bundle", "deployment", "unbind", "report", "-p", "p"], tmp_path / "units/ingest"),
        (["bundle", "deployment", "unbind", "main_sales", "-p", "p"], tmp_path / "units/ingest"),
        (["bundle", "deployment", "bind", "report", "100", "--auto-approve", "-p", "p"], tmp_path / "deploy/serve"),
        (
            ["bundle", "deployment", "bind", "main_sales", "main.sales", "--auto-approve", "-p", "p"],
            tmp_path / "deploy/serve",
        ),
    ]
    kept = [env.get(UNIT_KEEP_ENV) for _, _, env in cli.calls]
    assert kept == [json.dumps(["jobs.report", "schemas.main_sales"])] * 2 + [None, None]
    assert [o["outcome"] for o in payload["outcomes"]] == ["unbound", "unbound", "bound", "bound"]
    assert payload["applied"] is True
    assert payload["deploy"] == ["ingest", "serve"]


def test_a_refusal_stops_the_run_and_reports_every_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = split(tmp_path, capsys)
    cli = FakeCli(fail_at=2)
    code, payload, _ = run(tmp_path, before, monkeypatch, capsys, cli, "--apply")
    assert code == 4
    assert len(cli.calls) == 2
    assert [o["outcome"] for o in payload["outcomes"]] == [
        "unbound",
        "failed (exit 1): resource is not bound",
        "not run",
        "not run",
    ]


def test_a_recreation_blocks_preview_and_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = split(tmp_path, capsys, ONE_UNIT.replace("ingest", "everything"))
    cli = FakeCli()
    for flags in ((), ("--apply",)):
        code, payload, _ = run(tmp_path, before, monkeypatch, capsys, cli, *flags)
        assert code == 4
        assert payload["recreations"] == 4
        assert payload["applied"] is False
    assert cli.calls == []


def test_an_identity_that_does_not_resolve_unbinds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = split(tmp_path, capsys)
    toml = tmp_path / "bricksmith.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("[jobs.report]\n", '[jobs.report]\nname = "missing"\n'))
    cli = FakeCli()
    code, _, err = run(tmp_path, before, monkeypatch, capsys, cli, "--apply")
    assert code == 4
    assert "not deployed in this workspace" in err
    assert cli.calls == []


def test_a_before_payload_without_units_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path, TWO_UNITS)
    before = tmp_path / "before.json"
    before.write_text('{"diagnostics": [], "ok": true, "units": []}', encoding="utf-8")
    code, _, err = run(root, before, monkeypatch, capsys, FakeCli())
    assert code == 3
    assert "--from-project" in err


def test_the_units_listing_is_unchanged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = write_project(tmp_path, TWO_UNITS)
    assert main(["--json", "bundle", "units", "--project", str(root)]) == 0
    assert [unit["name"] for unit in json.loads(capsys.readouterr().out)["units"]] == ["ingest", "serve"]


def space_move(how: str, value: str) -> migrate.Move:
    return migrate.Move("genie_spaces.sales", "a", "units/a", "b", "units/b", migrate.Identity(how, value))


def test_genie_spaces_resolve_by_title_and_are_never_guessed() -> None:
    sales = GenieSpaceResource("sales", "Sales questions", "w", "{}")
    assembly = cast("Any", SimpleNamespace(resources=SimpleNamespace(genie_spaces=(sales,))))
    step = migrate.Step(migrate.BIND, "genie_spaces.sales", "b", "units/b")
    migration = migrate.Migration((space_move("title", "Sales questions"),), (), (), (step,), ("a", "b"))

    def no_jobs(wanted: Mapping[str, str]) -> dict[str, int]:
        raise AssertionError(wanted)

    def remote(*titles: str) -> Callable[[], list[tuple[str, str]]]:
        return lambda: [(f"s-{index}", title) for index, title in enumerate(titles)]

    found = migrate.resolve(migration, assembly, {}, job_ids=no_jobs, remote=remote("Sales questions", "Other"))
    assert found == {"genie_spaces.sales": "s-0"}
    with pytest.raises(ValidationError, match=r"ambiguous genie_spaces\.sales"):
        migrate.resolve(migration, assembly, {}, job_ids=no_jobs, remote=remote("Sales questions", "Sales questions"))
    with pytest.raises(ValidationError, match="nothing was unbound"):
        migrate.resolve(migration, assembly, {}, job_ids=no_jobs, remote=remote("Other"))
    declared = migrate.Migration((space_move("declared", "s-9"),), (), (), (step,), ("a", "b"))
    assert migrate.resolve(declared, assembly, {}, job_ids=no_jobs, remote=remote()) == {"genie_spaces.sales": "s-9"}


def test_offline_identities_are_taken_as_is_and_never_proven_deployed() -> None:
    assembly = cast("Any", SimpleNamespace(resources=SimpleNamespace(genie_spaces=())))
    schema = migrate.Move(
        "schemas.never_deployed", "a", "units/a", "b", "units/b", migrate.Identity("schema", "main.never_deployed")
    )
    job = migrate.Move("jobs.nightly", "a", "units/a", "b", "units/b", migrate.Identity("name", "nightly"))
    migration = migrate.Migration((job, schema), (), (), (), ("a", "b"))
    asked: list[Mapping[str, str]] = []

    def job_ids(wanted: Mapping[str, str]) -> dict[str, int]:
        asked.append(wanted)
        return {"nightly": 7}

    def remote() -> list[tuple[str, str]]:
        msg = "no space binds by title"
        raise AssertionError(msg)

    found = migrate.resolve(migration, assembly, {}, job_ids=job_ids, remote=remote)
    assert found == {"jobs.nightly": "7", "schemas.never_deployed": "main.never_deployed"}
    assert asked == [{"nightly": "b"}]


def run_from_project(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cli: FakeCli,
    *flags: str,
) -> tuple[int, dict[str, Any], str]:
    monkeypatch.setattr(deploy, "run_cli", cli)
    monkeypatch.setattr(
        deploy, "resolve_jobs", lambda wanted, _context: {n: 100 + i for i, n in enumerate(sorted(wanted))}
    )
    argv = ["--json", "--profile", "p", "bundle", "units", "migrate", "--from-project", "--project", str(root)]
    code = main([*argv, *flags])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or "{}"), captured.err


def test_a_project_with_no_units_previews_the_move_out_of_its_root_and_calls_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_project(tmp_path, TWO_UNITS)
    cli = FakeCli()
    code, payload, _ = run_from_project(tmp_path, monkeypatch, capsys, cli)
    assert code == 0
    assert payload["recreations"] == 0
    assert payload["applied"] is False
    assert {m["source"] for m in payload["moves"]} == {migrate.PROJECT_UNIT}
    actions = [s["action"] for s in payload["steps"]]
    assert actions == sorted(actions, key=lambda a: a != "unbind")
    assert payload["deploy"] == ["ingest", "serve"]
    assert cli.calls == []


def test_apply_unbinds_in_the_project_root_with_the_keep_list_then_binds_into_the_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_project(tmp_path, TWO_UNITS)
    cli = FakeCli()
    code, payload, _ = run_from_project(tmp_path, monkeypatch, capsys, cli, "--apply")
    assert code == 0
    assert [o["outcome"] for o in payload["outcomes"]] == ["unbound"] * 4 + ["bound"] * 4
    unbinds = [(args, cwd, env) for args, cwd, env in cli.calls if args[2] == "unbind"]
    assert len(unbinds) == 4
    assert {cwd for _, cwd, _ in unbinds} == {tmp_path / "."}
    assert all("--auto-approve" not in args for args, _, _ in unbinds)
    kept = json.loads(unbinds[0][2][UNIT_KEEP_ENV])
    assert sorted(kept) == sorted(f"{s['address']}" for s in payload["steps"] if s["action"] == "unbind")
    assert all(env[UNIT_KEEP_ENV] == unbinds[0][2][UNIT_KEEP_ENV] for _, _, env in unbinds)
    binds = [(args, cwd) for args, cwd, _ in cli.calls if args[2] == "bind"]
    assert {cwd for _, cwd in binds} == {tmp_path / "units/ingest", tmp_path / "deploy/serve"}
    assert all("--auto-approve" in args for args, _ in binds)


def test_the_two_sources_are_exclusive_and_one_is_required(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_project(tmp_path, TWO_UNITS)
    base = ["bundle", "units", "migrate", "--project", str(tmp_path)]
    for extra in ([], ["--from", "x.json", "--from-project"]):
        assert main([*base, *extra]) == 2
        assert "--from" in capsys.readouterr().err


def test_from_project_still_needs_units_in_the_working_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_project(tmp_path, "")
    code, _, err = run_from_project(tmp_path, monkeypatch, capsys, FakeCli())
    assert code == 3
    assert "declares no deployment units" in err
