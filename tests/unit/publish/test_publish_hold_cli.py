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
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("BRICKSMITH_TARGET", raising=False)
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    return tmp_path


@pytest.fixture
def staged(root: Path) -> InMemoryTableIO:
    plan = root / "plan.json"
    assert main(["run", "plan", "--project", str(root), "--task", ZONES, "--stage", "--out", str(plan)]) == EXIT_OK
    io = InMemoryTableIO({RAW: list(CONSUMED), ZONES: list(CONSUMED)})
    run = ["--project", str(root), "--plan", str(plan), "--no-input-check", "--report", str(root / "report.json")]
    assert run_entrypoint(run, table_io=io) == EXIT_OK
    return io


@pytest.fixture
def backend(staged: InMemoryTableIO, monkeypatch: pytest.MonkeyPatch) -> InMemoryPublisher:
    publisher = InMemoryPublisher(staged)
    monkeypatch.setattr(cli, "publisher_factory", lambda _context: publisher)
    return publisher


def verdict(table: str, status: str, reason: str = "") -> TableVerdict:
    item = Item("check", "nullability zone", status, reason)
    return TableVerdict(table, table.replace(".web.", ".web_wip."), "g", (item,))


def write_gate(root: Path, zones: str = "failed", raw: str = "passed", name: str = "gate.json") -> Path:
    report = GateReport("sales", (verdict(RAW, raw, "1 null"), verdict(ZONES, zones, "2 nulls")), {})
    path = root / name
    path.write_text(report.to_json(), encoding="utf-8")
    return path


def args(root: Path, *more: str) -> list[str]:
    return ["publish", "--project", str(root), "--plan", str(root / "plan.json"), *more]


def held_args(root: Path, *more: str) -> list[str]:
    return args(root, "--gate-report", str(root / "gate.json"), "--hold", str(root / "hold.json"), *more)


def read_hold(root: Path) -> HoldRecord:
    return HoldRecord.from_json((root / "hold.json").read_text(encoding="utf-8"))


def test_a_held_group_is_previewed_without_writing_or_notifying(
    root: Path, staged: InMemoryTableIO, backend: InMemoryPublisher, capsys: pytest.CaptureFixture[str]
) -> None:
    write_gate(root)

    code = main(held_args(root, "--notify", str(root / "notices.jsonl")))

    text = capsys.readouterr().out
    assert code == EXIT_VALIDATION
    assert f"{ZONES}: failed" in text
    assert "check nullability zone: failed (2 nulls)" in text
    assert "preview: would hold" in text
    assert not (root / "hold.json").exists()
    assert not (root / "notices.jsonl").exists()
    assert backend.calls == []
    assert staged.tables[ZONES] == CONSUMED


