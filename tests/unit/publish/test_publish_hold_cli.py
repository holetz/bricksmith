"""``bricksmith publish`` with a publication gate: a held group, release, discard and the notices."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION
from bricksmith.publish import cli
from bricksmith.publish.hold import HoldRecord, discard, release
from bricksmith.publish.swap import InMemoryPublisher
from bricksmith.quality.publication_gate import GateReport, Item, TableVerdict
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
PUBLISHED_ZONES = [{"zone": "east", "visits": 10}]


@pytest.fixture
def publish_hold_cli_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("BRICKSMITH_TARGET", raising=False)
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    return tmp_path


@pytest.fixture
def publish_hold_cli_staged(publish_hold_cli_root: Path) -> InMemoryTableIO:
    plan = publish_hold_cli_root / "plan.json"
    assert (
        main(["run", "plan", "--project", str(publish_hold_cli_root), "--task", ZONES, "--stage", "--out", str(plan)])
        == EXIT_OK
    )
    io = InMemoryTableIO({RAW: list(CONSUMED), ZONES: list(CONSUMED)})
    run = [
        "--project",
        str(publish_hold_cli_root),
        "--plan",
        str(plan),
        "--no-input-check",
        "--report",
        str(publish_hold_cli_root / "report.json"),
    ]
    assert run_entrypoint(run, table_io=io) == EXIT_OK
    return io


@pytest.fixture
def backend(publish_hold_cli_staged: InMemoryTableIO, monkeypatch: pytest.MonkeyPatch) -> InMemoryPublisher:
    publisher = InMemoryPublisher(publish_hold_cli_staged)
    monkeypatch.setattr(cli, "publisher_factory", lambda _context: publisher)
    return publisher


def verdict(table: str, status: str, reason: str = "") -> TableVerdict:
    item = Item("check", "nullability zone", status, reason)
    return TableVerdict(table, table.replace(".web.", ".web_wip."), "g", (item,))


def write_gate(
    publish_hold_cli_root: Path, zones: str = "failed", raw: str = "passed", name: str = "gate.json"
) -> Path:
    report = GateReport("sales", (verdict(RAW, raw, "1 null"), verdict(ZONES, zones, "2 nulls")), {})
    path = publish_hold_cli_root / name
    path.write_text(report.to_json(), encoding="utf-8")
    return path


def args(publish_hold_cli_root: Path, *more: str) -> list[str]:
    return [
        "publish",
        "--project",
        str(publish_hold_cli_root),
        "--plan",
        str(publish_hold_cli_root / "plan.json"),
        *more,
    ]


def held_args(publish_hold_cli_root: Path, *more: str) -> list[str]:
    return args(
        publish_hold_cli_root,
        "--gate-report",
        str(publish_hold_cli_root / "gate.json"),
        "--hold",
        str(publish_hold_cli_root / "hold.json"),
        *more,
    )


def read_hold(publish_hold_cli_root: Path) -> HoldRecord:
    return HoldRecord.from_json((publish_hold_cli_root / "hold.json").read_text(encoding="utf-8"))


def test_a_held_group_is_previewed_without_writing_or_notifying(
    publish_hold_cli_root: Path,
    publish_hold_cli_staged: InMemoryTableIO,
    backend: InMemoryPublisher,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_gate(publish_hold_cli_root)

    code = main(held_args(publish_hold_cli_root, "--notify", str(publish_hold_cli_root / "notices.jsonl")))

    text = capsys.readouterr().out
    assert code == EXIT_VALIDATION
    assert f"{ZONES}: failed" in text
    assert "check nullability zone: failed (2 nulls)" in text
    assert "preview: would hold" in text
    assert not (publish_hold_cli_root / "hold.json").exists()
    assert not (publish_hold_cli_root / "notices.jsonl").exists()
    assert backend.calls == []
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED


def test_apply_holds_the_group_writes_the_record_and_notifies_and_changes_nothing(
    publish_hold_cli_root: Path,
    publish_hold_cli_staged: InMemoryTableIO,
    backend: InMemoryPublisher,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_gate(publish_hold_cli_root)

    code = main(held_args(publish_hold_cli_root, "--notify", str(publish_hold_cli_root / "notices.jsonl"), "--apply"))

    text = capsys.readouterr().out
    assert code == EXIT_VALIDATION
    assert "HELD: group all" in text
    assert "bricksmith publish release --hold" in text
    record = read_hold(publish_hold_cli_root)
    assert record.state == "held"
    assert [h.table for h in record.held] == [ZONES]
    notices = (publish_hold_cli_root / "notices.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(n)["kind"] for n in notices] == ["held"]
    assert backend.calls == []
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED
    assert RAW_WIP in publish_hold_cli_staged.tables
    assert ZONES_WIP in publish_hold_cli_staged.tables


def test_a_group_still_held_stops_again_without_a_second_notice(
    publish_hold_cli_root: Path,
    publish_hold_cli_staged: InMemoryTableIO,
    backend: InMemoryPublisher,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_gate(publish_hold_cli_root)
    notify = ("--notify", str(publish_hold_cli_root / "notices.jsonl"))
    assert main(held_args(publish_hold_cli_root, *notify, "--apply")) == EXIT_VALIDATION
    capsys.readouterr()

    assert main(held_args(publish_hold_cli_root, *notify, "--apply")) == EXIT_VALIDATION

    assert "still held" in capsys.readouterr().out
    assert len((publish_hold_cli_root / "notices.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    assert backend.calls == []
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED


@pytest.mark.usefixtures("publish_hold_cli_staged")
def test_a_gate_report_needs_a_hold_file(publish_hold_cli_root: Path, backend: InMemoryPublisher) -> None:
    write_gate(publish_hold_cli_root)

    assert (
        main(args(publish_hold_cli_root, "--gate-report", str(publish_hold_cli_root / "gate.json"), "--apply"))
        == EXIT_USAGE
    )
    assert backend.calls == []


@pytest.mark.usefixtures("backend")
def test_a_group_the_gate_passed_publishes_and_writes_no_hold(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    write_gate(publish_hold_cli_root, zones="passed")

    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_OK
    assert publish_hold_cli_staged.tables[ZONES] == PUBLISHED_ZONES
    assert not (publish_hold_cli_root / "hold.json").exists()


@pytest.mark.usefixtures("backend")
def test_a_failing_table_outside_the_group_does_not_hold_it(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    write_gate(publish_hold_cli_root, zones="passed", raw="failed")

    assert main(held_args(publish_hold_cli_root, "--group", "zones", "--apply")) == EXIT_OK
    assert publish_hold_cli_staged.tables[ZONES] == PUBLISHED_ZONES
    assert publish_hold_cli_staged.tables[RAW] == CONSUMED
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION


@pytest.mark.usefixtures("backend")
def test_a_released_hold_lets_the_group_publish_and_becomes_published(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    write_gate(publish_hold_cli_root)
    notify = ("--notify", str(publish_hold_cli_root / "notices.jsonl"))
    assert main(held_args(publish_hold_cli_root, *notify, "--apply")) == EXIT_VALIDATION
    held = read_hold(publish_hold_cli_root)
    released = release(held, by="Ana Souza", reason="late feed, checked by hand", at="2026-12-06T11:00:00Z")
    (publish_hold_cli_root / "hold.json").write_text(released.to_json(), encoding="utf-8")

    assert main(held_args(publish_hold_cli_root, *notify, "--apply")) == EXIT_OK

    assert publish_hold_cli_staged.tables[ZONES] == PUBLISHED_ZONES
    final = read_hold(publish_hold_cli_root)
    assert final.state == "published"
    assert final.released is not None
    assert final.released.by == "Ana Souza"
    kinds = [
        json.loads(n)["kind"]
        for n in (publish_hold_cli_root / "notices.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert kinds == ["held", "published"]


@pytest.mark.usefixtures("backend")
def test_a_released_hold_publishes_nothing_in_preview(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    write_gate(publish_hold_cli_root)
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION
    released = release(read_hold(publish_hold_cli_root), by="Ana", reason="ok", at="2026-12-06T11:00:00Z")
    (publish_hold_cli_root / "hold.json").write_text(released.to_json(), encoding="utf-8")

    assert main(held_args(publish_hold_cli_root)) == EXIT_OK
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED
    assert read_hold(publish_hold_cli_root).state == "released"


def test_a_discarded_hold_cannot_be_published(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO, backend: InMemoryPublisher
) -> None:
    write_gate(publish_hold_cli_root)
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION
    discarded = discard(read_hold(publish_hold_cli_root), by="Ana", reason="bad data", at="2026-12-06T11:00:00Z")
    (publish_hold_cli_root / "hold.json").write_text(discarded.to_json(), encoding="utf-8")

    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED
    assert backend.calls == []


@pytest.mark.usefixtures("backend")
def test_a_release_for_another_gate_report_does_not_let_the_group_publish(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    write_gate(publish_hold_cli_root)
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION
    released = release(read_hold(publish_hold_cli_root), by="Ana", reason="ok", at="2026-12-06T11:00:00Z")
    (publish_hold_cli_root / "hold.json").write_text(released.to_json(), encoding="utf-8")
    write_gate(publish_hold_cli_root, raw="failed")

    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION

    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED
    record = read_hold(publish_hold_cli_root)
    assert record.state == "held"
    assert {h.table for h in record.held} == {RAW, ZONES}


@pytest.mark.usefixtures("publish_hold_cli_staged")
def test_a_file_that_is_not_a_hold_record_is_refused(publish_hold_cli_root: Path, backend: InMemoryPublisher) -> None:
    write_gate(publish_hold_cli_root)
    (publish_hold_cli_root / "hold.json").write_text('{"nope": 1}', encoding="utf-8")

    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION
    assert backend.calls == []


def hold_it(publish_hold_cli_root: Path) -> None:
    write_gate(publish_hold_cli_root)
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION


def decide(
    publish_hold_cli_root: Path, action: str, *more: str, by: str = "Ana Souza", reason: str = "checked by hand"
) -> int:
    return main(
        ["publish", action, "--hold", str(publish_hold_cli_root / "hold.json"), "--by", by, "--reason", reason, *more]
    )


@pytest.mark.usefixtures("backend")
def test_release_by_a_named_person_then_publish_moves_the_tables(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO, capsys: pytest.CaptureFixture[str]
) -> None:
    hold_it(publish_hold_cli_root)
    notify = str(publish_hold_cli_root / "notices.jsonl")
    capsys.readouterr()

    assert decide(publish_hold_cli_root, "release", "--notify", notify) == EXIT_OK

    assert "RELEASED: group all" in capsys.readouterr().out
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED
    record = read_hold(publish_hold_cli_root)
    assert record.state == "released"
    assert record.released is not None
    assert (record.released.by, record.released.reason) == ("Ana Souza", "checked by hand")
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_OK
    assert publish_hold_cli_staged.tables[ZONES] == PUBLISHED_ZONES
    assert read_hold(publish_hold_cli_root).state == "published"
    kinds = [
        json.loads(n)["kind"]
        for n in (publish_hold_cli_root / "notices.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert kinds == ["released"]


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize(("by", "reason"), [("", "why"), ("  ", "why"), ("Ana", ""), ("Ana", "   ")])
def test_release_needs_a_person_and_a_reason(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO, by: str, reason: str
) -> None:
    hold_it(publish_hold_cli_root)

    assert decide(publish_hold_cli_root, "release", by=by, reason=reason) == EXIT_VALIDATION

    assert read_hold(publish_hold_cli_root).state == "held"
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED


@pytest.mark.usefixtures("backend", "publish_hold_cli_staged")
def test_release_without_the_person_or_the_reason_is_a_usage_error(publish_hold_cli_root: Path) -> None:
    hold_it(publish_hold_cli_root)

    assert (
        main(["publish", "release", "--hold", str(publish_hold_cli_root / "hold.json"), "--reason", "why"])
        == EXIT_USAGE
    )
    assert main(["publish", "release", "--hold", str(publish_hold_cli_root / "hold.json"), "--by", "Ana"]) == EXIT_USAGE


@pytest.mark.usefixtures("backend", "publish_hold_cli_staged")
def test_only_a_held_group_can_be_released(publish_hold_cli_root: Path) -> None:
    hold_it(publish_hold_cli_root)
    assert decide(publish_hold_cli_root, "release") == EXIT_OK

    assert decide(publish_hold_cli_root, "release", reason="again") == EXIT_VALIDATION
    assert decide(publish_hold_cli_root, "discard", "--apply") == EXIT_OK
    assert decide(publish_hold_cli_root, "release") == EXIT_VALIDATION


@pytest.mark.usefixtures("backend", "publish_hold_cli_staged")
def test_releasing_without_a_hold_record_is_refused(publish_hold_cli_root: Path) -> None:
    assert decide(publish_hold_cli_root, "release") == EXIT_VALIDATION
    assert not (publish_hold_cli_root / "hold.json").exists()


def test_discard_without_apply_lists_the_staging_tables_and_changes_nothing(
    publish_hold_cli_root: Path,
    publish_hold_cli_staged: InMemoryTableIO,
    backend: InMemoryPublisher,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hold_it(publish_hold_cli_root)
    capsys.readouterr()

    assert decide(publish_hold_cli_root, "discard") == EXIT_OK

    text = capsys.readouterr().out
    assert f"drop  {RAW_WIP}  (exists)" in text
    assert f"drop  {ZONES_WIP}  (exists)" in text
    assert RAW_WIP in publish_hold_cli_staged.tables
    assert ZONES_WIP in publish_hold_cli_staged.tables
    assert read_hold(publish_hold_cli_root).state == "held"
    assert backend.calls == []


@pytest.mark.usefixtures("backend")
def test_discard_apply_removes_staging_keeps_every_consumed_table_and_marks_the_hold(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    hold_it(publish_hold_cli_root)
    notify = str(publish_hold_cli_root / "notices.jsonl")

    assert decide(publish_hold_cli_root, "discard", "--apply", "--notify", notify, reason="bad data") == EXIT_OK

    assert RAW_WIP not in publish_hold_cli_staged.tables
    assert ZONES_WIP not in publish_hold_cli_staged.tables
    assert publish_hold_cli_staged.tables[RAW] == CONSUMED
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED
    record = read_hold(publish_hold_cli_root)
    assert record.state == "discarded"
    assert record.discarded is not None
    assert (record.discarded.by, record.discarded.reason) == ("Ana Souza", "bad data")
    assert [
        json.loads(n)["kind"]
        for n in (publish_hold_cli_root / "notices.jsonl").read_text(encoding="utf-8").splitlines()
    ] == ["discarded"]


@pytest.mark.usefixtures("backend")
def test_a_discarded_group_cannot_be_published(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    hold_it(publish_hold_cli_root)
    assert decide(publish_hold_cli_root, "discard", "--apply") == EXIT_OK

    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_VALIDATION
    assert publish_hold_cli_staged.tables[ZONES] == CONSUMED


@pytest.mark.usefixtures("backend")
def test_a_published_group_cannot_be_discarded(
    publish_hold_cli_root: Path, publish_hold_cli_staged: InMemoryTableIO
) -> None:
    hold_it(publish_hold_cli_root)
    assert decide(publish_hold_cli_root, "release") == EXIT_OK
    assert main(held_args(publish_hold_cli_root, "--apply")) == EXIT_OK

    assert decide(publish_hold_cli_root, "discard", "--apply") == EXIT_VALIDATION

    assert publish_hold_cli_staged.tables[ZONES] == PUBLISHED_ZONES
    assert read_hold(publish_hold_cli_root).state == "published"


@pytest.mark.usefixtures("backend", "publish_hold_cli_staged")
def test_a_hold_that_names_a_consumed_table_as_staging_drops_nothing(
    publish_hold_cli_root: Path, backend: InMemoryPublisher
) -> None:
    hold_it(publish_hold_cli_root)
    record = read_hold(publish_hold_cli_root)
    bad = record.destinations[0]
    broken = HoldRecord.from_dict(
        {**record.to_dict(), "destinations": [{**bad.to_dict(), "staging": bad.consumed}]},
    )
    (publish_hold_cli_root / "hold.json").write_text(broken.to_json(), encoding="utf-8")

    assert decide(publish_hold_cli_root, "discard", "--apply") == EXIT_VALIDATION
    assert backend.calls == []
