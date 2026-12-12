"""The append-only store: ordering, idempotence, refusal of damaged files, lookup and search offline."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.platformkb.model import Record, record_id
from bricksmith.platformkb.store import Store, month_of, search

if TYPE_CHECKING:
    from pathlib import Path


def make(guid: str, published: str, title: str = "T", **kwargs: object) -> Record:
    fields: dict[str, object] = {
        "id": record_id("docs", guid), "source": "docs", "title": title, "url": f"https://x.example/{guid}",
        "published": published, "categories": ("Product",), "stage": "unspecified", "runtime": None,
        "excerpt": "", "first_seen": "2026-12-09",
    }  # fmt: skip
    fields.update(kwargs)
    return Record(**fields)  # type: ignore[arg-type]


def test_records_are_filed_by_month_and_ordered_by_date_then_id(tmp_path: Path) -> None:
    store = Store(tmp_path)
    batch = [make("c", "2026-12-08"), make("a", "2026-11-30"), make("b", "2026-12-08"), make("d", "2026-12-01")]
    assert store.append(batch).new == 4
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.jsonl")) == [
        "records/2026/11.jsonl",
        "records/2026/12.jsonl",
    ]
    loaded = store.load()
    assert [r.sort_key for r in loaded] == sorted(r.sort_key for r in batch)
    december = (tmp_path / "records/2026/12.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(december) == 3
    assert all(line.startswith('{"categories"') for line in december)


def test_appending_the_same_batch_twice_changes_no_byte(tmp_path: Path) -> None:
    store = Store(tmp_path)
    batch = [make("a", "2026-12-08"), make("b", "2026-12-01")]
    store.append(batch)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.jsonl")}
    result = store.append(list(reversed(batch)))
    assert (result.new, result.known) == (0, 2)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*.jsonl")} == before


def test_a_known_record_is_never_rewritten(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.append([make("a", "2026-12-08", title="first")])
    result = store.append([make("a", "2026-12-08", title="renamed", first_seen="2027-01-01")])
    assert (result.new, result.known) == (0, 1)
    assert [r.title for r in store.load()] == ["first"]


def test_a_later_append_merges_into_the_month_in_order(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.append([make("b", "2026-12-08")])
    store.append([make("a", "2026-12-02"), make("z", "2026-12-08")])
    assert [r.published for r in store.load()] == ["2026-12-02", "2026-12-08", "2026-12-08"]
    assert not list(tmp_path.rglob("*.tmp"))


def test_an_empty_or_missing_store_loads_nothing(tmp_path: Path) -> None:
    assert Store(tmp_path / "absent").load() == []
    assert Store(tmp_path).append([]).new == 0
    assert not (tmp_path / "records").exists()


def test_a_damaged_line_is_refused_with_its_place(tmp_path: Path) -> None:
    path = tmp_path / "records" / "2026" / "12.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(ValidationError, match=r"records/2026/12\.jsonl:1"):
        Store(tmp_path).load()


def test_find_takes_an_id_or_a_unique_prefix(tmp_path: Path) -> None:
    store = Store(tmp_path)
    one = make("a", "2026-12-08")
    store.append([one, make("b", "2026-12-08")])
    assert store.find(one.id) == one
    assert store.find(one.id[:12]) == one
    with pytest.raises(ValidationError, match="names 0 records"):
        store.find("zzzz")
    with pytest.raises(ValidationError, match="names 0 records"):
        store.find("")


def test_search_matches_every_word_and_orders_newest_first() -> None:
    records = [
        make("a", "2026-12-01", title="Attributed cost table", excerpt="billing"),
        make("b", "2026-12-08", title="Attributed cost in Genie", stage="beta"),
        make("c", "2026-12-09", title="Runtime", runtime="19.0", categories=("Databricks Runtime",)),
    ]
    assert [r.published for r in search(records, "ATTRIBUTED cost")] == ["2026-12-08", "2026-12-01"]
    assert [r.published for r in search(records, "beta")] == ["2026-12-08"]
    assert [r.title for r in search(records, "19.0")] == ["Runtime"]
    assert search(records, "nothing here") == []
    with pytest.raises(ValidationError, match="at least one word"):
        search(records, "  ")


def test_month_of_is_the_publication_month() -> None:
    assert month_of(make("a", "2026-12-08")) == "2026-12"
