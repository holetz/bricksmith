"""``bricksmith publish`` on a synthetic staged run: preview, publication, an injected failure, groups and guards."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith import protection
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE, EXIT_VALIDATION
from bricksmith.publish import PublishRecord, cli
from bricksmith.publish.swap import InMemoryPublisher
from bricksmith.runner import InMemoryTableIO, run_entrypoint

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows([{"zone": "east", "visits": 1}])


    class ZoneVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows({"zone": row["zone"], "visits": row["visits"] * 10} for row in ctx.read("raw_visits"))
"""
TOML = '[staging]\nschema_suffix = "_wip"\n\n[publish.groups]\nzones = ["*.zone_*"]\n'
RAW, ZONES = "main.web.raw_visits", "main.web.zone_visits"
RAW_WIP, ZONES_WIP = "main.web_wip.raw_visits", "main.web_wip.zone_visits"
CONSUMED = [{"zone": "east", "visits": 0}]


class Failing(InMemoryPublisher):
    """Raises when publishing ``fail``."""

    def __init__(self, io: InMemoryTableIO, fail: str) -> None:
        super().__init__(io)
        self.fail = fail

    def swap(self, staging: str, consumed: str) -> None:
        if consumed == self.fail:
            msg = f"injected failure publishing {consumed}"
            raise RuntimeError(msg)
        super().swap(staging, consumed)


@pytest.fixture
def publish_cli_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("BRICKSMITH_TARGET", raising=False)
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    return tmp_path


@pytest.fixture
def publish_cli_staged(publish_cli_root: Path) -> InMemoryTableIO:
    """Plan and apply a staged run of both tables, keeping the plan and the report in the project."""
    plan = publish_cli_root / "plan.json"
    assert (
        main(["run", "plan", "--project", str(publish_cli_root), "--task", ZONES, "--stage", "--out", str(plan)])
        == EXIT_OK
    )
    io = InMemoryTableIO({RAW: list(CONSUMED), ZONES: list(CONSUMED)})
    run = [
        "--project",
        str(publish_cli_root),
        "--plan",
        str(plan),
        "--no-input-check",
        "--report",
        str(publish_cli_root / "report.json"),
    ]
    assert run_entrypoint(run, table_io=io) == EXIT_OK
    return io


def use(monkeypatch: pytest.MonkeyPatch, backend: InMemoryPublisher) -> None:
    monkeypatch.setattr(cli, "publisher_factory", lambda _context: backend)


def args(publish_cli_root: Path, *more: str) -> list[str]:
    return ["publish", "--project", str(publish_cli_root), "--plan", str(publish_cli_root / "plan.json"), *more]


