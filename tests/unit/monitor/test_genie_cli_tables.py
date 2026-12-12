"""`--from-tables` on the Genie commands: the rows come from the declared usage tables through a fake SQL runner."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime.now(UTC)
MONTH = NOW.strftime("%Y-%m")
TODAY = NOW.date().isoformat()
USAGE = {
    "messages": 'usage = "messages"',
    "benchmarks": 'usage = "benchmarks"\n    usage_history = "history"',
    "feedback": 'usage = "feedback"',
    "agent_cost": 'usage = "agent_cost"\n    usage_warehouses = ("w1",)',
}
SPACES = """
from bricksmith.dab.genie import Benchmark, GenieSpaceSpec

SALES = GenieSpaceSpec(
    key="sales", title="Sales", warehouse_id="w1",
    benchmarks=(Benchmark("How many orders?", "SELECT COUNT(*) FROM shop.sales.orders"),),
)
"""


def declare(root: Path, kinds: tuple[str, ...] = tuple(USAGE), toml: str = "") -> Path:
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    folder = root / "catalogs" / "ops" / "usage"
    folder.mkdir(parents=True)
    for kind in kinds:
        name = kind.title().replace("_", "")
        text = f"from bricksmith.tasks import GenieUsageTable\n\n\nclass {name}(GenieUsageTable):\n"
        (folder / f"{kind}.py").write_text(f"{text}    {USAGE[kind]}\n", encoding="utf-8")
    return root


class FakeRunner:
    """Answers each statement with the rows of the usage table its text names, and records the statements."""

    def __init__(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.data = data
        self.statements: list[str] = []

    def run(self, statement: str, params: dict[str, object] | None = None) -> list[dict[str, Any]]:  # noqa: ARG002
        self.statements.append(statement)
        return next(rows for kind, rows in self.data.items() if f"`ops`.`usage`.`{kind}`" in statement)


@pytest.fixture
def genie_table_runner(monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    fake = FakeRunner({kind: [] for kind in USAGE})
    monkeypatch.setattr("bricksmith.monitor.cli.genie_runner", lambda _context, _warehouse: fake)
    return fake


def write_rows(path: Path, rows: list[dict[str, Any]]) -> str:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return str(path)


def stamp(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


MESSAGES = [
    {"space_id": "s1", "message_id": f"m{i}", "created_at": stamp(1), "created_date": TODAY, "failed": i < 3,
     "rating": "negative" if i == 0 else "", "has_sql": True}
    for i in range(10)
]  # fmt: skip
BENCHMARKS = [
    {"space": "sales", "space_id": "s1", "run_id": run, "run_at": stamp(age), "question": q, "verdict": v,
     "revision": run, "target": "prod", "sql": "SELECT 1", "regression": False}
    for run, age, verdicts in (("r1", 5, {"q1": "pass", "q2": "pass"}), ("r2", 1, {"q1": "pass", "q2": "fail"}))
    for q, v in verdicts.items()
]  # fmt: skip
COST = [{"usage_date": TODAY, "space_id": "s1", "list_cost": 15.0, "complete": True, "method": "estimate"}]


def test_monitor_genie_from_tables_gives_what_the_files_give(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path)
    genie_table_runner.data.update(messages=MESSAGES, benchmarks=BENCHMARKS)
    base = ["--json", "monitor", "genie", "--fail-on-alert"]
    files = [
        "--messages", write_rows(tmp_path / "m.jsonl", MESSAGES),
        "--benchmarks", write_rows(tmp_path / "b.jsonl", BENCHMARKS),
    ]  # fmt: skip
    from_files = main([*base, *files])
    expected = json.loads(capsys.readouterr().out)
    from_tables = main(["--profile", "p", *base, "--from-tables", "--warehouse", "w1", "--project", str(root)])
    assert json.loads(capsys.readouterr().out) == expected
    assert from_tables == from_files
    assert expected["measurements"]


def test_the_statements_select_no_text_column(tmp_path: Path, genie_table_runner: FakeRunner) -> None:
    genie_table_runner.data.update(messages=MESSAGES, benchmarks=BENCHMARKS)
    root = declare(tmp_path)
    args = ["--profile", "p", "monitor", "genie", "--from-tables", "--warehouse", "w1", "--project", str(root)]
    assert main(args) == EXIT_OK
    messages = next(s for s in genie_table_runner.statements if "`messages`" in s)
    assert "`answer`" not in messages
    assert "`question`" not in messages
    assert "`sql`" not in messages


def test_from_tables_with_a_file_flag_for_the_same_kind_is_a_usage_error(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path)
    rows = write_rows(tmp_path / "m.jsonl", MESSAGES)
    for command, flag in (("genie", "--messages"), ("genie-cost", "--messages")):
        args = ["--profile", "p", "monitor", command, "--from-tables", "--warehouse", "w1", "--project", str(root)]
        assert main([*args, flag, rows]) == EXIT_USAGE
        assert "do not also pass --messages" in capsys.readouterr().err
    assert genie_table_runner.statements == []


def test_a_missing_table_kind_is_named_and_nothing_runs(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path, ("messages",))
    args = ["--profile", "p", "monitor", "genie", "--from-tables", "--warehouse", "w1", "--project", str(root)]
    assert main(args) == EXIT_USAGE
    assert "kind benchmarks" in capsys.readouterr().err
    assert genie_table_runner.statements == []


def test_from_tables_needs_a_warehouse(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path)
    assert main(["--profile", "p", "monitor", "genie", "--from-tables", "--project", str(root)]) == EXIT_USAGE
    assert "--warehouse" in capsys.readouterr().err
    assert genie_table_runner.statements == []


def test_genie_cost_from_tables_reads_the_budgets_of_the_project_file(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path, toml="[genie.budgets.s1]\nmonthly = 10\n")
    genie_table_runner.data.update(agent_cost=COST, messages=MESSAGES)
    args = ["--profile", "p", "--json", "monitor", "genie-cost", "--from-tables", "--warehouse", "w1"]
    code = main([*args, "--project", str(root), "--month", MONTH, "--fail-on-alert"])
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_VALIDATION
    (alert,) = payload["alerts"]
    assert alert["details"]["spent"] == 15.0
    assert alert["details"]["budget"] == 10.0


def test_genie_cost_takes_exactly_one_source(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path)
    cost = write_rows(tmp_path / "c.jsonl", COST)
    assert main(["monitor", "genie-cost"]) == EXIT_USAGE
    both = ["--profile", "p", "monitor", "genie-cost", "--agent-cost", cost, "--from-tables", "--project", str(root)]
    assert main(both) == EXIT_USAGE
    assert "exactly one of --agent-cost" in capsys.readouterr().err
    assert genie_table_runner.statements == []


def test_a_budgets_file_wins_over_the_project_file(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path, toml="[genie.budgets.s1]\nmonthly = 10\n")
    genie_table_runner.data.update(agent_cost=COST, messages=MESSAGES)
    file = tmp_path / "budgets.json"
    file.write_text(json.dumps([{"agent": "s1", "monthly": 1000}]), encoding="utf-8")
    args = ["--profile", "p", "--json", "monitor", "genie-cost", "--from-tables", "--warehouse", "w1"]
    assert main([*args, "--project", str(root), "--month", MONTH, "--budgets", str(file)]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["alerts"] == []


def test_propose_from_tables_reports_the_backlog_from_messages_and_feedback(
    tmp_path: Path, genie_table_runner: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    root = declare(tmp_path, toml='[bundle]\ngenie_spaces = ["genie/sales.py"]\n')
    (root / "genie").mkdir()
    (root / "genie" / "sales.py").write_text(SPACES, encoding="utf-8")
    old = [{**MESSAGES[0], "created_at": stamp(30)}]
    genie_table_runner.data.update(messages=old, feedback=[])
    args = ["--profile", "p", "--json", "bundle", "genie-propose", "sales", "--space-id", "s1", "--project", str(root)]
    code = main([*args, "--from-tables", "--warehouse", "w1", "--max-age-days", "7"])
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_VALIDATION
    assert payload["backlog"][0]["open"] == 1
    assert payload["backlog"][0]["over_limit"] == 1
    assert not any("`answer`" in s for s in genie_table_runner.statements)
    feedback_file = write_rows(tmp_path / "f.jsonl", [])
    assert main([*args, "--from-tables", "--warehouse", "w1", "--feedback", feedback_file]) == EXIT_USAGE
