"""Write provenance: commit metadata around table writes, the latest-write properties and reading history back."""
# ruff: noqa: ARG002, TRY003, EM101, PT018, SIM105 - compact fakes and dense assertions in synthetic tests

from __future__ import annotations

import json
from typing import Any

from bricksmith.storage import SparkTableIO, WriteProvenance, read_all, read_provenance
from bricksmith.storage.provenance import PROPERTY_PREFIX, USER_METADATA_CONF, property_statement
from tests.unit.storage.test_executor import Fake, Result, Row, frame, opts

STAMP = WriteProvenance("main.sales.orders", "run-1", "plan-abc", "rev123")


class Conf:
    def __init__(self, log: list[str]) -> None:
        self.log, self.values = log, {}

    def set(self, key: str, value: str) -> None:
        self.values[key] = value
        self.log.append(f"conf set {value}")

    def unset(self, key: str) -> None:
        self.values.pop(key, None)
        self.log.append("conf unset")


class ConfFake(Fake):
    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(*args, **kwargs)
        self.conf = Conf(self.log)
        self.during: dict[str, str | None] = {}

    def sql(self, text: str) -> Result:
        if text.split(" ", 1)[0] in {"MERGE", "ALTER"}:
            self.during[text.split(" ", 1)[0]] = self.conf.values.get(USER_METADATA_CONF)
        return super().sql(text)


def test_metadata_round_trips_and_ignores_foreign_text() -> None:
    assert WriteProvenance.from_metadata(STAMP.to_metadata()) == STAMP
    assert WriteProvenance.from_metadata("free text") is None
    assert WriteProvenance.from_metadata(None) is None
    assert WriteProvenance.from_metadata('{"other": 1}') is None
    assert STAMP.to_metadata() == STAMP.to_metadata()  # stable text


def test_property_statement_quotes_values() -> None:
    sql = property_statement("m.s.t", WriteProvenance("it's", "r", "p", "v"))
    assert sql.startswith("ALTER TABLE `m`.`s`.`t` SET TBLPROPERTIES (")
    assert f"'{PROPERTY_PREFIX}task' = 'it\\'s'" in sql and f"'{PROPERTY_PREFIX}revision' = 'v'" in sql


def test_a_write_commits_under_the_metadata_and_clears_it_afterwards() -> None:
    spark = ConfFake({"t": ["id", "v"]})
    io = SparkTableIO(spark)
    io.write("t", frame(spark), operation="merge", options=opts(provenance=STAMP.to_dict()))
    assert spark.during["MERGE"] == STAMP.to_metadata()
    assert spark.during["ALTER"] == STAMP.to_metadata()  # the property commit carries it too
    assert spark.conf.values == {}
    assert spark.log.index(f"conf set {STAMP.to_metadata()}") < spark.log.index("sql MERGE")
    assert spark.log.index("sql ALTER") < spark.log.index("conf unset")


def test_the_metadata_is_cleared_when_the_write_fails() -> None:
    spark = ConfFake({"t": ["id", "v"]}, fail_on="MERGE")
    io = SparkTableIO(spark)
    try:
        io.write("t", frame(spark), operation="merge", options=opts(provenance=STAMP.to_dict()))
    except RuntimeError:
        pass
    assert spark.conf.values == {} and spark.log.count("conf unset") == 1


def test_a_write_without_provenance_touches_no_commit_metadata() -> None:
    spark = ConfFake({"t": ["id", "v"]})
    SparkTableIO(spark).write("t", frame(spark), operation="merge", options=opts())
    assert not any(e.startswith("conf") for e in spark.log) and "sql ALTER" not in spark.log


class RefusingConf(Conf):
    def set(self, key: str, value: str) -> None:
        self.log.append("conf refused")
        raise RuntimeError("[CONFIG_NOT_AVAILABLE.WITHOUT_SUGGESTION] Configuration is not available.")


def test_a_session_that_refuses_the_setting_still_gets_the_properties() -> None:
    spark = ConfFake({"t": ["id", "v"]})
    spark.conf = RefusingConf(spark.log)
    io = SparkTableIO(spark)
    for _ in range(2):
        io.write("t", frame(spark), operation="merge", options=opts(provenance=STAMP.to_dict()))
    assert spark.log.count("conf refused") == 1  # asked once, then remembered
    assert spark.log.count("sql ALTER") == 2 and "conf unset" not in spark.log
    assert [r.state for r in io.results] == ["applied", "applied"]


class HistoryFake(Fake):
    def __init__(self, history: dict[str, list[Any]]) -> None:
        super().__init__()
        self.history = history

    def sql(self, text: str) -> Result:
        for name, rows in self.history.items():
            if f"`{name}`" in text:
                return Result([Row(version=i, userMetadata=m) for i, m in enumerate(rows)])
        raise RuntimeError("TABLE_OR_VIEW_NOT_FOUND")


def test_reading_takes_the_newest_recorded_entry_and_skips_unrecorded_commits() -> None:
    older = WriteProvenance("a", "r0", "p0", "v0")
    spark = HistoryFake({"t": [None, STAMP.to_metadata(), older.to_metadata()], "u": [None, "note"]})
    assert read_provenance(spark, "t") == STAMP
    assert read_provenance(spark, "u") is None
    assert read_provenance(spark, "gone") is None
    assert read_all(spark, ["t", "u", "gone"]) == {"t": STAMP}


def test_reading_falls_back_to_the_properties_commit_where_metadata_is_unavailable() -> None:
    props = json.dumps(STAMP.properties())

    class PropsFake(Fake):
        def sql(self, text: str) -> Result:
            return Result(
                [
                    Row(operation="OPTIMIZE", userMetadata=None, operationParameters={}),
                    Row(operation="SET TBLPROPERTIES", userMetadata=None, operationParameters={"properties": props}),
                    Row(operation="MERGE", userMetadata=None, operationParameters={}),
                ]
            )

    assert read_provenance(PropsFake(), "t") == STAMP
