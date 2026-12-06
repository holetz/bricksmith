"""Description provenance: stamps, their parsing, and how they fall when the cited code changes."""

from __future__ import annotations

import subprocess
import textwrap
import tomllib
from typing import TYPE_CHECKING

import pytest

from bricksmith.registry import RegistryFormatError, coverage, parse_location, parse_registry

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.registry import Registry


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    """A repository holding ``src/orders.py`` with three lines; returns its root and the commit."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "orders.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path, _git(tmp_path, "rev-parse", "HEAD")


def _registry(verified: str = "", reviewed: str = "") -> Registry:
    stamps = ""
    if verified:
        stamps += f'verified_against = "{verified}"\n'
    if reviewed:
        stamps += f'reviewed = "{reviewed}"\n'
    text = textwrap.dedent(
        """
        version = 1
        [[columns]]
        name = "order_id"
        type = "bigint"
        description = "Order key."
        """
    )
    return parse_registry(tomllib.loads(text + stamps + 'sensitivity = "internal"\n'))


def test_location_parses_with_and_without_lines() -> None:
    assert parse_location("abc1234:src/a.py").path == "src/a.py"
    located = parse_location("abc1234:src/a.py:2-4")
    assert (located.commit, located.start, located.end) == ("abc1234", 2, 4)


@pytest.mark.parametrize(
    "text", ["nonsense", "xyz:src/a.py", "abc1234:/etc/passwd", "abc1234:../a.py", "abc1234:a.py:4-2"]
)
def test_malformed_location_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        parse_location(text)


def test_malformed_stamp_fails_at_load() -> None:
    with pytest.raises(RegistryFormatError, match="reviewed"):
        _registry(reviewed="yesterday")
    with pytest.raises(RegistryFormatError, match="verified_against"):
        _registry(verified="not-a-location")


def test_stamps_on_tables_and_table_columns_are_parsed() -> None:
    registry = parse_registry(
        tomllib.loads(
            textwrap.dedent(
                """
                version = 1
                [tables."main.sales.orders"]
                description = "Orders."
                reviewed = "2026-12-01"
                verified_against = "abc1234:src/orders.py"
                [tables."main.sales.orders".columns.order_id]
                type = "bigint"
                description = "Key."
                reviewed = "2026-12-02"
                """
            )
        )
    )
    table = registry.tables["main.sales.orders"]
    assert (table.reviewed, table.verified_against) == ("2026-12-01", "abc1234:src/orders.py")
    assert table.columns["order_id"]["reviewed"] == "2026-12-02"


def test_unchanged_code_keeps_the_verified_stamp(repo: tuple[Path, str]) -> None:
    root, commit = repo
    report = coverage(_registry(verified=f"{commit}:src/orders.py"), root)
    assert [e.state for e in report.entries] == ["verified"]


def test_changing_the_cited_code_drops_the_stamp(repo: tuple[Path, str]) -> None:
    root, commit = repo
    (root / "src" / "orders.py").write_text("a = 1\nb = 99\nc = 3\n", encoding="utf-8")
    report = coverage(_registry(verified=f"{commit}:src/orders.py"), root)
    assert [e.state for e in report.entries] == ["stale"]
    assert "changed since" in report.entries[0].detail


def test_only_the_cited_lines_count(repo: tuple[Path, str]) -> None:
    root, commit = repo
    (root / "src" / "orders.py").write_text("a = 1\nb = 2\nc = 99\n", encoding="utf-8")
    assert coverage(_registry(verified=f"{commit}:src/orders.py:1-2"), root).entries[0].state == "verified"
    assert coverage(_registry(verified=f"{commit}:src/orders.py:3-3"), root).entries[0].state == "stale"


def test_deleted_code_and_unknown_commit(repo: tuple[Path, str]) -> None:
    root, commit = repo
    assert coverage(_registry(verified="0000000:src/orders.py"), root).entries[0].state == "unverifiable"
    (root / "src" / "orders.py").unlink()
    assert coverage(_registry(verified=f"{commit}:src/orders.py"), root).entries[0].state == "stale"


def test_coverage_counts_each_state(repo: tuple[Path, str]) -> None:
    root, commit = repo
    assert coverage(_registry(reviewed="2026-12-01"), root).entries[0].state == "reviewed"
    assert coverage(_registry(), root).entries[0].state == "unstamped"
    data = coverage(_registry(verified=f"{commit}:src/orders.py"), root).to_dict()
    assert data["total"] == 1
    assert data["verified_percent"] == 100.0
