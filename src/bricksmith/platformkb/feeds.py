"""Read a release feed (RSS 2.0 or Atom) into records: a guarded fetch, a guarded parse, nothing written.

The network is touched only by :func:`fetch`, through :data:`bricksmith._http.OPENER` (which never follows a redirect),
over HTTPS, with a timeout and a size cap. :func:`read_file` reads a saved feed under the same cap. Both feed
:func:`parse_feed`, which refuses a document that declares a ``DOCTYPE`` or an entity before ``ElementTree`` sees it and
counts each unusable item as refused with its reason instead of failing the rest.
"""

from __future__ import annotations

import importlib.metadata
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import urlsplit

from bricksmith._http import OPENER, REDIRECT_CODES, redirect_note
from bricksmith.errors import ValidationError
from bricksmith.platformkb.model import Record, derive_runtime, derive_stage, make_excerpt, record_id

if TYPE_CHECKING:
    from bricksmith.platformkb.config import Source

TIMEOUT_SECONDS = 20
MAX_BYTES = 30 * 1024 * 1024
_ATOM = "{http://www.w3.org/2005/Atom}"
_DANGER = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)


class _Item(NamedTuple):
    guid: str
    title: str
    url: str
    published: str
    categories: list[str]
    body: str


@dataclass(frozen=True)
class Parsed:
    """The records of one feed and the reason of each item that could not be used."""

    records: list[Record] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        msg = "a platform feed must be read over https"
        raise ValidationError(msg)


def _agent() -> str:
    try:
        return f"bricksmith/{importlib.metadata.version('bricksmith')}"
    except importlib.metadata.PackageNotFoundError:
        return "bricksmith"


def fetch(source: Source) -> bytes:
    """Return the body of the source's feed: HTTPS only, no redirect, a 20-second timeout and a 30 MB cap."""
    url = source.url
    _check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": _agent()})  # noqa: S310 - the scheme is checked above
    host = urlsplit(url).hostname
    try:
        with OPENER.open(request, timeout=TIMEOUT_SECONDS) as reply:
            data: bytes = reply.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        detail = (
            redirect_note(error.code, error.headers.get("Location"))
            if error.code in REDIRECT_CODES
            else (f"HTTP {error.code}")
        )
        msg = f"feed at {host} refused: {detail}"
        raise ValidationError(msg) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        msg = f"feed at {host} could not be read: {type(error).__name__}"
        raise ValidationError(msg) from None
    _check_size(data)
    return data


def read_file(path: Path | str) -> bytes:
    """Return a saved feed, under the same size cap as a fetched one."""
    file = Path(path)
    if not file.is_file():
        msg = f"feed file {file} does not exist"
        raise ValidationError(msg)
    with file.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    _check_size(data)
    return data


def _check_size(data: bytes) -> None:
    if len(data) > MAX_BYTES:
        msg = f"feed is larger than {MAX_BYTES // (1024 * 1024)} MB"
        raise ValidationError(msg)


def _root(data: bytes) -> ET.Element:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data:
        msg = "feed is not UTF-8 text and is refused"
        raise ValidationError(msg)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        msg = "feed is not UTF-8 text and is refused"
        raise ValidationError(msg) from None
    if _DANGER.search(text):
        msg = "feed declares a DOCTYPE or an entity and is refused"
        raise ValidationError(msg)
    try:
        return ET.fromstring(data)  # noqa: S314 - DOCTYPE and entities were refused above
    except ET.ParseError as error:
        msg = f"feed is not well-formed XML: {error}"
        raise ValidationError(msg) from None


def _text(node: ET.Element, tag: str) -> str:
    child = node.find(tag)
    return "".join(child.itertext()).strip() if child is not None else ""


def _date(text: str) -> str:
    if not text:
        msg = "no publication date"
        raise ValueError(msg)
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        moment = datetime.fromisoformat(text)
    return (moment.astimezone(UTC) if moment.tzinfo else moment).date().isoformat()


def _record(source: str, item: _Item, today: str) -> Record:
    if not item.title:
        msg = "no title"
        raise ValueError(msg)
    if not item.guid:
        msg = "no guid or id"
        raise ValueError(msg)
    parts = urlsplit(item.url)
    if parts.scheme != "https" or not parts.hostname:
        msg = "link is not an https URL"
        raise ValueError(msg)
    seen = tuple(dict.fromkeys(category for category in item.categories if category))
    return Record(
        record_id(source, item.guid),
        source,
        item.title,
        item.url,
        _date(item.published),
        seen,
        derive_stage(item.title, seen),
        derive_runtime(item.title, seen),
        make_excerpt(item.body),
        today,
    )


def _rss_items(root: ET.Element, source: str, today: str) -> Parsed:
    parsed = Parsed()
    for index, item in enumerate(root.iter("item"), start=1):
        link = _text(item, "link")
        try:
            fields = _Item(
                _text(item, "guid") or link,
                _text(item, "title"),
                link,
                _text(item, "pubDate"),
                ["".join(c.itertext()).strip() for c in item.findall("category")],
                _text(item, "description"),
            )
            parsed.records.append(_record(source, fields, today))
        except ValueError as error:
            parsed.refused.append(f"item {index}: {error}")
    return parsed


def _atom_link(entry: ET.Element) -> str:
    links = entry.findall(f"{_ATOM}link")
    for link in links:
        if link.get("rel", "alternate") == "alternate" and link.get("href"):
            return str(link.get("href"))
    return str(links[0].get("href", "")) if links else ""


def _atom_entries(root: ET.Element, source: str, today: str) -> Parsed:
    parsed = Parsed()
    for index, entry in enumerate(root.iter(f"{_ATOM}entry"), start=1):
        try:
            fields = _Item(
                _text(entry, f"{_ATOM}id"),
                _text(entry, f"{_ATOM}title"),
                _atom_link(entry),
                _text(entry, f"{_ATOM}published") or _text(entry, f"{_ATOM}updated"),
                [c.get("term", "") for c in entry.findall(f"{_ATOM}category")],
                _text(entry, f"{_ATOM}summary") or _text(entry, f"{_ATOM}content"),
            )
            parsed.records.append(_record(source, fields, today))
        except ValueError as error:
            parsed.refused.append(f"entry {index}: {error}")
    return parsed


def parse_feed(source: str, kind: str, data: bytes, today: str) -> Parsed:
    """Return the records of an RSS or Atom document; ``today`` stamps ``first_seen``."""
    root = _root(data)
    if kind == "atom":
        if root.tag != f"{_ATOM}feed":
            msg = f"source {source!r} is declared atom but the document root is {root.tag}"
            raise ValidationError(msg)
        return _atom_entries(root, source, today)
    if root.tag != "rss":
        msg = f"source {source!r} is declared rss but the document root is {root.tag}"
        raise ValidationError(msg)
    return _rss_items(root, source, today)