def test_apply_holds_the_group_writes_the_record_and_notifies_and_changes_nothing(
    root: Path, staged: InMemoryTableIO, backend: InMemoryPublisher, capsys: pytest.CaptureFixture[str]
) -> None:
    write_gate(root)

    code = main(held_args(root, "--notify", str(root / "notices.jsonl"), "--apply"))

    text = capsys.readouterr().out
    assert code == EXIT_VALIDATION
    assert "HELD: group all" in text
    assert "bricksmith publish release --hold" in text
    record = read_hold(root)
    assert record.state == "held"
    assert [h.table for h in record.held] == [ZONES]
    notices = (root / "notices.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(n)["kind"] for n in notices] == ["held"]
    assert backend.calls == []
    assert staged.tables[ZONES] == CONSUMED
    assert RAW_WIP in staged.tables
    assert ZONES_WIP in staged.tables


def test_a_group_still_held_stops_again_without_a_second_notice(
    root: Path, staged: InMemoryTableIO, backend: InMemoryPublisher, capsys: pytest.CaptureFixture[str]
) -> None:
    write_gate(root)
    notify = ("--notify", str(root / "notices.jsonl"))
    assert main(held_args(root, *notify, "--apply")) == EXIT_VALIDATION
    capsys.readouterr()

    assert main(held_args(root, *notify, "--apply")) == EXIT_VALIDATION

    assert "still held" in capsys.readouterr().out
    assert len((root / "notices.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    assert backend.calls == []
    assert staged.tables[ZONES] == CONSUMED


@pytest.mark.usefixtures("staged")
def test_a_gate_report_needs_a_hold_file(root: Path, backend: InMemoryPublisher) -> None:
    write_gate(root)

    assert main(args(root, "--gate-report", str(root / "gate.json"), "--apply")) == EXIT_USAGE
    assert backend.calls == []


@pytest.mark.usefixtures("backend")
def test_a_group_the_gate_passed_publishes_and_writes_no_hold(root: Path, staged: InMemoryTableIO) -> None:
    write_gate(root, zones="passed")

    assert main(held_args(root, "--apply")) == EXIT_OK
    assert staged.tables[ZONES] == PUBLISHED_ZONES
    assert not (root / "hold.json").exists()


@pytest.mark.usefixtures("backend")
def test_a_failing_table_outside_the_group_does_not_hold_it(root: Path, staged: InMemoryTableIO) -> None:
    write_gate(root, zones="passed", raw="failed")

    assert main(held_args(root, "--group", "zones", "--apply")) == EXIT_OK
    assert staged.tables[ZONES] == PUBLISHED_ZONES
    assert staged.tables[RAW] == CONSUMED
    assert main(held_args(root, "--apply")) == EXIT_VALIDATION


@pytest.mark.usefixtures("backend")
def test_a_released_hold_lets_the_group_publish_and_becomes_published(root: Path, staged: InMemoryTableIO) -> None:
    write_gate(root)
    notify = ("--notify", str(root / "notices.jsonl"))
    assert main(held_args(root, *notify, "--apply")) == EXIT_VALIDATION
    held = read_hold(root)
    released = release(held, by="Ana Souza", reason="late feed, checked by hand", at="2026-12-06T11:00:00Z")
    (root / "hold.json").write_text(released.to_json(), encoding="utf-8")

    assert main(held_args(root, *notify, "--apply")) == EXIT_OK

    assert staged.tables[ZONES] == PUBLISHED_ZONES
    final = read_hold(root)
    assert final.state == "published"
    assert final.released is not None
    assert final.released.by == "Ana Souza"
    kinds = [json.loads(n)["kind"] for n in (root / "notices.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["held", "published"]


@pytest.mark.usefixtures("backend")
def test_a_released_hold_publishes_nothing_in_preview(root: Path, staged: InMemoryTableIO) -> None:
    write_gate(root)
    assert main(held_args(root, "--apply")) == EXIT_VALIDATION
    released = release(read_hold(root), by="Ana", reason="ok", at="2026-12-06T11:00:00Z")
    (root / "hold.json").write_text(released.to_json(), encoding="utf-8")

    assert main(held_args(root)) == EXIT_OK
    assert staged.tables[ZONES] == CONSUMED
    assert read_hold(root).state == "released"


def test_a_discarded_hold_cannot_be_published(root: Path, staged: InMemoryTableIO, backend: InMemoryPublisher) -> None:
    write_gate(root)
    assert main(held_args(root, "--apply")) == EXIT_VALIDATION
    discarded = discard(read_hold(root), by="Ana", reason="bad data", at="2026-12-06T11:00:00Z")
    (root / "hold.json").write_text(discarded.to_json(), encoding="utf-8")

    assert main(held_args(root, "--apply")) == EXIT_VALIDATION
    assert staged.tables[ZONES] == CONSUMED
    assert backend.calls == []


@pytest.mark.usefixtures("backend")
def test_a_release_for_another_gate_report_does_not_let_the_group_publish(root: Path, staged: InMemoryTableIO) -> None:
    write_gate(root)
    assert main(held_args(root, "--apply")) == EXIT_VALIDATION
    released = release(read_hold(root), by="Ana", reason="ok", at="2026-12-06T11:00:00Z")
    (root / "hold.json").write_text(released.to_json(), encoding="utf-8")
    write_gate(root, raw="failed")

    assert main(held_args(root, "--apply")) == EXIT_VALIDATION

    assert staged.tables[ZONES] == CONSUMED
    record = read_hold(root)
    assert record.state == "held"
    assert {h.table for h in record.held} == {RAW, ZONES}


@pytest.mark.usefixtures("staged")
def test_a_file_that_is_not_a_hold_record_is_refused(root: Path, backend: InMemoryPublisher) -> None:
    write_gate(root)
    (root / "hold.json").write_text('{"nope": 1}', encoding="utf-8")

    assert main(held_args(root, "--apply")) == EXIT_VALIDATION
    assert backend.calls == []


def hold_it(root: Path) -> None:
    write_gate(root)
    assert main(held_args(root, "--apply")) == EXIT_VALIDATION


def decide(root: Path, action: str, *more: str, by: str = "Ana Souza", reason: str = "checked by hand") -> int:
    return main(["publish", action, "--hold", str(root / "hold.json"), "--by", by, "--reason", reason, *more])


@pytest.mark.usefixtures("backend")
def test_release_by_a_named_person_then_publish_moves_the_tables(
    root: Path, staged: InMemoryTableIO, capsys: pytest.CaptureFixture[str]
) -> None:
    hold_it(root)
    notify = str(root / "notices.jsonl")
    capsys.readouterr()

    assert decide(root, "release", "--notify", notify) == EXIT_OK

    assert "RELEASED: group all" in capsys.readouterr().out
    assert staged.tables[ZONES] == CONSUMED
    record = read_hold(root)
    assert record.state == "released"
    assert record.released is not None
    assert (record.released.by, record.released.reason) == ("Ana Souza", "checked by hand")
    assert main(held_args(root, "--apply")) == EXIT_OK
    assert staged.tables[ZONES] == PUBLISHED_ZONES
    assert read_hold(root).state == "published"
    kinds = [json.loads(n)["kind"] for n in (root / "notices.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds == ["released"]


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize(("by", "reason"), [("", "why"), ("  ", "why"), ("Ana", ""), ("Ana", "   ")])
def test_release_needs_a_person_and_a_reason(root: Path, staged: InMemoryTableIO, by: str, reason: str) -> None:
    hold_it(root)

    assert decide(root, "release", by=by, reason=reason) == EXIT_VALIDATION

    assert read_hold(root).state == "held"
    assert main(held_args(root, "--apply")) == EXIT_VALIDATION
    assert staged.tables[ZONES] == CONSUMED


@pytest.mark.usefixtures("backend", "staged")
def test_release_without_the_person_or_the_reason_is_a_usage_error(root: Path) -> None:
    hold_it(root)

    assert main(["publish", "release", "--hold", str(root / "hold.json"), "--reason", "why"]) == EXIT_USAGE
    assert main(["publish", "release", "--hold", str(root / "hold.json"), "--by", "Ana"]) == EXIT_USAGE


@pytest.mark.usefixtures("backend", "staged")
def test_only_a_held_group_can_be_released(root: Path) -> None:
    hold_it(root)
    assert decide(root, "release") == EXIT_OK

    assert decide(root, "release", reason="again") == EXIT_VALIDATION
    assert decide(root, "discard", "--apply") == EXIT_OK
    assert decide(root, "release") == EXIT_VALIDATION


@pytest.mark.usefixtures("backend", "staged")
def test_releasing_without_a_hold_record_is_refused(root: Path) -> None:
    assert decide(root, "release") == EXIT_VALIDATION
    assert not (root / "hold.json").exists()


def test_discard_without_apply_lists_the_staging_tables_and_changes_nothing(
    root: Path, staged: InMemoryTableIO, backend: InMemoryPublisher, capsys: pytest.CaptureFixture[str]
) -> None:
    hold_it(root)
    capsys.readouterr()

    assert decide(root, "discard") == EXIT_OK

    text = capsys.readouterr().out
    assert f"drop  {RAW_WIP}  (exists)" in text
    assert f"drop  {ZONES_WIP}  (exists)" in text
    assert RAW_WIP in staged.tables
    assert ZONES_WIP in staged.tables
    assert read_hold(root).state == "held"
    assert backend.calls == []


@pytest.mark.usefixtures("backend")
def test_discard_apply_removes_staging_keeps_every_consumed_table_and_marks_the_hold(
    root: Path, staged: InMemoryTableIO
) -> None:
    hold_it(root)
    notify = str(root / "notices.jsonl")

    assert decide(root, "discard", "--apply", "--notify", notify, reason="bad data") == EXIT_OK

    assert RAW_WIP not in staged.tables
    assert ZONES_WIP not in staged.tables
    assert staged.tables[RAW] == CONSUMED
    assert staged.tables[ZONES] == CONSUMED
    record = read_hold(root)
    assert record.state == "discarded"
    assert record.discarded is not None
    assert (record.discarded.by, record.discarded.reason) == ("Ana Souza", "bad data")
    assert [json.loads(n)["kind"] for n in (root / "notices.jsonl").read_text(encoding="utf-8").splitlines()] == [
        "discarded"
    ]


@pytest.mark.usefixtures("backend")
def test_a_discarded_group_cannot_be_published(root: Path, staged: InMemoryTableIO) -> None:
    hold_it(root)
    assert decide(root, "discard", "--apply") == EXIT_OK

    assert main(held_args(root, "--apply")) == EXIT_VALIDATION
    assert staged.tables[ZONES] == CONSUMED


@pytest.mark.usefixtures("backend")
def test_a_published_group_cannot_be_discarded(root: Path, staged: InMemoryTableIO) -> None:
    hold_it(root)
    assert decide(root, "release") == EXIT_OK
    assert main(held_args(root, "--apply")) == EXIT_OK

    assert decide(root, "discard", "--apply") == EXIT_VALIDATION

    assert staged.tables[ZONES] == PUBLISHED_ZONES
    assert read_hold(root).state == "published"


@pytest.mark.usefixtures("backend", "staged")
def test_a_hold_that_names_a_consumed_table_as_staging_drops_nothing(root: Path, backend: InMemoryPublisher) -> None:
    hold_it(root)
    record = read_hold(root)
    bad = record.destinations[0]
    broken = HoldRecord.from_dict(
        {**record.to_dict(), "destinations": [{**bad.to_dict(), "staging": bad.consumed}]},
    )
    (root / "hold.json").write_text(broken.to_json(), encoding="utf-8")

    assert decide(root, "discard", "--apply") == EXIT_VALIDATION
    assert backend.calls == []
