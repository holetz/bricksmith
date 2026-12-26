"""Normalized Genie records, parsed tolerantly from SDK objects or plain mappings so API drift never raises."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from bricksmith.portal.shown import clean

#: The stored feedback words; anything else is ``none``.
RATINGS = ("positive", "negative", "none")


def pick(obj: object, *names: str, default: Any = None) -> Any:  # noqa: ANN401 - reads any attribute or key
    """Return the first present attribute or mapping key of ``names`` (enums give their ``value``)."""
    for name in names:
        value = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
        if value is not None:
            return getattr(value, "value", value)
    return default


def _text(value: object) -> str:
    return "" if value is None else str(value)


@dataclass(frozen=True)
class Space:
    """A Genie space: its id, title, description and the tables it answers from."""

    id: str
    title: str
    description: str = ""
    sources: tuple[str, ...] = ()

    @classmethod
    def parse(cls, raw: object) -> Space:
        """Build a space from an SDK object or mapping."""
        tables = pick(raw, "table_identifiers", "tables", default=()) or ()
        return cls(
            _text(pick(raw, "space_id", "id")),
            _text(pick(raw, "title", "display_name", default="")),
            _text(pick(raw, "description", default="")),
            tuple(_text(t) for t in tables),
        )

    def payload(self) -> dict[str, Any]:
        """Return the space as JSON-able fields."""
        return {**asdict(self), "sources": list(self.sources)}


@dataclass(frozen=True)
class Conversation:
    """One conversation of a space."""

    id: str
    title: str = ""
    created: str = ""

    @classmethod
    def parse(cls, raw: object) -> Conversation:
        """Build a conversation from an SDK object or mapping."""
        return cls(
            _text(pick(raw, "conversation_id", "id")),
            _text(pick(raw, "title", "content", default="")),
            _text(pick(raw, "created_timestamp", "created_at", "created", default="")),
        )

    def payload(self) -> dict[str, Any]:
        """Return the conversation as JSON-able fields."""
        return asdict(self)


@dataclass(frozen=True)
class Message:
    """One question with Genie's answer, the SQL it ran, its status, any failure and the user's feedback."""

    id: str
    question: str
    answer: str = ""
    sql: str = ""
    status: str = ""
    error: str = ""
    rating: str = "none"
    created: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        """Whether Genie failed to answer."""
        return bool(self.error) or self.status.upper() in {"FAILED", "CANCELLED", "QUERY_RESULT_EXPIRED"}

    @classmethod
    def parse(cls, raw: object) -> Message:
        """Build a message from an SDK object or mapping, reading the text and query attachments."""
        answer, sql = "", ""
        for attachment in pick(raw, "attachments", default=()) or ():
            text, query = pick(attachment, "text"), pick(attachment, "query")
            if text is not None:
                answer = answer or _text(pick(text, "content", default=""))
            if query is not None:
                sql = sql or _text(pick(query, "query", default=""))
                answer = answer or _text(pick(query, "description", default=""))
        error = pick(raw, "error")
        feedback = pick(pick(raw, "feedback"), "rating", default="")
        rating = {"POSITIVE": "positive", "NEGATIVE": "negative"}.get(_text(feedback).upper(), "none")
        return cls(
            _text(pick(raw, "message_id", "id")),
            _text(pick(raw, "content", "question", default="")),
            answer,
            sql,
            _text(pick(raw, "status", default="")),
            clean(_text(pick(error, "error", "message", default=error) if error is not None else "")),
            rating,
            _text(pick(raw, "created_timestamp", "created_at", default="")),
        )

    def payload(self) -> dict[str, Any]:
        """Return the message as JSON-able fields."""
        found = asdict(self)
        found.pop("extra")
        return {**found, "failed": self.failed}
