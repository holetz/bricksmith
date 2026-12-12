"""The record of one platform change and the derivations that read its release stage and runtime version.

A record keeps the title, the link, the dates, the categories and a short excerpt of a release-note entry, never its
full body. Records are append-only: an entry is identified by its source and its feed ``guid``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

STAGES = ("ga", "beta", "public-preview", "private-preview", "coming", "unspecified")
EXCERPT_LIMIT = 300

_COMING_CATEGORY = "whatscoming"
_RUNTIME_CATEGORY = "databricks runtime"
_PREVIEW = re.compile(r"\((public|private) preview\)|\b(public|private) preview\b", re.IGNORECASE)
_BETA = re.compile(r"\(beta\)|\bis (?:now )?in beta\b|\bbeta\b", re.IGNORECASE)
_GA = re.compile(
    r"\b(?:is|are) (?:now )?(?:generally available|ga)\b|\(generally available\)|\bgenerally available\b",
    re.IGNORECASE,
)
_RUNTIME = re.compile(r"\b(?:Databricks Runtime|DBR)\s+(\d+(?:\.\d+)*(?:\s?LTS)?)", re.IGNORECASE)
_TAGS = re.compile(r"<[^>]*>")
_SPACES = re.compile(r"\s+")


def record_id(source: str, guid: str) -> str:
    """Return the stable id of an entry: the first 16 hex digits of the SHA-256 of its source and guid."""
    return hashlib.sha256(f"{source}\n{guid}".encode()).hexdigest()[:16]


def derive_stage(title: str, categories: tuple[str, ...] | list[str]) -> str:
    """Return the release stage the title and categories state, ``unspecified`` when they state none."""
    if any(category.strip().lower() == _COMING_CATEGORY for category in categories):
        return "coming"
    preview = _PREVIEW.search(title)
    if preview:
        return "public-preview" if (preview.group(1) or preview.group(2)).lower() == "public" else "private-preview"
    if _BETA.search(title):
        return "beta"
    if _GA.search(title):
        return "ga"
    return "unspecified"


def derive_runtime(title: str, categories: tuple[str, ...] | list[str]) -> str | None:
    """Return the Databricks Runtime version a Runtime entry names, ``None`` for any other entry."""
    if not any(category.strip().lower() == _RUNTIME_CATEGORY for category in categories):
        return None
    found = _RUNTIME.search(title)
    return _SPACES.sub(" ", found.group(1)).strip() if found else None


def make_excerpt(text: str, limit: int = EXCERPT_LIMIT) -> str:
    """Return ``text`` with markup removed and whitespace collapsed, cut to ``limit`` characters."""
    plain = _SPACES.sub(" ", _TAGS.sub(" ", text)).strip()
    return plain if len(plain) <= limit else plain[: limit - 1].rstrip() + "…"


@dataclass(frozen=True)
class Record:
    """One normalized platform change."""

    id: str
    source: str
    title: str
    url: str
    published: str
    categories: tuple[str, ...]
    stage: str
    runtime: str | None
    excerpt: str
    first_seen: str

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form: plain values, ready to be written with sorted keys."""
        return {
            "categories": list(self.categories),
            "excerpt": self.excerpt,
            "first_seen": self.first_seen,
            "id": self.id,
            "published": self.published,
            "runtime": self.runtime,
            "source": self.source,
            "stage": self.stage,
            "title": self.title,
            "url": self.url,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Record:
        """Rebuild a record from :meth:`to_dict`."""
        runtime = data.get("runtime")
        return cls(
            str(data["id"]),
            str(data["source"]),
            str(data["title"]),
            str(data["url"]),
            str(data["published"]),
            tuple(str(category) for category in data.get("categories", [])),
            str(data["stage"]),
            None if runtime is None else str(runtime),
            str(data.get("excerpt", "")),
            str(data["first_seen"]),
        )

    @property
    def sort_key(self) -> tuple[str, str]:
        """Return the order records are stored in: publication date, then id."""
        return (self.published, self.id)
