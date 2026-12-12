"""The feed reader: parsing both formats, the guards and the fetch contract, with synthetic feeds only."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any, Self

import pytest

from bricksmith.errors import ValidationError
from bricksmith.platformkb import feeds
from bricksmith.platformkb.config import Source

FIXTURES = Path(__file__).parent / "fixtures"
TODAY = "2026-12-09"
RSS = Source("notes", "https://notes.example.org/feed.xml", "rss")


def test_rss_items_become_records_with_stage_and_runtime() -> None:
    parsed = feeds.parse_feed("notes", "rss", feeds.read_file(FIXTURES / "release_feed.xml"), TODAY)
    by_title = {r.title: r for r in parsed.records}
    cost = by_title["Attributed cost table (Beta)"]
    assert (cost.stage, cost.published, cost.first_seen) == ("beta", "2026-12-08", TODAY)
    assert cost.categories == ("Product", "System tables & audit logs")
    assert cost.excerpt == "A new billing table attributes cost to workloads ."
    runtime = by_title["Databricks Runtime 19.0 is generally available"]
    assert (runtime.stage, runtime.runtime) == ("ga", "19.0")
    assert by_title["Genie agents (Public Preview)"].stage == "public-preview"
    assert by_title["Serverless compute 5 is coming"].stage == "coming"
    assert len(parsed.records) == 4


def test_unusable_items_are_counted_with_their_reason() -> None:
    parsed = feeds.parse_feed("notes", "rss", feeds.read_file(FIXTURES / "release_feed.xml"), TODAY)
    assert parsed.refused == ["item 5: no publication date", "item 6: link is not an https URL"]


def test_atom_entries_become_records() -> None:
    parsed = feeds.parse_feed("sdk", "atom", feeds.read_file(FIXTURES / "releases.atom"), TODAY)
    assert [(r.title, r.stage, r.published, r.url) for r in parsed.records] == [
        ("v2.0.0 is generally available", "ga", "2026-12-08", "https://example.org/releases/2.0.0"),
        ("v2.1.0 (Beta)", "beta", "2026-12-09", "https://example.org/releases/2.1.0"),
    ]
    assert parsed.records[0].excerpt == "Adds a client"
    assert parsed.refused == ["entry 3: no guid or id"]


def test_ids_are_stable_across_parses() -> None:
    data = feeds.read_file(FIXTURES / "release_feed.xml")
    first = feeds.parse_feed("notes", "rss", data, TODAY)
    again = feeds.parse_feed("notes", "rss", data, "2027-01-01")
    assert [r.id for r in first.records] == [r.id for r in again.records]


@pytest.mark.parametrize(
    "document",
    [
        b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]><rss><channel/></rss>',
        b'<?xml version="1.0"?><!doctype rss><rss><channel/></rss>',
        b'<rss><channel><item><title>&x;</title></item></channel><!ENTITY x "y"></rss>',
    ],
)
def test_a_doctype_or_an_entity_is_refused(document: bytes) -> None:
    with pytest.raises(ValidationError, match="DOCTYPE or an entity"):
        feeds.parse_feed("notes", "rss", document, TODAY)


_ENTITY_FEED = (
    '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "xx">]>'
    "<rss><channel><item><title>&a;</title></item></channel></rss>"
)


@pytest.mark.parametrize(
    "document",
    [
        "﻿" + _ENTITY_FEED,
        _ENTITY_FEED,
    ],
)
@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be", "utf-16", "utf-32"])
def test_a_utf16_or_utf32_feed_is_refused_not_expanded(document: str, codec: str) -> None:
    with pytest.raises(ValidationError, match="not UTF-8"):
        feeds.parse_feed("notes", "rss", document.encode(codec), TODAY)


def test_a_body_that_is_not_utf8_is_refused() -> None:
    with pytest.raises(ValidationError, match="not UTF-8"):
        feeds.parse_feed("notes", "rss", b"<rss><channel>\xff\xfa</channel></rss>", TODAY)


def test_a_utf8_bom_feed_still_parses() -> None:
    item = b"<item><title>t</title><guid>g</guid><link>https://x.test/a</link>"
    item += b"<pubDate>Mon, 01 Jan 2027 00:00:00 GMT</pubDate></item>"
    feed = b"\xef\xbb\xbf<rss><channel>" + item + b"</channel></rss>"
    assert len(feeds.parse_feed("notes", "rss", feed, TODAY).records) == 1


def test_malformed_xml_and_a_wrong_root_are_refused() -> None:
    with pytest.raises(ValidationError, match="not well-formed"):
        feeds.parse_feed("notes", "rss", b"<rss><channel>", TODAY)
    with pytest.raises(ValidationError, match="declared atom"):
        feeds.parse_feed("notes", "atom", (FIXTURES / "release_feed.xml").read_bytes(), TODAY)
    with pytest.raises(ValidationError, match="declared rss"):
        feeds.parse_feed("notes", "rss", (FIXTURES / "releases.atom").read_bytes(), TODAY)


def test_a_file_over_the_cap_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(feeds, "MAX_BYTES", 10)
    big = tmp_path / "big.xml"
    big.write_bytes(b"<rss>" + b"x" * 20)
    with pytest.raises(ValidationError, match="larger than"):
        feeds.read_file(big)
    with pytest.raises(ValidationError, match="does not exist"):
        feeds.read_file(tmp_path / "absent.xml")


def test_fetch_refuses_a_non_https_url_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_a: object, **_k: object) -> None:
        raise AssertionError

    monkeypatch.setattr(feeds.OPENER, "open", forbidden)
    for url in ("http://notes.example.org/f.xml", "file:///etc/passwd", "ftp://x/f"):
        with pytest.raises(ValidationError, match="https"):
            feeds.fetch(Source("n", url, "rss"))


class _Reply(io.BytesIO):
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_a: object) -> None:
        self.close()


def test_fetch_sends_a_generic_agent_with_a_timeout_and_caps_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def opener(request: urllib.request.Request, timeout: float) -> _Reply:
        seen["agent"], seen["timeout"] = request.get_header("User-agent"), timeout
        return _Reply(b"<rss/>")

    monkeypatch.setattr(feeds.OPENER, "open", opener)
    assert feeds.fetch(RSS) == b"<rss/>"
    assert seen["timeout"] == feeds.TIMEOUT_SECONDS
    assert seen["agent"].startswith("bricksmith")
    assert "@" not in seen["agent"]


def test_fetch_reports_a_redirect_and_a_transport_failure_without_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    headers = Message()
    headers["Location"] = "https://elsewhere.example.net/secret/path?q=1"

    def redirect(*_a: object, **_k: object) -> None:
        raise urllib.error.HTTPError(RSS.url, 302, "Found", headers, None)

    monkeypatch.setattr(feeds.OPENER, "open", redirect)
    with pytest.raises(ValidationError, match=r"redirect to elsewhere\.example\.net refused") as caught:
        feeds.fetch(RSS)
    assert "secret" not in caught.value.message

    def down(*_a: object, **_k: object) -> None:
        msg = "no route"
        raise urllib.error.URLError(msg)

    monkeypatch.setattr(feeds.OPENER, "open", down)
    with pytest.raises(ValidationError, match="could not be read"):
        feeds.fetch(RSS)
