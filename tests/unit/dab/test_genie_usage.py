"""Genie usage tables: the declared base, the text policy and the collectors, against fake Genie and Spark sources."""

from __future__ import annotations

import json
import re
import textwrap
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.dab import genie_usage as usage
from bricksmith.errors import ValidationError
from bricksmith.portal.genie.models import Conversation, Message, Space
from bricksmith.tasks import GenieUsageTable
from bricksmith.tasks.discovery import discover
from bricksmith.tasks.genie_usage import KEYS, OPTION_KEY, SCHEMAS, TEXT_COLUMNS
from bricksmith.tasks.project import load_project
from bricksmith.tasks.tables import check_frame, column_types

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
CREATED_MS = str(int(datetime(2026, 1, 1, 12, 0, tzinfo=UTC).timestamp() * 1000))


class FakeGenie:
    """Two spaces; the first has one conversation with a rated failed message and an unrated answered one."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def spaces(self) -> list[Space]:
        return [Space("sp1", "Orders"), Space("sp2", "Stock")]

    def conversations(self, space: str, limit: int) -> list[Conversation]:
        self.calls.append(("conversations", space, str(limit)))
        return [Conversation("c1", "t")] if space == "sp1" else []

    def messages(self, space: str, conversation: str) -> list[Message]:
        self.calls.append(("messages", space, conversation))
        return [
            Message("m1", "how many orders?", status="FAILED", error="boom", rating="negative", created=CREATED_MS),
            Message("m2", "top products", "here", "SELECT 1", "COMPLETED", created="2026-01-01T13:00:00Z"),
        ]


class FakeFrame:
    def __init__(self, data: list[tuple[Any, ...]], ddl: str) -> None:
        self.data = data
        self.dtypes = [(part.split()[0].strip("`"), part.split()[1].lower()) for part in ddl.split(", ")]

    def rows(self) -> list[dict[str, Any]]:
        names = [name for name, _ in self.dtypes]
        return [dict(zip(names, item, strict=True)) for item in self.data]


class FakeSpark:
    def createDataFrame(self, data: list[tuple[Any, ...]], ddl: str) -> FakeFrame:  # noqa: N802 - Spark's name
        return FakeFrame(data, ddl)


def option(options: Any) -> dict[str, Any]:  # noqa: ANN401 - a declaration's options
    return dict(options[OPTION_KEY])


def ctx(physical: str = "main.ops.genie_messages", spark: object | None = None) -> Any:  # noqa: ANN401 - a fake
    target = SimpleNamespace(name="genie_messages", physical=physical)
    return SimpleNamespace(entry=SimpleNamespace(targets=(target,)), io=SimpleNamespace(spark=spark or FakeSpark()))


def options(**values: object) -> dict[str, Any]:
    return usage_options_of({"usage": "messages", **values})


def usage_options_of(values: dict[str, object]) -> dict[str, Any]:
    from bricksmith.tasks.genie_usage import usage_options  # noqa: PLC0415

    return usage_options(values)


def sources(genie: FakeGenie | None = None, sql: Any = None) -> usage.UsageSources:  # noqa: ANN401 - a fake runner
    api = genie or FakeGenie()
    return usage.UsageSources(genie=lambda: api, sql=sql, now=lambda: NOW)


# -- the declaration -------------------------------------------------------------------------------------------------


def test_the_kind_fixes_schema_keys_and_primary_key() -> None:
    class GenieFeedback(GenieUsageTable):
        usage = "feedback"
        usage_triage = "logs/genie-triage.jsonl"

    declared = GenieFeedback.declaration
    assert declared.kind == "genie_usage_table"
    assert declared.options["write"] == "merge"
    assert declared.options["keys"] == list(KEYS["feedback"])
    assert declared.options["primary_key"] == list(KEYS["feedback"])
    assert declared.options["on_empty"] == "allow_empty"
    assert column_types(declared.options) == SCHEMAS["feedback"]
    assert option(declared.options)["triage"] == "logs/genie-triage.jsonl"
    assert option(declared.options)["include_text"] is False


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"usage": "chats"}, "usage must be one of"),
        ({"usage": "messages", "usage_include_text": True}, "usage_include_text needs usage_text_scopes"),
        ({"usage": "messages", "usage_text_scopes": ("only_catalog",)}, "usage_text_scopes has malformed"),
        ({"usage": "messages", "usage_spaces": ("bad id!",)}, "usage_spaces has malformed"),
        ({"usage": "messages", "usage_conversations": 0}, "usage_conversations must be a positive integer"),
        ({"usage": "benchmarks"}, "needs usage_history"),
        ({"usage": "cost"}, "needs usage_warehouses"),
        ({"usage": "cost", "usage_warehouses": ("w1'; DROP",)}, "usage_warehouses has malformed"),
        ({"usage": "benchmarks", "usage_history": "h", "usage_run_benchmarks": "yes"}, "must be True or False"),
        ({"usage": "benchmarks", "usage_history": "h", "usage_run_benchmarks": True}, "needs usage = 'benchmarks' and"),
        ({"usage": "messages", "usage_spaces": ("sp1",), "usage_run_benchmarks": True}, "usage_run_benchmarks needs"),
        ({"usage": "messages", "schema": {"a": "string"}}, "derives ['schema'] from usage"),
        ({"usage": "messages", "keys": ("a",)}, "derives ['keys'] from usage"),
        ({"usage": "agent_cost"}, "usage = 'agent_cost' needs usage_warehouses"),
        ({"usage": "agent_cost", "usage_warehouses": ("w1",), "usage_sql_cost": "guess"}, "usage_sql_cost must be"),
        ({"usage": "model_cost", "usage_latency_days": -1}, "usage_latency_days must be a non-negative integer"),
        ({"usage": "model_cost", "usage_by_identity": "yes"}, "usage_by_identity must be True or False"),
        ({"usage": "messages", "usage_by_identity": True}, "apply only to usage = 'agent_cost' or 'model_cost'"),
        ({"usage": "cost", "usage_warehouses": ("w1",), "usage_sql_cost": "attributed"}, "apply only to"),
    ],
)
def test_bad_declarations_are_refused(attributes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=re.escape(message)):
        type("Probe", (GenieUsageTable,), dict(attributes))


def test_the_cost_kinds_declare_their_keys_and_cost_options() -> None:
    class AgentCost(GenieUsageTable):
        usage = "agent_cost"
        usage_warehouses = ("w1",)
        usage_sql_cost = "attributed"
        usage_latency_days = 0
        usage_by_identity = True

    class ModelCost(GenieUsageTable):
        usage = "model_cost"

    agent = AgentCost.declaration.options
    assert agent["keys"] == ["usage_date", "space_id", "warehouse_id", "identity_type", "identity"]
    assert column_types(agent) == SCHEMAS["agent_cost"]
    assert option(agent)["sql_cost"] == "attributed"
    assert option(agent)["latency_days"] == 0
    assert option(agent)["by_identity"] is True
    model = ModelCost.declaration.options
    assert model["keys"] == ["usage_date", "surface", "identity_type", "identity", "sku_name"]
    assert column_types(model) == SCHEMAS["model_cost"]
    assert (option(model)["sql_cost"], option(model)["latency_days"], option(model)["by_identity"]) == (
        "estimate", 2, False,
    )  # fmt: skip
    assert TEXT_COLUMNS["agent_cost"] == TEXT_COLUMNS["model_cost"] == ()


def test_static_discovery_finds_a_usage_table(tmp_path: Path) -> None:
    path = tmp_path / "catalogs" / "main" / "ops" / "genie.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent("""
            from bricksmith.tasks import GenieUsageTable

            class GenieCost(GenieUsageTable):
                usage = "cost"
                usage_warehouses = ("abc123",)
                usage_cost_days = 7
        """),
        encoding="utf-8",
    )
    discovery = discover(load_project(tmp_path))
    assert discovery.diagnostics == ()
    [definition] = discovery.definitions
    assert definition.declaration.kind == "genie_usage_table"
    assert option(definition.declaration.options)["warehouses"] == ["abc123"]
    assert option(definition.declaration.options)["cost_days"] == 7
    assert definition.declaration.options["keys"] == list(KEYS["cost"])


# -- the text policy -------------------------------------------------------------------------------------------------


def test_text_is_excluded_by_default() -> None:
    rows = usage.collect(options(), sources(), "main.ops.genie_messages")
    assert [row["message_id"] for row in rows] == ["m1", "m2"]
    assert all(row["question"] is None and row["answer"] is None and row["sql"] is None for row in rows)
    assert rows[1]["has_sql"] is True


def test_text_is_written_into_a_declared_restricted_scope() -> None:
    chosen = options(usage_include_text=True, usage_text_scopes=("restricted.genie",))
    rows = usage.collect(chosen, sources(), "`restricted`.`genie`.`genie_messages`")
    assert rows[0]["question"] == "how many orders?"
    assert rows[1]["sql"] == "SELECT 1"


def test_text_for_an_undeclared_target_refuses_before_reading() -> None:
    genie = FakeGenie()
    chosen = options(usage_include_text=True, usage_text_scopes=("restricted.genie",))
    with pytest.raises(ValidationError, match="declared restricted scope"):
        usage.collect(chosen, sources(genie), "main.ops.genie_messages")
    assert genie.calls == []


# -- the collectors --------------------------------------------------------------------------------------------------


def test_message_rows_carry_status_rating_and_times() -> None:
    rows = usage.collect(options(usage_conversations=5), sources(), "main.ops.t")
    first, second = rows
    assert first["space_id"] == "sp1"
    assert first["space_title"] == "Orders"
    assert first["conversation_id"] == "c1"
    assert first["failed"] is True
    assert first["rating"] == "negative"
    assert first["has_sql"] is False
    assert first["created_at"] == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert first["created_date"] == date(2026, 1, 1)
    assert second["created_at"] == datetime(2026, 1, 1, 13, 0, tzinfo=UTC)
    assert second["failed"] is False
    assert first["loaded_at"] == NOW


def test_declared_spaces_limit_what_is_read() -> None:
    genie = FakeGenie()
    usage.collect(options(usage_spaces=("sp2",), usage_conversations=3), sources(genie), "main.ops.t")
    assert genie.calls == [("conversations", "sp2", "3")]


def test_feedback_rows_join_ratings_and_triage(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    log = tmp_path / "genie-triage.jsonl"
    triage = [
        {"at": "2026-01-01T14:00:00+00:00", "space": "sp1", "conversation": "c1", "message": "m1", "class": "join",
         "decision": "fix", "note": "missing join", "spec": "12", "by": "reviewer", "question": "how many orders?"},
        {"at": "2026-01-01T15:00:00+00:00", "space": "other", "conversation": "c9", "message": "m9",
         "class": "out-of-scope", "decision": "discard", "note": "", "spec": "", "by": "reviewer", "question": "x"},
    ]  # fmt: skip
    log.write_text("".join(json.dumps(row) + "\n" for row in triage) + "not json\n", encoding="utf-8")
    chosen = usage_options_of({"usage": "feedback", "usage_triage": str(log), "usage_spaces": ("sp1",)})
    rows = usage.collect(chosen, sources(), "main.ops.genie_feedback")
    assert [(row["source"], row["message_id"]) for row in rows] == [("rating", "m1"), ("triage", "m1")]
    rating, triaged = rows
    assert rating["rating"] == "negative"
    assert rating["recorded_at"] == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert triaged["triage_class"] == "join"
    assert triaged["decision"] == "fix"
    assert triaged["reviewer"] == "reviewer"
    assert triaged["note"] is None
    assert triaged["question"] is None
    assert set(rating) == set(SCHEMAS["feedback"])
    assert "1 line(s) of the triage log (usage_triage) could not be read" in caplog.text


def test_feedback_text_follows_the_same_policy(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    log.write_text(
        json.dumps({"at": "2026-01-01T14:00:00Z", "space": "sp1", "message": "m1", "class": "join",
                    "decision": "fix", "note": "n", "by": "r", "question": "q", "sql": "SELECT 2",
                    "instruction": "Use net revenue."}) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    chosen = usage_options_of(
        {"usage": "feedback", "usage_triage": str(log), "usage_include_text": True, "usage_text_scopes": ("r.g",)}
    )
    rows = usage.collect(chosen, sources(), "r.g.genie_feedback")
    assert rows[-1]["note"] == "n"
    assert rows[-1]["question"] == "q"
    assert (rows[-1]["corrected_sql"], rows[-1]["instruction"]) == ("SELECT 2", "Use net revenue.")
    assert rows[0]["question"] == "how many orders?"
    hidden = usage.collect(usage_options_of({"usage": "feedback", "usage_triage": str(log)}), sources(), "m.o.f")
    assert (hidden[-1]["corrected_sql"], hidden[-1]["instruction"]) == (None, None)


def test_missing_triage_log_gives_only_ratings() -> None:
    chosen = usage_options_of({"usage": "feedback", "usage_triage": "/nonexistent/genie-triage.jsonl"})
    rows = usage.collect(chosen, sources(), "main.ops.f")
    assert [row["source"] for row in rows] == ["rating"]


def test_benchmark_rows_come_from_stored_runs(tmp_path: Path) -> None:
    history = tmp_path / "genie"
    (history / "sales").mkdir(parents=True)
    verdicts = {"q2": "fail", "q1": "pass"}
    run = {"run_id": "r1", "space": "sales", "space_id": "sp1", "status": "DONE", "verdicts": verdicts}
    (history / "sales" / "20260101T120000Z-r1.json").write_text(json.dumps(run), encoding="utf-8")
    failed = {"run_id": "r2", "space": "sales", "space_id": "sp1", "status": "FAILED", "verdicts": {}}
    (history / "sales" / "20260102T120000Z-r2.json").write_text(json.dumps(failed), encoding="utf-8")
    (history / "sales" / "notes.json").write_text("[1]", encoding="utf-8")
    (history / "sales" / "broken.json").write_text("{", encoding="utf-8")
    chosen = usage_options_of({"usage": "benchmarks", "usage_history": str(history)})
    rows = usage.collect(chosen, sources(), "main.ops.b")
    assert [(row["question"], row["verdict"]) for row in rows] == [("q1", "pass"), ("q2", "fail")]
    assert rows[0]["run_at"] == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert rows[0]["status"] == "DONE"
    other = usage_options_of({"usage": "benchmarks", "usage_history": str(history), "usage_spaces": ("sp9",)})
    assert usage.collect(other, sources(), "main.ops.b") == []


def _store(folder: Path, name: str, run: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(run), encoding="utf-8")


def test_benchmark_rows_carry_details_provenance_and_regressions(tmp_path: Path) -> None:
    history = tmp_path / "genie"
    old = {
        "run_id": "r1",
        "space": "sales",
        "space_id": "sp1",
        "status": "DONE",
        "verdicts": {"q1": "pass", "q2": "pass"},
    }
    _store(history / "sales", "20260101T000000Z-r1.json", old)
    results = {
        "q1": {"assessment": "BAD", "reasons": ["EMPTY_RESULT", "LLM_JUDGE_OTHER"], "sql": "SELECT 1", "manual": False},
        "q2": {"assessment": "NEEDS_REVIEW", "reasons": [], "sql": "", "manual": True},
    }
    new = {
        "run_id": "r2", "space": "sales", "space_id": "sp1", "status": "DONE", "mode": "chat", "revision": "abc",
        "target": "prod", "verdicts": {"q1": "fail", "q2": "review"}, "results": results,
    }  # fmt: skip
    _store(history / "sales", "20260102T000000Z-r2.json", new)
    other = {"run_id": "r9", "space": "x", "space_id": "sp2", "status": "DONE", "verdicts": {"q1": "fail"}}
    _store(history / "x", "20260103T000000Z-r9.json", other)
    rows = usage.collect(usage_options_of({"usage": "benchmarks", "usage_history": str(history)}), sources(), "m.o.b")
    by = {(row["run_id"], row["question"]): row for row in rows}
    assert by["r1", "q1"]["assessment"] is None
    assert by["r1", "q1"]["revision"] is None
    assert by["r1", "q1"]["regression"] is False
    assert by["r2", "q1"]["regression"] is True  # passed in r1 and fails in r2
    assert by["r2", "q1"]["reasons"] == "EMPTY_RESULT,LLM_JUDGE_OTHER"
    assert (by["r2", "q1"]["sql"], by["r2", "q1"]["mode"], by["r2", "q1"]["target"]) == ("SELECT 1", "chat", "prod")
    assert by["r2", "q2"]["regression"] is False  # review is not a pass and not a fail
    assert (by["r2", "q2"]["manual"], by["r2", "q2"]["sql"]) == (True, None)
    assert by["r9", "q1"]["regression"] is False  # another space has no previous run
    assert set(rows[0]) == set(SCHEMAS["benchmarks"])


class FakeEval:
    """A benchmark eval-run port that finishes at once with one question per space."""

    def __init__(self) -> None:
        self.started: list[str] = []

    def start_eval(self, space_id: str) -> str:
        self.started.append(space_id)
        return f"run-{space_id}"

    def eval_run(self, space_id: str, run_id: str) -> Any:  # noqa: ANN401, ARG002 - the port's signature
        from bricksmith.dab.genie_quality import EvalRun  # noqa: PLC0415

        return EvalRun(run_id, "DONE")

    def eval_results(self, space_id: str, run_id: str) -> list[Any]:  # noqa: ARG002 - the port's signature
        from bricksmith.dab.genie_quality import EvalResult  # noqa: PLC0415

        return [EvalResult("q1", "GOOD", sql=f"SELECT '{space_id}'")]


def test_a_scheduled_task_runs_one_evaluation_per_space_before_loading(tmp_path: Path) -> None:
    port = FakeEval()
    chosen = usage_options_of({
        "usage": "benchmarks", "usage_history": str(tmp_path), "usage_spaces": ("sp1", "sp2"),
        "usage_run_benchmarks": True,
    })  # fmt: skip
    found = usage.UsageSources(quality=lambda: port, target="prod", now=lambda: NOW)  # type: ignore[arg-type, return-value]
    rows = usage.collect(chosen, found, "m.o.b")
    assert port.started == ["sp1", "sp2"]
    assert sorted(path.parent.name for path in tmp_path.rglob("*.json")) == ["sp1", "sp2"]
    assert [(row["space_id"], row["verdict"], row["target"], row["sql"]) for row in rows] == [
        ("sp1", "pass", "prod", "SELECT 'sp1'"), ("sp2", "pass", "prod", "SELECT 'sp2'"),
    ]  # fmt: skip
    with pytest.raises(ValidationError, match="needs a benchmark eval-run source"):
        usage.collect(chosen, usage.UsageSources(), "m.o.b")


def test_default_sources_give_a_scheduled_task_the_eval_port_and_the_target() -> None:
    chosen = usage_options_of({
        "usage": "benchmarks", "usage_history": "h", "usage_spaces": ("sp1",), "usage_run_benchmarks": True,
    })  # fmt: skip
    context: Any = SimpleNamespace(**vars(ctx()), execution=SimpleNamespace(bundle_target="prod"))
    found = usage.default_sources(context, chosen)
    assert found.quality is not None
    assert found.target == "prod"
    plain = usage.default_sources(ctx(), usage_options_of({"usage": "benchmarks", "usage_history": "h"}))
    assert (plain.quality, plain.target) == (None, "")


def test_cost_reads_only_the_declared_warehouses() -> None:
    seen: list[str] = []

    def sql(text: str) -> list[dict[str, Any]]:
        seen.append(text)
        return [{"usage_date": "2026-01-01", "warehouse_id": "w1", "sku_name": "SQL", "usage_unit": "DBU",
                 "quantity": 2, "list_cost": None}]  # fmt: skip

    chosen = usage_options_of({"usage": "cost", "usage_warehouses": ("w1", "w-2"), "usage_cost_days": 7})
    rows = usage.collect(chosen, sources(sql=sql), "main.ops.c")
    assert "IN ('w1', 'w-2')" in seen[0]
    assert "date_sub(current_date(), 7)" in seen[0]
    assert rows == [{"usage_date": date(2026, 1, 1), "warehouse_id": "w1", "sku_name": "SQL", "usage_unit": "DBU",
                     "quantity": 2.0, "list_cost": None, "loaded_at": NOW}]  # fmt: skip


def test_missing_sources_are_refused() -> None:
    with pytest.raises(ValidationError, match="needs a Genie API source"):
        usage.collect(options(), usage.UsageSources(), "main.ops.t")
    cost = usage_options_of({"usage": "cost", "usage_warehouses": ("w1",)})
    with pytest.raises(ValidationError, match="needs a SQL source"):
        usage.collect(cost, usage.UsageSources(), "main.ops.t")


def test_parse_time_accepts_epoch_millis_iso_and_rejects_noise() -> None:
    assert usage.parse_time("0") == datetime(1970, 1, 1, tzinfo=UTC)
    assert usage.parse_time("2026-01-01T00:00:00") == datetime(2026, 1, 1, tzinfo=UTC)
    assert usage.parse_time("yesterday") is None
    assert usage.parse_time(None) is None


# -- the task build --------------------------------------------------------------------------------------------------


def test_the_task_builds_a_frame_matching_its_schema() -> None:
    genie = FakeGenie()

    class GenieMessages(GenieUsageTable):
        usage = "messages"

        def usage_sources(self, ctx: Any) -> usage.UsageSources:  # noqa: ANN401, ARG002 - the hook's contract
            return sources(genie)

    frame = GenieMessages().build(ctx())
    check_frame("genie_messages", column_types(GenieMessages.declaration.options), frame)
    assert [row["message_id"] for row in frame.rows()] == ["m1", "m2"]  # type: ignore[attr-defined]


def test_build_needs_spark_and_usage_sources() -> None:
    chosen = options()
    with pytest.raises(ValidationError, match="must return UsageSources"):
        usage.build_frame(ctx(), chosen, object())
    no_spark: Any = SimpleNamespace(entry=ctx().entry, io=SimpleNamespace(spark=None))
    with pytest.raises(ValidationError, match="through a Spark session"):
        usage.build_frame(no_spark, chosen, sources())


def test_default_sources_build_only_what_the_kind_needs() -> None:
    messages = usage.default_sources(ctx(), options())
    assert messages.genie is not None
    assert messages.sql is None
    cost = usage.default_sources(ctx(), usage_options_of({"usage": "cost", "usage_warehouses": ("w1",)}))
    assert cost.genie is None
    assert cost.sql is not None


def test_default_sql_reads_rows_through_spark() -> None:
    class Row(dict):
        def asDict(self) -> dict[str, Any]:  # noqa: N802 - Spark's name
            return dict(self)

    spark = SimpleNamespace(sql=lambda text: SimpleNamespace(collect=lambda: [Row(a=1, text=text)]))
    cost = usage.default_sources(ctx(spark=spark), usage_options_of({"usage": "cost", "usage_warehouses": ("w1",)}))
    assert cost.sql is not None
    assert cost.sql("SELECT 1") == [{"a": 1, "text": "SELECT 1"}]
    no_spark: Any = SimpleNamespace(entry=ctx().entry, io=SimpleNamespace(spark=None))
    local = usage.default_sources(no_spark, usage_options_of({"usage": "cost", "usage_warehouses": ("w1",)}))
    assert local.sql is not None
    with pytest.raises(ValidationError, match="needs a Spark session"):
        local.sql("SELECT 1")


# -- the tracking dashboard ------------------------------------------------------------------------------------------


def test_the_dashboard_passes_the_widget_checks_and_reads_only_the_usage_tables() -> None:
    from bricksmith.dashboards import check, render  # noqa: PLC0415
    from bricksmith.dashboards.render import dataset_columns, placeholders  # noqa: PLC0415

    dashboard = usage.usage_dashboard()
    check(dashboard)
    used = {name for dataset in dashboard.datasets for name in placeholders(dataset.sql)}
    assert used == {"genie_messages", "genie_feedback", "genie_benchmarks", "genie_cost"}
    text = {column for columns in TEXT_COLUMNS.values() for column in columns}
    for dataset in dashboard.datasets:
        assert not set(dataset_columns(dataset)) & text
        assert not any(
            f" {column}," in dataset.sql or f" {column} " in dataset.sql for column in ("answer", "sql", "note")
        )
    rendered = render(dashboard, lambda logical: f"cat.ops.{logical}")
    queries = "".join(line for dataset in rendered["datasets"] for line in dataset["queryLines"])
    assert "{{" not in queries
    assert "FROM cat.ops.genie_cost" in queries
    assert dashboard.display_name == "Genie usage"
    bench = next(dataset for dataset in dashboard.datasets if dataset.name == "benchmarks")
    assert "AS review" in bench.sql


def test_the_dashboard_takes_the_project_logical_names() -> None:
    from bricksmith.dashboards.render import placeholders  # noqa: PLC0415

    dashboard = usage.usage_dashboard(messages="msgs", feedback="fb", benchmarks="bench", cost="spend", title="T")
    assert {name for dataset in dashboard.datasets for name in placeholders(dataset.sql)} == {
        "msgs", "fb", "bench", "spend",
    }  # fmt: skip
    with pytest.raises(ValidationError, match="plain identifiers"):
        usage.usage_dashboard(messages="x} DROP")


def test_the_dashboard_deploys_as_a_bundle_resource() -> None:
    pytest.importorskip("databricks.bundles")
    from bricksmith.dashboards.bundle import dashboard_resources  # noqa: PLC0415

    resources = dashboard_resources(
        usage.usage_dashboard(), dataset_catalog="cat", dataset_schema="ops", names=lambda name: f"cat.ops.{name}"
    )
    assert resources.dashboards
