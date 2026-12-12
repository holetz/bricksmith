"""The ``platform`` command group over synthetic feeds; the network is never reached."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.platformkb import cli as platform_cli
from bricksmith.platformkb import feeds
from bricksmith.platformkb.model import Record
from bricksmith.platformkb.store import Store

if TYPE_CHECKING:
    from bricksmith.platformkb.config import Source

FIXTURES = Path(__file__).parent / "fixtures"
RSS = str(FIXTURES / "release_feed.xml")
ATOM = str(FIXTURES / "releases.atom")
TODAY = ["--today", "2026-12-09"]


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_a: object, **_k: object) -> None:
        msg = "the network was used"
        raise AssertionError(msg)

    monkeypatch.setattr(platform_cli, "fetcher", forbidden)
    monkeypatch.setattr(feeds.OPENER, "open", forbidden)


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


def sync_rss(capsys: pytest.CaptureFixture[str], project: Path) -> None:
    code, _, _ = run(
        capsys, "platform", "sync", "--project", str(project), "--from-file", RSS, "--source", "notes", *TODAY
    )
    assert code == 0


def files(project: Path) -> dict[str, bytes]:
    return {
        p.relative_to(project).as_posix(): p.read_bytes()
        for p in sorted((project / "platform").rglob("*"))
        if p.is_file()
    }


def test_sync_from_file_writes_records_and_is_idempotent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(
        capsys,
        "platform",
        "sync",
        "--project",
        str(tmp_path),
        "--from-file",
        RSS,
        "--source",
        "notes",
        "--json",
        *TODAY,
    )
    assert code == 0
    report = json.loads(out)["sources"][0]
    assert (report["new"], report["known"], len(report["refused"])) == (4, 0, 2)
    before = files(tmp_path)
    assert sorted(before) == ["platform/records/2026/12.jsonl"]
    lines = before["platform/records/2026/12.jsonl"].decode().splitlines()
    dates = [json.loads(line)["published"] for line in lines]
    assert dates == sorted(dates)
    code, out, _ = run(
        capsys, "platform", "sync", "--project", str(tmp_path), "--from-file", RSS, "--source", "notes", "--json"
    )
    assert (json.loads(out)["sources"][0]["new"], json.loads(out)["sources"][0]["known"]) == (0, 4)
    assert files(tmp_path) == before


def test_sync_reads_an_atom_file_and_a_declared_source_kind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(
        capsys, "platform", "sync", "--project", str(tmp_path), "--from-file", ATOM, "--kind", "atom", *TODAY
    )
    assert code == 0
    assert "file: 2 new, 0 known, 1 refused" in out


@pytest.mark.parametrize(
    "document",
    [
        b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]><rss><channel/></rss>',
        b"<rss>" + b"x" * 50,
    ],
)
def test_a_refused_feed_exits_4_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, document: bytes
) -> None:
    monkeypatch.setattr(feeds, "MAX_BYTES", 40)
    bad = tmp_path / "bad.xml"
    bad.write_bytes(document)
    code, _, err = run(capsys, "platform", "sync", "--project", str(tmp_path), "--from-file", str(bad), "--json")
    assert code == 4
    assert json.loads(err)["error"]["code"] == "validation_error"
    assert not (tmp_path / "platform").exists()


def test_a_declared_source_is_fetched_and_an_unknown_one_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[[platform.sources]]\nname = "notes"\nurl = "https://notes.example.org/feed.xml"\n', encoding="utf-8"
    )
    asked: list[str] = []

    def fake(source: Source) -> bytes:
        asked.append(source.url)
        return Path(RSS).read_bytes()

    monkeypatch.setattr(platform_cli, "fetcher", fake)
    code, out, _ = run(capsys, "platform", "sync", "--project", str(tmp_path), *TODAY)
    assert code == 0
    assert asked == ["https://notes.example.org/feed.xml"]
    assert "notes: 4 new" in out
    code, _, _ = run(capsys, "platform", "sync", "--project", str(tmp_path), "--source", "other")
    assert code == 4
    code, _, _ = run(capsys, "platform", "sync", "--project", str(tmp_path), "--kind", "atom")
    assert code == 2


def test_list_filters_and_orders_newest_first(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sync_rss(capsys, tmp_path)
    _, out, _ = run(capsys, "platform", "list", "--project", str(tmp_path), "--json")
    records = json.loads(out)["records"]
    assert [r["published"] for r in records] == ["2026-12-08", "2026-12-07", "2026-12-06", "2026-12-05"]
    _, out, _ = run(capsys, "platform", "list", "--project", str(tmp_path), "--stage", "ga", "--json")
    assert [r["runtime"] for r in json.loads(out)["records"]] == ["19.0"]
    _, out, _ = run(capsys, "platform", "list", "--project", str(tmp_path), "--month", "2026-11", "--json")
    assert json.loads(out)["count"] == 0
    _, out, _ = run(capsys, "platform", "list", "--project", str(tmp_path), "--limit", "1")
    assert "1 of 4 records" in out


def test_search_runs_offline_and_returns_the_matching_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sync_rss(capsys, tmp_path)
    code, out, _ = run(capsys, "platform", "search", "attributed cost", "--project", str(tmp_path), "--json")
    assert code == 0
    data = json.loads(out)
    assert [r["title"] for r in data["records"]] == ["Attributed cost table (Beta)"]
    code, _, err = run(capsys, "platform", "search", " ", "--project", str(tmp_path))
    assert code == 4
    assert "at least one word" in err


def test_show_prints_one_record_by_prefix(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sync_rss(capsys, tmp_path)
    _, out, _ = run(capsys, "platform", "list", "--project", str(tmp_path), "--json")
    identifier = json.loads(out)["records"][0]["id"]
    code, out, _ = run(capsys, "platform", "show", identifier[:8], "--project", str(tmp_path))
    assert code == 0
    assert "stage:      beta" in out
    assert "https://notes.example.org/2026/attributed-cost" in out
    code, _, _ = run(capsys, "platform", "show", "nope", "--project", str(tmp_path))
    assert code == 4


def test_render_writes_digests_and_the_config_file_sets_the_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "docs" / "platform"
    folder.mkdir(parents=True)
    (folder / "platform.toml").write_text('[platform]\ndir = "."\n', encoding="utf-8")
    config = str(folder / "platform.toml")
    code, _, _ = run(capsys, "platform", "sync", "--config", config, "--from-file", RSS, "--source", "notes", *TODAY)
    assert code == 0
    code, out, _ = run(capsys, "platform", "render", "--config", config, "--frontmatter", "--json")
    assert code == 0
    assert json.loads(out)["written"] == ["digest/2026-12.md", "digest/index.md", "index.md"]
    assert (folder / "digest" / "2026-12.md").read_text(encoding="utf-8").startswith("---\ntype: project")
    first = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    run(capsys, "platform", "render", "--config", config, "--frontmatter")
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == first
    code, _, _ = run(capsys, "platform", "list", "--config", str(tmp_path / "absent.toml"))
    assert code == 3


def _store(project: Path, *entries: tuple[str, str, str, str]) -> None:
    Store(project / "platform").append(
        Record(rid, "notes", title, f"https://example.org/{rid}", published, (), stage, None, "", "2026-12-09")
        for rid, title, stage, published in entries
    )


IMPACT = ["--today", "2026-12-09"]


def test_surface_lists_the_library_items_and_the_project_runtimes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[bundle.clusters.etl]\nspark_version = "15.4.x-scala2.12"\nnode_type_id = "m5.xlarge"\n', encoding="utf-8"
    )
    code, out, _ = run(capsys, "platform", "surface", "--project", str(tmp_path), "--json")
    ids = [item["id"] for item in json.loads(out)["items"]]
    assert code == 0
    assert "system.billing.attributed_cost" in ids
    assert "runtime:15.4" in ids


def test_impact_exits_4_on_an_untriaged_high_finding_and_0_after_ack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _store(tmp_path, ("aaaa1111", "system.billing.attributed_cost will be removed", "unspecified", "2026-12-08"))
    code, out, _ = run(capsys, "platform", "impact", "--project", str(tmp_path), *IMPACT, "--json")
    assert code == 4
    assert json.loads(out)["blocking"] == 1
    code, out, err = run(capsys, "platform", "impact", "--project", str(tmp_path), *IMPACT, "--ack", "aaaa")
    assert code == 2
    assert "--note" in err
    code, out, _ = run(
        capsys, "platform", "impact", "--project", str(tmp_path), *IMPACT, "--ack", "aaaa", "--note", "seen", "--json"
    )
    payload = json.loads(out)
    assert (code, payload["blocking"], len(payload["triaged"])) == (0, 0, 1)
    line = json.loads((tmp_path / "platform" / "triage.jsonl").read_text(encoding="utf-8"))
    assert (line["record"], line["decision"], line["note"], line["date"]) == ("aaaa1111", "ack", "seen", "2026-12-09")


def test_impact_window_and_backlog_ack(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _store(tmp_path, ("bbbb2222", "system.billing.attributed_cost end of support", "unspecified", "2026-06-01"))
    code, out, _ = run(capsys, "platform", "impact", "--project", str(tmp_path), *IMPACT, "--json")
    assert (code, json.loads(out)["findings"]) == (0, [])
    code, out, _ = run(capsys, "platform", "impact", "--project", str(tmp_path), *IMPACT, "--since", "2026-01-01")
    assert code == 4
    assert "PK001" in out
    code, _, _ = run(
        capsys, "platform", "impact", "--project", str(tmp_path), *IMPACT, "--since", "2026-01-01",
        "--ack-all-before", "2026-12-01",
    )  # fmt: skip
    assert code == 0
    assert "backlog acknowledged before 2026-12-01" in (tmp_path / "platform" / "triage.jsonl").read_text(
        encoding="utf-8"
    )


def test_ack_of_a_record_without_findings_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _store(tmp_path, ("cccc3333", "An unrelated feature", "ga", "2026-12-08"))
    code, _, err = run(
        capsys, "platform", "impact", "--project", str(tmp_path), *IMPACT, "--ack", "cccc", "--note", "x"
    )
    assert code == 4
    assert "no finding" in err
