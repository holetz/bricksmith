from __future__ import annotations

import json
import urllib.error
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

import pytest

from bricksmith.io.secrets import SecretRef
from bricksmith.ops.cards import ChatCardAdapter, format_card
from bricksmith.ops.notify import AlertEvent, AlertNotifier, bound_payload

if TYPE_CHECKING:
    from collections.abc import Callable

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


HOOK_URL = "https://chat.invalid/hooks/synthetic-0001"
REF = "secret:alerts/chat-webhook"


class _Response:
    status = 200

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _Opener:
    def __init__(self, error: Exception | None = None) -> None:
        self.requests: list[Any] = []
        self.error = error

    def __call__(self, request: Any, timeout: float) -> _Response:  # noqa: ANN401 - urllib request
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return _Response()


def _resolver(calls: list[SecretRef]) -> Callable[[SecretRef], str]:
    def resolve(ref: SecretRef) -> str:
        calls.append(ref)
        return HOOK_URL

    return resolve


def test_the_adapter_refuses_a_literal_url() -> None:
    with pytest.raises(ValueError, match="secret reference"):
        ChatCardAdapter(HOOK_URL, _resolver([]))


def test_the_adapter_resolves_once_lazily_and_posts_the_card() -> None:
    calls: list[SecretRef] = []
    opener = _Opener()
    adapter = ChatCardAdapter(REF, _resolver(calls), opener=opener)
    assert calls == []
    payload = bound_payload(_alert(), 4096)
    adapter.deliver(payload)
    adapter.deliver(payload)
    assert calls == [SecretRef("alerts", "chat-webhook")]
    request, _ = opener.requests[0]
    assert request.full_url == HOOK_URL
    assert json.loads(request.data) == format_card(payload)
    assert HOOK_URL not in repr(adapter)
    assert REF in repr(adapter)


def test_a_resolver_failure_names_the_reference_only() -> None:
    def broken(ref: SecretRef) -> str:
        msg = f"no access to {ref} at {HOOK_URL}"
        raise PermissionError(msg)

    adapter = ChatCardAdapter(SecretRef("alerts", "chat-webhook"), broken, opener=_Opener())
    with pytest.raises(RuntimeError) as caught:
        adapter.deliver({"kind": "x"})
    assert REF in str(caught.value)
    assert HOOK_URL not in str(caught.value)


def test_a_secret_holding_a_plain_http_url_is_refused_without_echoing_it() -> None:
    adapter = ChatCardAdapter(REF, lambda _ref: "http://chat.invalid/hooks/synthetic-0001", opener=_Opener())
    with pytest.raises(ValueError, match="https") as caught:
        adapter.deliver({"kind": "x"})
    assert "synthetic-0001" not in str(caught.value)


def test_failed_deliveries_through_the_notifier_never_show_the_url() -> None:
    error = urllib.error.HTTPError(HOOK_URL, 500, f"failed {HOOK_URL}", Message(), None)
    adapter = ChatCardAdapter(REF, _resolver([]), opener=_Opener(error))
    notifier = AlertNotifier([adapter], max_attempts=2)
    (record,) = notifier.notify(_alert())
    assert record.status == "failed"
    assert record.adapter == "chat_card"
    assert "HTTP 500" in record.error
    assert HOOK_URL not in json.dumps(record.to_dict())


def test_the_adapter_is_exported_from_ops() -> None:
    from bricksmith import ops  # noqa: PLC0415

    assert ops.ChatCardAdapter is ChatCardAdapter
    assert ops.format_card is format_card
