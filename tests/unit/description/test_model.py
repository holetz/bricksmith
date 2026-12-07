"""The neutral project description: round trip, strict loading and the schema's agreement with the loader."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.description import (
    FORMAT,
    SUPPORTED_VERSIONS,
    Column,
    DescribedEdge,
    DescribedJob,
    DescribedOutput,
    DescribedTask,
    ProjectDescription,
    description_schema,
    load_description,
    parse_description,
)
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from pathlib import Path


def sample() -> ProjectDescription:
    return ProjectDescription(
        tasks=(
            DescribedTask("shop.report", "report", "notebook", (), scope="shop"),
            DescribedTask("shop.orders", "orders", "table", ("shop.orders",), scope="shop", duration_seconds=12.5),
        ),
        outputs=(
            DescribedOutput(
                "shop.orders", "dev.shop.orders", ("shop.orders",), (Column("id", "bigint", "key"), Column("v", ""))
            ),
        ),
        edges=(
            DescribedEdge("shop.report", "shop.orders", "shop.orders", "orders", "data", "declared"),
            DescribedEdge("shop.orders", None, "raw.feed", "raw.feed", "external", "inferred"),
        ),
        jobs=(DescribedJob("nightly", "Nightly", ("shop.orders", "shop.report")),),
    )


def document() -> dict[str, Any]:
    return json.loads(sample().to_json())


def test_json_round_trip_is_identical() -> None:
    description = sample()
    text = description.to_json()
    again = load_description(text)
    assert again == description
    assert again.to_json() == text
    assert [item.id for item in again.tasks] == ["shop.orders", "shop.report"]
    assert again.task("shop.orders").duration_seconds == pytest.approx(12.5)


def test_a_file_loads_too(tmp_path: Path) -> None:
    path = tmp_path / "project.json"
    path.write_text(sample().to_json(), encoding="utf-8")
    assert load_description(path) == sample()


def test_an_unknown_version_is_refused_with_the_supported_list() -> None:
    data = document() | {"version": 99}
    with pytest.raises(ValidationError, match=r"unsupported project description version 99; supported: 1, 2"):
        parse_description(data)
    assert SUPPORTED_VERSIONS == (1, 2)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(format="other"), "format must be"),
        (lambda d: d.update(extra=1), r"unknown key\(s\) extra"),
        (lambda d: d["tasks"][0].update(colour="red"), r"tasks\[0\] has unknown key\(s\) colour"),
        (lambda d: d["tasks"][0].update(duration_seconds=-1), "duration_seconds must be"),
        (lambda d: d["tasks"].append(dict(d["tasks"][0])), "appears more than once"),
        (lambda d: d["edges"][0].update(kind="sideways"), "kind must be one of"),
        (lambda d: d["edges"][0].update(consumer="ghost"), "unknown task 'ghost'"),
        (lambda d: d["edges"][1].update(producer=None, kind="data"), "only an external edge may"),
        (lambda d: d["outputs"][0].update(producers=["ghost"]), "unknown task 'ghost'"),
        (lambda d: d["jobs"][0].update(tasks=["ghost"]), "job nightly names unknown task"),
        (lambda d: d.pop("edges"), "lacks edges"),
    ],
)
def test_malformed_documents_are_refused(change: Any, message: str) -> None:  # noqa: ANN401 - a mutator
    data = document()
    change(data)
    with pytest.raises(ValidationError, match=message):
        parse_description(data)


def test_jobs_are_optional_and_invalid_json_is_refused() -> None:
    data = document()
    del data["jobs"]
    assert parse_description(data).jobs == ()
    with pytest.raises(ValidationError, match="not valid JSON"):
        load_description("{oops")


def test_the_schema_names_every_field_the_writer_emits() -> None:
    schema = description_schema()
    props: Any = schema["properties"]
    data = document()
    assert props["format"] == {"const": FORMAT}
    assert set(data) <= set(props)
    for section in ("tasks", "outputs", "edges", "jobs"):
        item_schema = props[section]["items"]
        assert set(data[section][0]) <= set(item_schema["properties"]), section
        assert set(item_schema["required"]) <= set(data[section][0]), section
    columns = props["outputs"]["items"]["properties"]["columns"]["items"]
    assert set(data["outputs"][0]["columns"][0]) <= set(columns["properties"])
    assert description_schema() == schema
    assert description_schema() is not schema


def test_null_task_path_and_line_load_and_validate_against_the_schema() -> None:
    from jsonschema import Draft202012Validator  # noqa: PLC0415 - a dev dependency, used only here

    data = document()
    for task in data["tasks"]:
        task["path"] = None
        task["line"] = None
    loaded = parse_description(data)
    assert all(task.path is None and task.line is None for task in loaded.tasks)
    errors = [error.message for error in Draft202012Validator(description_schema()).iter_errors(data)]
    assert errors == []


def test_history_round_trips_at_version_two() -> None:
    description = ProjectDescription(
        tasks=(DescribedTask("a", "a", "table", history=(3.0, 4.5)),), outputs=(), edges=()
    )
    data = json.loads(description.to_json())
    assert data["version"] == 2
    assert data["tasks"][0]["history"] == [3.0, 4.5]
    assert parse_description(data).task("a").history == (3.0, 4.5)


def test_a_version_one_document_still_loads_without_history() -> None:
    data: dict[str, Any] = document() | {"version": 1}
    for task in data["tasks"]:
        del task["history"]
    again = parse_description(data)
    assert again == sample()
    assert all(item.history == () for item in again.tasks)


def test_history_is_refused_in_a_version_one_document() -> None:
    data: dict[str, Any] = document() | {"version": 1}
    data["tasks"][0]["history"] = [1.0]
    with pytest.raises(ValidationError, match=r"has unknown key\(s\) history"):
        parse_description(data)


@pytest.mark.parametrize("bad", [[-1], ["1"], [True], "5", [None]])
def test_a_bad_history_is_refused(bad: object) -> None:
    data = document()
    data["tasks"][0]["history"] = bad
    with pytest.raises(ValidationError, match=r"history"):
        parse_description(data)
