"""Synthetic tests for ``registry suggest``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.registry import parse_registry, suggest

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_REGISTRY = {
    "version": 1,
    "columns": [
        {"name": "customer_id", "type": "bigint", "description": "Unique identifier of the customer"},
        {"name": "net_amount", "type": "decimal(18,2)", "description": "Total value of an order after discounts"},
        {"name": "created_at", "type": "timestamp", "description": "When the record was created"},
    ],
    "tables": {"main.sales.orders": {"description": "One row per purchase order"}},
}


def test_synonym_description_returns_existing_equivalent() -> None:
    result = suggest(parse_registry(_REGISTRY), "client_key", "Identifier for the client")
    assert result.decision == "reuse"
    assert result.best == "customer_id"
    assert result.candidates[0].kind == "column"


def test_exact_name_scores_one() -> None:
    result = suggest(parse_registry(_REGISTRY), "created_at")
    assert result.candidates[0].score == 1.0
    assert result.decision == "reuse"


def test_nothing_similar_is_new() -> None:
    result = suggest(parse_registry(_REGISTRY), "wind_speed", "Measured gust speed of the weather station")
    assert result.decision == "new"
    assert result.best is None
    assert result.candidates == ()


def test_limit_and_min_score() -> None:
    registry = parse_registry(_REGISTRY)
    assert len(suggest(registry, "order_total", "value of the order", limit=1).candidates) == 1
    assert suggest(registry, "client_key", "Identifier for the client", min_score=1.1).decision == "new"


def _write(tmp_path: Path) -> Path:
    path = tmp_path / "columns.toml"
    path.write_text(
        'version = 1\n[[columns]]\nname = "customer_id"\ntype = "bigint"\ndescription = "Identifier of the customer"\n',
        encoding="utf-8",
    )
    return path


def test_cli_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "registry",
            "suggest",
            "--registry",
            str(_write(tmp_path)),
            "--name",
            "client_key",
            "--description",
            "identifier for the client",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["decision"] == "reuse"
    assert payload["best"] == "customer_id"


def test_cli_text_new(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["registry", "suggest", "--registry", str(_write(tmp_path)), "--name", "wind_speed"]) == 0
    assert "decision new" in capsys.readouterr().out