def test_without_apply_the_group_is_previewed_and_nothing_changes(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    backend = InMemoryPublisher(publish_cli_staged)
    use(monkeypatch, backend)
    assert main(args(publish_cli_root, "--report", str(publish_cli_root / "report.json"))) == EXIT_OK
    text = capsys.readouterr().out
    assert "group all  (2 tables; preview" in text
    assert f"publish  {RAW} <- {RAW_WIP}  version 0  task {RAW}" in text
    assert f"publish  {ZONES} <- {ZONES_WIP}  version 0  task {ZONES}" in text
    assert backend.calls == []
    assert publish_cli_staged.tables[ZONES] == CONSUMED


def test_apply_publishes_the_staged_tables_and_writes_the_record(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use(monkeypatch, InMemoryPublisher(publish_cli_staged))
    out = publish_cli_root / "publish.json"
    code = main(args(publish_cli_root, "--report", str(publish_cli_root / "report.json"), "--out", str(out), "--apply"))
    text = capsys.readouterr().out
    assert code == EXIT_OK
    assert publish_cli_staged.tables[ZONES] == [{"zone": "east", "visits": 10}]
    assert publish_cli_staged.tables[RAW] == [{"zone": "east", "visits": 1}]
    assert "outcome    published  (group all)" in text
    record = PublishRecord.from_json(out.read_text(encoding="utf-8"))
    assert record.outcome == "published"
    assert [(d.consumed, d.previous_version) for d in record.destinations] == [(RAW, 0), (ZONES, 0)]


def test_an_injected_failure_in_the_middle_leaves_every_consumed_table_unchanged(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use(monkeypatch, Failing(publish_cli_staged, ZONES))
    out = publish_cli_root / "publish.json"
    code = main(args(publish_cli_root, "--out", str(out), "--drop-staging", "--apply"))
    text = capsys.readouterr().out
    assert code == EXIT_RUN_FAILED
    assert publish_cli_staged.tables[RAW] == CONSUMED
    assert publish_cli_staged.tables[ZONES] == CONSUMED
    assert RAW_WIP in publish_cli_staged.tables
    assert f"restored     {RAW} <- {RAW_WIP}  previous version 0" in text
    assert "outcome    rolled_back" in text
    assert json.loads(out.read_text(encoding="utf-8"))["outcome"] == "rolled_back"


def test_a_declared_group_publishes_only_its_members(
    publish_cli_root: Path, publish_cli_staged: InMemoryTableIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, InMemoryPublisher(publish_cli_staged))
    assert main(args(publish_cli_root, "--group", "zones", "--apply")) == EXIT_OK
    assert publish_cli_staged.tables[ZONES] == [{"zone": "east", "visits": 10}]
    assert publish_cli_staged.tables[RAW] == CONSUMED
    assert main(args(publish_cli_root, "--group", "nightly")) == EXIT_USAGE


def test_a_failed_task_in_the_report_refuses_the_group(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use(monkeypatch, InMemoryPublisher(publish_cli_staged))
    report = publish_cli_root / "report.json"
    data = json.loads(report.read_text(encoding="utf-8"))
    data["results"][-1]["state"] = "failed"
    report.write_text(json.dumps(data), encoding="utf-8")
    assert main(args(publish_cli_root, "--report", str(report), "--apply")) == EXIT_VALIDATION
    assert "whole or not at all" in capsys.readouterr().err
    assert publish_cli_staged.tables[ZONES] == CONSUMED


def test_a_protected_destination_needs_a_publish_grant(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = json.loads((publish_cli_root / "plan.json").read_text(encoding="utf-8"))
    for entry in plan["entries"]:
        for target in entry["targets"]:
            target["protected"] = True
    del plan["fingerprint"]
    (publish_cli_root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    use(monkeypatch, InMemoryPublisher(publish_cli_staged))
    assert main(args(publish_cli_root)) == EXIT_OK
    assert f"protected: needs --authorize {ZONES}:publish" in capsys.readouterr().out
    assert main(args(publish_cli_root, "--apply")) == EXIT_VALIDATION
    assert "protected destinations need --authorize" in capsys.readouterr().err
    assert publish_cli_staged.tables[ZONES] == CONSUMED
    grants = ["--authorize", f"{RAW}:publish", "--authorize", f"{ZONES}:publish"]
    assert main(args(publish_cli_root, *grants, "--apply")) == EXIT_OK
    assert publish_cli_staged.tables[ZONES] == [{"zone": "east", "visits": 10}]


def test_a_protected_deploy_target_needs_a_declared_origin(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    toml = publish_cli_root / "bricksmith.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '\n[targets.prod]\nprotected = true\norigins = ["svc-pipeline"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(protection, "workspace_principal", lambda _context: "someone")
    use(monkeypatch, InMemoryPublisher(publish_cli_staged))
    assert main(args(publish_cli_root, "--target", "prod", "--apply")) != EXIT_OK
    assert "not a declared origin" in capsys.readouterr().err
    assert publish_cli_staged.tables[ZONES] == CONSUMED


def test_a_plan_that_is_not_staged_is_refused(
    publish_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(
            [
                "run",
                "plan",
                "--project",
                str(publish_cli_root),
                "--task",
                ZONES,
                "--out",
                str(publish_cli_root / "plan.json"),
            ]
        )
        == EXIT_OK
    )
    use(monkeypatch, InMemoryPublisher(InMemoryTableIO()))
    capsys.readouterr()
    assert main(args(publish_cli_root)) == EXIT_VALIDATION
    assert "not a staged plan" in capsys.readouterr().err


def test_a_changed_staging_rule_makes_the_plan_stale(
    publish_cli_root: Path, publish_cli_staged: InMemoryTableIO
) -> None:
    (publish_cli_root / "bricksmith.toml").write_text('[staging]\nschema_suffix = "_other"\n', encoding="utf-8")
    assert main(args(publish_cli_root)) == EXIT_VALIDATION
    assert publish_cli_staged.tables[ZONES] == CONSUMED


def published(
    publish_cli_root: Path, publish_cli_staged: InMemoryTableIO, monkeypatch: pytest.MonkeyPatch
) -> tuple[InMemoryPublisher, Path]:
    backend = InMemoryPublisher(publish_cli_staged)
    use(monkeypatch, backend)
    out = publish_cli_root / "publish.json"
    assert main(args(publish_cli_root, "--out", str(out), "--apply")) == EXIT_OK
    assert publish_cli_staged.tables[ZONES] == [{"zone": "east", "visits": 10}]
    return backend, out


def rollback_args(publish_cli_root: Path, record: Path, *more: str) -> list[str]:
    return ["publish", "rollback", str(record), "--project", str(publish_cli_root), *more]


def test_rollback_restores_the_published_group_to_its_recorded_versions(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, out = published(publish_cli_root, publish_cli_staged, monkeypatch)
    capsys.readouterr()
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_OK
    text = capsys.readouterr().out
    assert publish_cli_staged.tables[RAW] == CONSUMED
    assert publish_cli_staged.tables[ZONES] == CONSUMED
    assert "outcome    rolled_back  (group all)" in text
    assert json.loads(out.read_text(encoding="utf-8"))["outcome"] == "rolled_back"


def test_rollback_without_apply_previews_and_changes_nothing(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    backend, out = published(publish_cli_root, publish_cli_staged, monkeypatch)
    before, calls = out.read_text(encoding="utf-8"), list(backend.calls)
    capsys.readouterr()
    assert main(rollback_args(publish_cli_root, out)) == EXIT_OK
    text = capsys.readouterr().out
    assert "preview, nothing changes without --apply" in text
    assert f"undo   {ZONES}  published  restore {ZONES} to version 0" in text
    assert backend.calls == calls
    assert out.read_text(encoding="utf-8") == before
    assert publish_cli_staged.tables[ZONES] == [{"zone": "east", "visits": 10}]


def test_rollback_can_write_the_updated_record_elsewhere(
    publish_cli_root: Path, publish_cli_staged: InMemoryTableIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, out = published(publish_cli_root, publish_cli_staged, monkeypatch)
    elsewhere = publish_cli_root / "rolled.json"
    assert main(rollback_args(publish_cli_root, out, "--out", str(elsewhere), "--apply")) == EXIT_OK
    assert json.loads(elsewhere.read_text(encoding="utf-8"))["outcome"] == "rolled_back"
    assert json.loads(out.read_text(encoding="utf-8"))["outcome"] == "published"


def test_a_failed_restore_exits_non_zero_and_a_second_rollback_finishes_it(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    backend, out = published(publish_cli_root, publish_cli_staged, monkeypatch)

    class Stuck(InMemoryPublisher):
        def restore(self, consumed: str, version: int) -> None:
            if consumed == RAW:
                msg = "injected restore failure"
                raise RuntimeError(msg)
            super().restore(consumed, version)

    stuck = Stuck(publish_cli_staged)
    stuck.history = backend.history
    use(monkeypatch, stuck)
    capsys.readouterr()
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_RUN_FAILED
    text = capsys.readouterr().out
    assert "outcome    rollback_incomplete" in text
    assert f"finish by hand: restore {RAW} to version 0" in text
    assert publish_cli_staged.tables[ZONES] == CONSUMED
    assert json.loads(out.read_text(encoding="utf-8"))["outcome"] == "rollback_incomplete"
    use(monkeypatch, backend)
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_OK
    assert publish_cli_staged.tables[RAW] == CONSUMED


def test_a_record_already_rolled_back_or_still_publishing_or_not_a_record_is_refused(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, out = published(publish_cli_root, publish_cli_staged, monkeypatch)
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_OK
    capsys.readouterr()
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_VALIDATION
    assert "already rolled back" in capsys.readouterr().err
    assert main(rollback_args(publish_cli_root, out)) == EXIT_VALIDATION
    data = json.loads(out.read_text(encoding="utf-8"))
    data["outcome"] = "publishing"
    out.write_text(json.dumps(data), encoding="utf-8")
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_VALIDATION
    assert "not a finished publication" in capsys.readouterr().err
    out.write_text(json.dumps({"hello": 1}), encoding="utf-8")
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_VALIDATION
    assert "unsupported publish record version" in capsys.readouterr().err
    out.write_text(json.dumps({"version": 1}), encoding="utf-8")
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_CONFIG
    assert "is not a publish record" in capsys.readouterr().err
    assert main(rollback_args(publish_cli_root, publish_cli_root / "missing.json")) == EXIT_USAGE
    assert main(["publish", "rollback", "--project", str(publish_cli_root)]) == EXIT_USAGE


def test_publish_needs_a_plan_and_rollback_a_record(
    publish_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use(monkeypatch, InMemoryPublisher(InMemoryTableIO()))
    assert main(["publish", "--project", str(publish_cli_root)]) == EXIT_USAGE
    assert "publish needs --plan" in capsys.readouterr().err
    assert main(["publish", "stray.json", "--project", str(publish_cli_root)]) == EXIT_USAGE


def test_a_rollback_of_a_protected_deploy_target_needs_a_declared_origin(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, out = published(publish_cli_root, publish_cli_staged, monkeypatch)
    toml = publish_cli_root / "bricksmith.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '\n[targets.prod]\nprotected = true\norigins = ["svc-pipeline"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(protection, "workspace_principal", lambda _context: "someone")
    assert main(rollback_args(publish_cli_root, out, "--target", "prod", "--apply")) != EXIT_OK
    assert "not a declared origin" in capsys.readouterr().err
    assert publish_cli_staged.tables[ZONES] == [{"zone": "east", "visits": 10}]


def test_a_destination_with_short_history_retention_refuses_publication(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    toml = publish_cli_root / "bricksmith.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + "\n[publish]\nmin_retention_days = 7\n", encoding="utf-8")
    backend = InMemoryPublisher(publish_cli_staged)
    backend.retention[ZONES] = 1.0
    use(monkeypatch, backend)
    assert main(args(publish_cli_root, "--apply")) == EXIT_VALIDATION
    assert f"{ZONES} (1 days)" in capsys.readouterr().err
    assert backend.calls == []
    assert publish_cli_staged.tables[ZONES] == CONSUMED
    backend.retention[ZONES] = 7.0
    assert main(args(publish_cli_root, "--apply")) == EXIT_OK


def test_rollback_refuses_a_table_moved_after_publication_unless_forced(
    publish_cli_root: Path,
    publish_cli_staged: InMemoryTableIO,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, out = published(publish_cli_root, publish_cli_staged, monkeypatch)
    publish_cli_staged.tables[ZONES] = [{"zone": "later", "visits": 99}]
    capsys.readouterr()
    assert main(rollback_args(publish_cli_root, out)) == EXIT_OK
    preview = capsys.readouterr().out
    assert f"DRIFTED {ZONES}: now at version 2, but the publication produced 1" in preview
    assert "unless --force" in preview
    assert main(rollback_args(publish_cli_root, out, "--apply")) == EXIT_VALIDATION
    assert publish_cli_staged.tables[ZONES] == [{"zone": "later", "visits": 99}]
    assert "the tables changed after this publication" in capsys.readouterr().err
    assert main(rollback_args(publish_cli_root, out, "--apply", "--force")) == EXIT_OK
    assert publish_cli_staged.tables[ZONES] == CONSUMED
