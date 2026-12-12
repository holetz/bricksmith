"""The report-file validators over synthetic documents: the three verdicts and their reasons."""

from __future__ import annotations

import builtins
import json
from typing import TYPE_CHECKING

from bricksmith.reportfiles import (
    FAILED,
    NOT_VERIFIED,
    PASSED,
    validate_fields,
    validate_parity,
    validate_references,
    validate_schema,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

SCHEMA = {
    "type": "object",
    "required": ["pages"],
    "properties": {"pages": {"type": "array", "items": {"type": "object", "required": ["id"]}}},
}


def _write(path: Path, content: object) -> Path:
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def test_schema_passes_and_fails_with_the_pointer(tmp_path: Path) -> None:
    schema = _write(tmp_path / "schema.json", SCHEMA)
    good = validate_schema(_write(tmp_path / "good.json", {"pages": [{"id": "a"}]}), schema)
    bad = validate_schema(_write(tmp_path / "bad.json", {"pages": [{"name": "a"}]}), schema)
    assert good.verdict == PASSED
    assert bad.verdict == FAILED
    assert bad.findings[0].message.startswith("/pages/0:")


def test_schema_without_the_extra_is_not_verified_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_import = builtins.__import__

    def blocked(name: str, *args: object, **kwargs: object) -> object:
        if name.split(".", maxsplit=1)[0] == "jsonschema":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", blocked)
    verdict = validate_schema(_write(tmp_path / "r.json", {}), _write(tmp_path / "s.json", SCHEMA))
    assert verdict.verdict == NOT_VERIFIED
    assert "report-files" in verdict.reasons[0]
    assert not verdict.ok


def test_schema_inputs_missing_or_broken(tmp_path: Path) -> None:
    report = _write(tmp_path / "r.json", {"pages": []})
    assert validate_schema(report, tmp_path / "absent.json").verdict == NOT_VERIFIED
    assert validate_schema(report, _write(tmp_path / "s.json", "{")).verdict == NOT_VERIFIED
    assert validate_schema(report, _write(tmp_path / "t.json", {"type": 5})).verdict == NOT_VERIFIED
    schema = _write(tmp_path / "ok.json", SCHEMA)
    assert validate_schema(tmp_path / "gone.json", schema).verdict == NOT_VERIFIED
    assert validate_schema(_write(tmp_path / "broken.json", "{"), schema).verdict == FAILED


def test_references_unique_duplicate_and_vacuous(tmp_path: Path) -> None:
    unique = _write(tmp_path / "u.json", {"id": "r", "pages": [{"id": "a"}, {"id": "b"}]})
    dup = _write(tmp_path / "d.json", {"pages": [{"id": "a", "visuals": [{"id": "a"}]}]})
    empty = _write(tmp_path / "e.json", {"pages": []})
    assert validate_references(unique).verdict == PASSED
    failed = validate_references(dup)
    assert failed.verdict == FAILED
    assert "'a' appears 2 times" in failed.findings[0].message
    vacuous = validate_references(empty)
    assert vacuous.verdict == NOT_VERIFIED
    assert "nothing to check" in vacuous.reasons[0]
    assert validate_references(dup, key="name").verdict == NOT_VERIFIED
    assert validate_references(tmp_path / "gone.json").verdict == NOT_VERIFIED
    assert validate_references(_write(tmp_path / "x.json", "[")).verdict == FAILED


def test_references_compare_ids_by_typed_json_value(tmp_path: Path) -> None:
    mixed = _write(
        tmp_path / "m.json", '[{"id": 1}, {"id": "1"}, {"id": true}, {"id": "True"}, {"id": 1.5}, {"id": "1.5"}]'
    )
    assert validate_references(mixed).verdict == PASSED
    same_number = validate_references(_write(tmp_path / "n.json", '[{"id": 1}, {"id": 1}]'))
    assert same_number.verdict == FAILED
    assert same_number.findings[0].message == "id 1 appears 2 times"
    same_bool = validate_references(_write(tmp_path / "b.json", '[{"id": true}, {"id": true}]'))
    assert same_bool.findings[0].message == "id True appears 2 times"


def test_parity_treats_nan_at_the_same_path_as_equal(tmp_path: Path) -> None:
    nan_left = _write(tmp_path / "l.json", '{"v": NaN, "w": [NaN]}')
    nan_right = _write(tmp_path / "r.json", '{"v": NaN, "w": [NaN]}')
    assert validate_parity(nan_left, nan_right).verdict == PASSED
    assert validate_parity(nan_left, nan_left).verdict == PASSED
    against_number = validate_parity(nan_left, _write(tmp_path / "n.json", '{"v": 1, "w": [NaN]}'))
    assert against_number.verdict == FAILED
    assert against_number.findings[0].message.startswith("/v:")
    against_text = validate_parity(nan_left, _write(tmp_path / "s.json", '{"v": "NaN", "w": [NaN]}'))
    assert against_text.verdict == FAILED
    moved = validate_parity(nan_left, _write(tmp_path / "p.json", '{"v": NaN, "w": [1]}'))
    assert [finding.message for finding in moved.findings] == ["/w/0: NaN against 1"]


def test_fields_exist_in_the_model(tmp_path: Path) -> None:
    model = _write(tmp_path / "model.json", {"sales": ["amount", "day"]})
    good = _write(tmp_path / "g.json", {"v": [{"entity": "sales", "field": "amount"}]})
    unknown_field = _write(tmp_path / "f.json", {"v": [{"entity": "sales", "field": "cost"}]})
    unknown_entity = _write(tmp_path / "e.json", {"v": {"entity": "stock", "field": "qty"}})
    assert validate_fields(good, model).verdict == PASSED
    field_verdict = validate_fields(unknown_field, model)
    assert field_verdict.verdict == FAILED
    assert field_verdict.findings[0].rule == "report_file.unknown_field"
    assert validate_fields(unknown_entity, model).findings[0].rule == "report_file.unknown_entity"
    custom = _write(tmp_path / "c.json", {"v": {"table": "sales", "column": "day"}})
    assert validate_fields(custom, model, entity_key="table", field_key="column").verdict == PASSED


def test_fields_not_verified_when_nothing_to_check_or_model_unusable(tmp_path: Path) -> None:
    model = _write(tmp_path / "model.json", {"sales": ["amount"]})
    none = _write(tmp_path / "n.json", {"v": [{"entity": "sales"}]})
    assert validate_fields(none, model).verdict == NOT_VERIFIED
    report = _write(tmp_path / "r.json", {"entity": "sales", "field": "amount"})
    assert validate_fields(report, tmp_path / "absent.json").verdict == NOT_VERIFIED
    assert validate_fields(report, _write(tmp_path / "m1.json", ["sales"])).verdict == NOT_VERIFIED
    assert validate_fields(report, _write(tmp_path / "m2.json", {"sales": "amount"})).verdict == NOT_VERIFIED
    assert validate_fields(tmp_path / "gone.json", model).verdict == NOT_VERIFIED
    assert validate_fields(_write(tmp_path / "b.json", "{"), model).verdict == FAILED


def test_parity_lists_differences_and_honors_ignore(tmp_path: Path) -> None:
    left = _write(tmp_path / "a.json", {"id": "x", "pages": [{"title": "A", "n": 1}], "only": True})
    right = _write(tmp_path / "b.json", {"id": "y", "pages": [{"title": "B", "n": 1}, {}]})
    verdict = validate_parity(left, right)
    assert verdict.verdict == FAILED
    messages = [finding.message for finding in verdict.findings]
    assert any(message.startswith("/pages/0/title:") for message in messages)
    assert any(message.startswith("/id:") for message in messages)
    assert "/only: only in the file" in messages
    assert any("lists differ in length" in message for message in messages)
    same_left = _write(tmp_path / "c.json", {"id": "x", "pages": [1]})
    same_right = _write(tmp_path / "d.json", {"id": "y", "pages": [1]})
    assert validate_parity(same_left, same_right, ignore=["id"]).verdict == PASSED
    assert (
        validate_parity(_write(tmp_path / "t1.json", {"n": 1}), _write(tmp_path / "t2.json", {"n": True})).verdict
        == FAILED
    )


def test_parity_caps_differences_and_flags_unreadable_inputs(tmp_path: Path) -> None:
    many = _write(tmp_path / "m.json", list(range(30)))
    other = _write(tmp_path / "o.json", [value + 1 for value in range(30)])
    verdict = validate_parity(many, other)
    assert len(verdict.findings) == 21
    assert "10 more differences" in verdict.findings[-1].message
    assert validate_parity(many, tmp_path / "gone.json").verdict == NOT_VERIFIED
    assert validate_parity(tmp_path / "gone.json", many).verdict == NOT_VERIFIED
    assert validate_parity(many, _write(tmp_path / "bad.json", "{")).verdict == NOT_VERIFIED
    assert validate_parity(_write(tmp_path / "b2.json", "{"), many).verdict == FAILED


def test_verdict_serializes(tmp_path: Path) -> None:
    verdict = validate_references(_write(tmp_path / "d.json", [{"id": 1}, {"id": 1}]))
    payload = verdict.to_dict()
    assert payload["verdict"] == FAILED
    assert "failed: references" in verdict.to_text()
    absent = validate_references(tmp_path / "gone.json")
    assert "not verified:" in absent.to_text()
