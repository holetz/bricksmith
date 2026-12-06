"""Structured chat cards for alerts: a vendor-neutral card with sections and facts, bounded in size."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from bricksmith._http import OPENER
from bricksmith.io.secrets import SecretRef, is_ref
from bricksmith.ops.adapters import WebhookAdapter
from bricksmith.ops.notify import MIN_PAYLOAD_BYTES

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.io.secrets import SecretResolver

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


class ChatCardAdapter:
    """POST each alert as a structured card to a chat webhook whose URL is a secret reference.

    The URL is never given in clear: ``url_ref`` is ``secret:<scope>/<key>`` (or a :class:`SecretRef`), resolved
    through ``resolver`` on the first delivery. Errors and ``repr`` name the reference, never the URL.
    ``formatter`` maps the bounded payload to the body; the default is :func:`format_card`.
    """

    name = "chat_card"

    def __init__(  # noqa: PLR0913 - one keyword per documented knob
        self,
        url_ref: SecretRef | str,
        resolver: SecretResolver,
        *,
        max_bytes: int = 4096,
        formatter: Callable[..., Mapping[str, Any]] = format_card,
        timeout: float = 10.0,
        allow_insecure: bool = False,
        opener: Callable[..., Any] = OPENER.open,
    ) -> None:
        """Keep the reference; a literal URL (anything not ``secret:<scope>/<key>``) is refused."""
        if isinstance(url_ref, str):
            if not is_ref(url_ref):
                msg = "chat card webhook url must be a secret reference secret:<scope>/<key>, never the url itself"
                raise ValueError(msg)
            url_ref = SecretRef.parse(url_ref)
        if max_bytes < MIN_PAYLOAD_BYTES:
            msg = f"card max_bytes must be at least {MIN_PAYLOAD_BYTES}"
            raise ValueError(msg)
        self.url_ref = url_ref
        self.max_bytes = max_bytes
        self._resolver = resolver
        self._formatter = formatter
        self._webhook_options: dict[str, Any] = {"timeout": timeout, "allow_insecure": allow_insecure, "opener": opener}
        self._webhook: WebhookAdapter | None = None

    def __repr__(self) -> str:
        """Name the reference only."""
        return f"ChatCardAdapter(url_ref={str(self.url_ref)!r})"

    def _target(self) -> WebhookAdapter:
        if self._webhook is None:
            try:
                url = self._resolver(self.url_ref)
            except Exception as error:  # noqa: BLE001 - never echo what the resolver reports
                msg = f"chat card webhook secret {self.url_ref} could not be resolved ({type(error).__name__})"
                raise RuntimeError(msg) from None
            try:
                self._webhook = WebhookAdapter(url, **self._webhook_options)
            except ValueError:
                msg = f"chat card webhook secret {self.url_ref} does not hold an https url"
                raise ValueError(msg) from None
        return self._webhook

    def deliver(self, payload: Mapping[str, Any]) -> None:
        """Format ``payload`` as a card and send it; failures raise messages without the URL."""
        self._target().deliver(self._formatter(payload, max_bytes=self.max_bytes))
