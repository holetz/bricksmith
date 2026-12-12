"""Versioned report artifacts: manifest, sha256, pointer file, never overwritten, identical bytes reused."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import UsageError
from bricksmith.powerbi import artifacts

if TYPE_CHECKING:
    from pathlib import Path

FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def report(tmp_path: Path, content: bytes, name: str = "orders.pbix") -> Path:
    source = tmp_path / "src" / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(content)
    return source


def test_first_store_writes_version_one_with_manifest_and_pointer(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    stored, reused = artifacts.store(root, "orders", report(tmp_path, b"first"), now=lambda: FIXED)
    assert not reused
    assert stored.version == 1
    assert (root / "orders" / "v1" / "orders.pbix").read_bytes() == b"first"
    manifest = json.loads((root / "orders" / "v1" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {
        "name": "orders",
        "version": 1,
        "file": "orders.pbix",
        "size": 5,
        "sha256": hashlib.sha256(b"first").hexdigest(),
        "created": "2026-01-02T03:04:05+00:00",
        "source": str(tmp_path / "src" / "orders.pbix"),
    }
    assert (root / "orders" / "LATEST").read_text(encoding="utf-8") == "v1\n"
    assert artifacts.latest(root, "orders") == stored


def test_new_bytes_add_a_version_and_old_versions_stay_untouched(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    artifacts.store(root, "orders", report(tmp_path, b"first"))
    second, reused = artifacts.store(root, "orders", report(tmp_path, b"second"))
    assert (second.version, reused) == (2, False)
    assert (root / "orders" / "v1" / "orders.pbix").read_bytes() == b"first"
    assert (root / "orders" / "LATEST").read_text(encoding="utf-8") == "v2\n"
    assert [a.version for a in artifacts.versions(root, "orders")] == [1, 2]
    assert [a.sha256 for a in artifacts.versions(root, "orders")] == [
        hashlib.sha256(b"first").hexdigest(),
        hashlib.sha256(b"second").hexdigest(),
    ]


def test_identical_bytes_reuse_the_latest_version(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    first, _ = artifacts.store(root, "orders", report(tmp_path, b"same"))
    again, reused = artifacts.store(root, "orders", report(tmp_path, b"same"))
    assert reused
    assert again == first
    assert artifacts.next_version(root, "orders", report(tmp_path, b"same")) == (1, True)
    assert artifacts.next_version(root, "orders", report(tmp_path, b"other")) == (2, False)
    assert [a.version for a in artifacts.versions(root, "orders")] == [1]


def test_an_existing_version_directory_is_never_overwritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "artifacts"
    artifacts.store(root, "orders", report(tmp_path, b"first"))
    (root / "orders" / "v2").mkdir()
    (root / "orders" / "v2" / "keep.txt").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(artifacts, "next_version", lambda *_: (2, False))
    with pytest.raises(UsageError, match="never overwritten"):
        artifacts.store(root, "orders", report(tmp_path, b"second"))
    assert (root / "orders" / "v2" / "keep.txt").read_text(encoding="utf-8") == "mine"
    assert (root / "orders" / "LATEST").read_text(encoding="utf-8") == "v1\n"


def test_nothing_stored_reads_as_none_and_version_one(tmp_path: Path) -> None:
    assert artifacts.latest(tmp_path, "orders") is None
    assert artifacts.versions(tmp_path, "orders") == []
    assert artifacts.next_version(tmp_path, "orders", report(tmp_path, b"x")) == (1, False)


@pytest.mark.parametrize("name", ["../escape", "a/b", "", ".hidden"])
def test_names_that_could_leave_the_root_are_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(UsageError, match="artifact name"):
        artifacts.store(tmp_path, name, report(tmp_path, b"x"))


def test_a_missing_source_or_a_broken_pointer_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="not a file"):
        artifacts.store(tmp_path, "orders", tmp_path / "absent.pbix")
    (tmp_path / "orders").mkdir()
    (tmp_path / "orders" / "LATEST").write_text("latest\n", encoding="utf-8")
    with pytest.raises(UsageError, match="does not name a version"):
        artifacts.latest(tmp_path, "orders")


@pytest.mark.parametrize("reserved", ["manifest.json", "LATEST"])
def test_a_source_named_after_the_stores_own_files_is_refused(tmp_path: Path, reserved: str) -> None:
    root = tmp_path / "artifacts"
    with pytest.raises(UsageError, match="collides"):
        artifacts.store(root, "orders", report(tmp_path, b"payload", name=reserved), now=lambda: FIXED)
    assert not (root / "orders").exists()
    stored, _ = artifacts.store(root, "orders", report(tmp_path, b"payload"), now=lambda: FIXED)
    assert stored.version == 1
