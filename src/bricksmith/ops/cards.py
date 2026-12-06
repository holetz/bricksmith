"""Structured chat cards for alerts: a vendor-neutral card with sections and facts, bounded in size."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from bricksmith.ops.notify import MIN_PAYLOAD_BYTES

if TYPE_CHECKING:
    from collections.abc import Mapping

CARD_TYPE = "alert_card"
CARD_VERSION = 1
ELLIPSIS = "…"
_ALERT_FACTS = (
    ("kind", "Kind"),
    ("subject", "Subject"),
    ("target", "Target"),
    ("error_class", "Error class"),
    ("occurred_at", "Occurred at"),
)
_RUN_FACTS = (("run_id", "Run id"), ("plan_fingerprint", "Plan fingerprint"))


def _value(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _facts(payload: Mapping[str, Any], names: tuple[tuple[str, str], ...]) -> list[dict[str, str]]:
    return [{"name": label, "value": _value(payload[key])} for key, label in names if payload.get(key)]


def _size(card: Mapping[str, Any]) -> int:
    return len(json.dumps(card, sort_keys=True).encode())


def _shorten(text: str, length: int) -> str:
    return text if len(text) <= length else text[: max(length - 1, 0)] + ELLIPSIS


def _build(payload: Mapping[str, Any]) -> dict[str, Any]:
    severity = str(payload.get("severity") or "warning")
    kind, subject = str(payload.get("kind") or "alert"), str(payload.get("subject") or "")
    details = payload.get("details") or {}
    sections = [
        {"heading": "Alert", "facts": _facts(payload, _ALERT_FACTS)},
        {"heading": "Run", "facts": _facts(payload, _RUN_FACTS)},
        {"heading": "Details", "facts": [{"name": str(k), "value": _value(details[k])} for k in sorted(details)]},
    ]
    return {
        "type": CARD_TYPE,
        "version": CARD_VERSION,
        "title": f"[{severity.upper()}] {kind}: {subject}" if subject else f"[{severity.upper()}] {kind}",
        "summary": str(payload.get("message") or ""),
        "severity": severity,
        "key": str(payload.get("dedup_key") or ""),
        "truncated": bool(payload.get("truncated")),
        "sections": [section for section in sections if section["facts"]],
    }


def _trim_text(card: dict[str, Any], field: str, max_bytes: int) -> None:
    while _size(card) > max_bytes and len(card[field]) > 1:
        over = _size(card) - max_bytes
        card[field] = _shorten(card[field], max(len(card[field]) - over, 1))


def format_card(payload: Mapping[str, Any], *, max_bytes: int = 4096) -> dict[str, Any]:
    """Return the structured card for an alert payload; its JSON encoding is at most ``max_bytes``.

    ``payload`` is what :class:`~bricksmith.ops.notify.AlertNotifier` hands an adapter (already redacted).
    When the card is too large it drops detail facts (last first), then the run section, then alert facts,
    then shortens the summary and the title, and sets ``truncated``.
    """
    if max_bytes < MIN_PAYLOAD_BYTES:
        msg = f"card max_bytes must be at least {MIN_PAYLOAD_BYTES}"
        raise ValueError(msg)
    card = _build(payload)
    if _size(card) <= max_bytes:
        return card
    card["truncated"] = True
    for heading in ("Details", "Run", "Alert"):
        section = next((s for s in card["sections"] if s["heading"] == heading), None)
        while section is not None and section["facts"] and _size(card) > max_bytes:
            section["facts"].pop()
        if section is not None and not section["facts"]:
            card["sections"].remove(section)
    _trim_text(card, "summary", max_bytes)
    _trim_text(card, "title", max_bytes)
    if _size(card) > max_bytes:
        msg = f"alert card cannot fit in {max_bytes} bytes (its key alone is {len(card['key'])} characters)"
        raise ValueError(msg)
    return card
