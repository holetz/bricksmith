"""Suggest existing registry equivalents for a proposed name and description; local, deterministic."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from bricksmith.registry.model import Registry

DEFAULT_MIN_SCORE = 0.5
DEFAULT_LIMIT = 5
LISTING_FLOOR = 0.2
_NAME_WEIGHT = 0.4

_SYNONYM_GROUPS = (
    ("customer", "client", "buyer", "consumer"),
    ("amount", "value", "total", "sum"),
    ("date", "day", "timestamp", "time"),
    ("id", "identifier", "key", "code"),
    ("name", "label", "title"),
    ("price", "cost", "fee", "charge"),
    ("quantity", "qty", "count", "number"),
    ("address", "location"),
    ("start", "begin", "open"),
    ("end", "finish", "close"),
    ("create", "creation", "insert"),
    ("update", "modify", "change"),
    ("order", "purchase"),
    ("product", "item", "article"),
)
_CANONICAL = {word: group[0] for group in _SYNONYM_GROUPS for word in group}
_STOPWORDS = frozenset({"a", "an", "the", "of", "for", "and", "or", "to", "in", "on", "is", "by", "with", "as", "at"})
_SUFFIXES = ("ing", "ed", "s")


def _stem(token: str) -> str:
    if token.endswith("ies") and len(token) > 4:  # noqa: PLR2004 - keep short words whole
        token = token[:-3] + "y"
    else:
        for suffix in _SUFFIXES:
            if token.endswith(suffix) and len(token) - len(suffix) >= 3:  # noqa: PLR2004
                token = token[: -len(suffix)]
                break
    return _CANONICAL.get(token, token)


def tokens(text: str) -> frozenset[str]:
    """Normalised, stemmed and synonym-mapped tokens of ``text``."""
    words = re.split(r"[^a-z0-9]+", text.lower())
    return frozenset(_stem(word) for word in words if word and word not in _STOPWORDS)


@dataclass(frozen=True)
class Candidate:
    """One existing registry entry that may be what the caller wants."""

    kind: str
    name: str
    score: float
    description: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Return the stable JSON form."""
        return {
            "description": self.description,
            "kind": self.kind,
            "name": self.name,
            "reason": self.reason,
            "score": self.score,
        }


@dataclass(frozen=True)
class Suggestion:
    """The candidates found and the decision: reuse an existing entry or create a new one."""

    name: str
    decision: str
    best: str | None
    candidates: tuple[Candidate, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the stable JSON form."""
        return {
            "best": self.best,
            "candidates": [item.to_dict() for item in self.candidates],
            "decision": self.decision,
            "name": self.name,
        }

    def to_text(self) -> str:
        """Return a human-readable summary."""
        if not self.candidates:
            return f"{self.name}: decision new (no similar registry entry)"
        lines = [f"{self.name}: decision {self.decision}" + (f" (best: {self.best})" if self.best else "")]
        lines.extend(
            f"  {item.score:.3f}  {item.kind} {item.name}  [{item.reason}]"
            + (f"  - {item.description}" if item.description else "")
            for item in self.candidates
        )
        return "\n".join(lines)


def _score(request_name: frozenset[str], request_all: frozenset[str], name: str, description: str) -> tuple[float, str]:
    name_tokens = tokens(name)
    candidate_all = name_tokens | tokens(description)
    union = request_name | name_tokens
    name_overlap = len(request_name & name_tokens) / len(union) if union else 0.0
    description_overlap = len(request_all & candidate_all) / len(request_all) if request_all else 0.0
    score = _NAME_WEIGHT * name_overlap + (1 - _NAME_WEIGHT) * description_overlap
    shared = sorted(request_all & candidate_all)
    return score, ("shares " + ", ".join(shared)) if shared else "no shared words"


def suggest(
    registry: Registry,
    name: str,
    description: str = "",
    *,
    limit: int = DEFAULT_LIMIT,
    min_score: float = DEFAULT_MIN_SCORE,
) -> Suggestion:
    """Rank registry columns and tables against a proposed ``name`` and ``description``."""
    request_name = tokens(name)
    request_all = request_name | tokens(description)
    wanted = name.strip().lower()
    found: list[Candidate] = []
    entries = [("column", col.name, col.description) for col in registry.columns.values()]
    entries += [("table", table.name, table.description) for table in registry.tables.values()]
    for kind, entry, text in entries:
        if entry.lower() == wanted or entry.lower().rsplit(".", 1)[-1] == wanted:
            score, reason = 1.0, "exact name match"
        else:
            score, reason = _score(request_name, request_all, entry.rsplit(".", 1)[-1], text)
        if score >= LISTING_FLOOR:
            found.append(Candidate(kind, entry, round(score, 3), text, reason))
    found.sort(key=lambda item: (-item.score, item.name))
    shown = tuple(found[: max(limit, 0)])
    best = shown[0] if shown else None
    decision = "reuse" if best is not None and best.score >= min_score else "new"
    return Suggestion(name, decision, best.name if decision == "reuse" and best else None, shown)
