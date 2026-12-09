"""``bundle genie-check`` over a synthetic project: offline by default, EXPLAIN through a fake port."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import genie_check as check
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

TASK = """
from bricksmith.tasks import Task
class Orders(Task):
    outputs = "orders"
    def run(self, ctx): ...
"""

BENCHMARKS = ",\n".join(
    f"    Benchmark('question {q} phrasing {p}', 'SELECT COUNT(*) FROM dev_main.sales.orders WHERE id > {q}')"  # noqa: S608 - test data
    for q in range(5)
    for p in range(2)
)

SPACES = """
from bricksmith.dab.genie import Benchmark, ExampleSql, GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",
    title="Sales questions",
    warehouse_id="w1",
    sources=(TableSource(task="main.sales.orders"),),
    examples=(ExampleSql("Total?", "SELECT SUM(o.amount) FROM dev_main.sales.orders o"),),
    benchmarks=(
@BENCHMARKS@,
    ),
)
""".replace("@BENCHMARKS@", BENCHMARKS)


@pytest.fixture
def genie_check_cli_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    write(tmp_path, "catalogs/main/sales/orders.py", TASK)
    write(tmp_path, "genie/spaces.py", SPACES)
    toml = '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/spaces.py"]\n'
    toml += '[mappings.catalogs]\nmain = "dev_main"\n'
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return tmp_path


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    code = main(list(argv))
    return code, capsys.readouterr().out


class FakeRunner:
    """Answers ``EXPLAIN`` with a plan, an error plan for ``bad`` SQL, or a failed statement for ``boom``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def run(self, statement: str, params: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        self.calls.append((statement, dict(params or {})))
        if "boom" in statement:
            msg = "statement failed: [TABLE_OR_VIEW_NOT_FOUND] boom"
            raise ValidationError(msg)
        if "discount" in statement:
            return [
                {"plan": "== Physical Plan ==\nError occurred during query planning: \n[UNRESOLVED_COLUMN] discount"}
            ]
        return [{"plan": "== Physical Plan ==\n*(1) Project"}]


def test_a_clean_project_passes_offline_without_a_workspace(
    genie_check_cli_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(check, "connect", lambda context, warehouse: pytest.fail("no workspace"))  # noqa: ARG005
    code, out = run(capsys, "bundle", "genie-check", "--project", str(genie_check_cli_project))
    assert code == 0
    assert out.splitlines()[-2:] == ["sales: ok", "ok: the SQL and benchmarks pass"]


def test_findings_exit_4_with_stable_codes_in_json(
    genie_check_cli_project: Path, capsys: pytest.CaptureFixture[str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    text = SPACES.replace("SUM(o.amount)", "SUM(o.discount)").replace(
        "examples=(", "examples=(ExampleSql('Other?', 'SELECT 1 FROM main.sales.orders'), "
    )
    write(genie_check_cli_project, "genie/spaces.py", text)
    columns = tmp_path_factory.mktemp("snapshot") / "columns.json"
    columns.write_text(json.dumps({"dev_main.sales.orders": ["id", "amount"]}), encoding="utf-8")
    code, out = run(
        capsys, "--json", "bundle", "genie-check", "--project", str(genie_check_cli_project), "--columns", str(columns)
    )
    assert code == 4
    payload = json.loads(out)
    assert payload["ok"] is False
    assert payload["explained"] == 0
    [space] = payload["spaces"]
    assert sorted(item["code"] for item in space["findings"]) == [check.UNKNOWN_COLUMN, check.UNKNOWN_TABLE]


def test_a_space_over_500_benchmarks_is_linted_even_though_it_does_not_render(
    genie_check_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    many = SPACES.replace("benchmarks=(", "benchmarks=tuple(Benchmark(f'q{n}', f'SELECT {n}') for n in range(501)) + (")
    write(genie_check_cli_project, "genie/spaces.py", many)
    code, out = run(capsys, "--json", "bundle", "genie-check", "--project", str(genie_check_cli_project))
    assert code == 4
    payload = json.loads(out)
    assert "genie_limit" in {item["code"] for item in payload["diagnostics"]}
    [space] = payload["spaces"]
    assert check.BENCHMARK_LIMIT in {item["code"] for item in space["findings"]}


def test_warnings_alone_do_not_fail(genie_check_cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    one = "    Benchmark('How many orders?', 'SELECT COUNT(*) FROM dev_main.sales.orders')"
    write(genie_check_cli_project, "genie/spaces.py", SPACES.replace(BENCHMARKS, one))
    code, out = run(capsys, "bundle", "genie-check", "--project", str(genie_check_cli_project))
    assert code == 0
    assert "genie_check_benchmark_few" in out
    assert out.rstrip().endswith("(warnings above)")


def test_explain_runs_every_statement_and_reports_what_the_warehouse_cannot_plan(
    genie_check_cli_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner()
    seen: list[str] = []

    def connect(context: object, warehouse: str) -> check.Explainer:  # noqa: ARG001 - the context is the CLI's
        seen.append(warehouse)
        return check.SqlExplainer(runner)

    monkeypatch.setattr(check, "connect", connect)
    text = SPACES.replace("SUM(o.amount)", "SUM(o.discount)").replace(
        "examples=(",
        "examples=(ExampleSql('By id?', 'SELECT boom FROM dev_main.sales.orders WHERE id = :id;', "
        "parameters=(QueryParameter('id', 'INT', default=('7',)),)), ",
    )
    text = text.replace("import Benchmark,", "import Benchmark, QueryParameter,")
    write(genie_check_cli_project, "genie/spaces.py", text)
    argv = ("--json", "--profile", "p", "bundle", "genie-check", "--project", str(genie_check_cli_project))
    code, out = run(capsys, *argv, "--explain", "--warehouse-id", "wh")
    assert code == 4
    assert seen == ["wh"]
    payload = json.loads(out)
    assert payload["explained"] == 12
    messages = [item["message"] for item in payload["spaces"][0]["findings"] if item["code"] == check.EXPLAIN]
    assert len(messages) == 2
    assert any("[UNRESOLVED_COLUMN] discount" in item for item in messages)
    assert any("[TABLE_OR_VIEW_NOT_FOUND] boom" in item for item in messages)
    assert all(statement.startswith("EXPLAIN SELECT") for statement, _ in runner.calls)
    assert ("EXPLAIN SELECT boom FROM dev_main.sales.orders WHERE id = :id", {"id": "7"}) in runner.calls


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("bundle", "genie-check", "--explain"), "go together"),
        (("bundle", "genie-check", "--warehouse-id", "wh"), "go together"),
        (("bundle", "genie-check", "--explain", "--warehouse-id", "wh"), "explicit --profile"),
    ],
)
def test_explain_needs_a_warehouse_and_an_explicit_profile(
    genie_check_cli_project: Path, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...], message: str
) -> None:
    assert main([*argv, "--project", str(genie_check_cli_project)]) == 2
    assert message in capsys.readouterr().err
