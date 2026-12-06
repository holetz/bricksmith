"""Per-segment models: spec segments, graph expansion, per-segment runs, versions and pass-through (synthetic)."""
# ruff: noqa: PT018 - dense assertions on hand-derived values

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.mlops.errors import DatasetError
from bricksmith.mlops.spec import parse_spec, segment_model_name


def spec_data(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401 - plain spec values
    """A synthetic spec: two modeled segments (``north``, ``south``) and one pass-through (``trial``)."""
    data: dict[str, Any] = {
        "model": "orders_v1",
        "columns": {"key": ["item_id"]},
        "segments": [
            {"name": "north", "where": {"column": "region", "op": "eq", "value": "n"}},
            {"name": "south", "where": {"column": "region", "op": "eq", "value": "s"}},
            {"name": "trial", "where": {"column": "region", "op": "eq", "value": "t"}, "passthrough": True},
        ],
        "features": [{"name": "size", "type": "double"}],
        "label": {"name": "returned", "type": "int", "maturity_days": 0},
    }
    data.update(overrides)
    return data


def test_segments_declare_passthrough_and_list_their_names() -> None:
    spec = parse_spec(spec_data())
    assert spec.segment_names() == ("north", "south", "trial")
    assert spec.segment_names(passthrough=False) == ("north", "south")
    assert spec.segment_names(passthrough=True) == ("trial",)
    assert spec.segment("trial").passthrough and not spec.segment("north").passthrough
    with pytest.raises(DatasetError, match="declares no segment 'east'"):
        spec.segment("east")
    assert segment_model_name("orders_v1", "north") == "orders_v1__north"


def test_passthrough_is_refused_outside_segments_and_must_be_a_boolean() -> None:
    exclusion = {"name": "x", "where": {"column": "size", "op": "lt", "value": 0}, "passthrough": True}
    with pytest.raises(DatasetError, match="unknown keys: passthrough"):
        parse_spec(spec_data(exclusions=[exclusion]))
    bad = spec_data()
    bad["segments"][0]["passthrough"] = "yes"
    with pytest.raises(DatasetError, match="passthrough must be true or false"):
        parse_spec(bad)


def test_the_canonical_hash_only_moves_when_passthrough_is_set() -> None:
    plain = spec_data()
    plain["segments"] = plain["segments"][:2]
    explicit = spec_data()
    explicit["segments"] = [{**s, "passthrough": False} for s in explicit["segments"][:2]]
    assert parse_spec(plain).config_hash() == parse_spec(explicit).config_hash()
    assert "passthrough" not in parse_spec(plain).to_dict()["segments"][0]
    assert parse_spec(spec_data()).to_dict()["segments"][2]["passthrough"] is True
