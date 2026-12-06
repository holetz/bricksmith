from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bricksmith.ops.cards import format_card
from bricksmith.ops.notify import AlertEvent, bound_payload

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "ops"


def _alert(**overrides: Any) -> AlertEvent:  # noqa: ANN401 - synthetic overrides
    fields: dict[str, Any] = {
        "kind": "statistical_alert",
        "subject": "orders_daily.amount",
        "message": "The mean of amount left its expected band for two runs in a row.",
        "severity": "critical",
        "error_class": "statistical_alert",
        "target": "dev",
        "run_id": "run-0042",
        "plan_fingerprint": "f1a2b3c4",
        "occurred_at": "2026-01-02T03:04:05+00:00",
        "details": {"owner": "team-a", "criticality": "high", "observed": 12.5, "band": [1, 10]},
    }
    fields.update(overrides)
    return AlertEvent(**fields)


def _size(card: dict[str, Any]) -> int:
    return len(json.dumps(card, sort_keys=True).encode())


@pytest.mark.parametrize(("fixture", "max_bytes"), [("chat_card_full.json", 4096), ("chat_card_bounded.json", 800)])
def test_the_card_equals_its_golden_file(fixture: str, max_bytes: int) -> None:
    card = format_card(bound_payload(_alert(), 4096), max_bytes=max_bytes)
    assert card == json.loads((GOLDEN / fixture).read_text(encoding="utf-8"))


@pytest.mark.parametrize("max_bytes", [256, 300, 350, 420, 512, 700, 1024])
def test_the_card_never_exceeds_its_limit(max_bytes: int) -> None:
    alert = _alert(message="x" * 3000, subject="s" * 400, details={f"k{i}": "v" * 50 for i in range(40)})
    card = format_card(bound_payload(alert, 8192), max_bytes=max_bytes)
    assert _size(card) <= max_bytes
    assert card["truncated"] is True
    assert card["title"].startswith("[")


def test_a_card_that_fits_is_not_truncated_and_keeps_its_order() -> None:
    card = format_card(bound_payload(_alert(), 4096))
    assert card["truncated"] is False
    assert [s["heading"] for s in card["sections"]] == ["Alert", "Run", "Details"]
    assert [f["name"] for f in card["sections"][2]["facts"]] == ["band", "criticality", "observed", "owner"]
    assert card["sections"][2]["facts"][0]["value"] == "[1,10]"


def test_missing_fields_are_left_out() -> None:
    card = format_card({"kind": "task_failure", "message": "boom"})
    assert card["title"] == "[WARNING] task_failure"
    assert card["sections"] == [{"heading": "Alert", "facts": [{"name": "Kind", "value": "task_failure"}]}]
    assert card["key"] == ""


def test_a_limit_below_the_floor_is_refused() -> None:
    with pytest.raises(ValueError, match="at least 256"):
        format_card({"kind": "x"}, max_bytes=255)


def test_a_key_too_long_for_the_limit_is_refused() -> None:
    with pytest.raises(ValueError, match="cannot fit"):
        format_card({"kind": "x", "dedup_key": "k" * 400}, max_bytes=256)
