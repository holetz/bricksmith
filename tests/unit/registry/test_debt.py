"""The exemption debt report: what counts as an exemption, its age and expiry, per rule."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import tomllib
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.registry import RegistryFormatError, parse_preset, parse_registry
from bricksmith.registry.debt import (
    ceilings_at,
    collect_debt,
    load_ceilings,
    lowered_ceilings,
    over_ceiling,
    per_rule,
    raised_ceilings,
    rule_of,
    write_ceilings,
)

if TYPE_CHECKING:
    from pathlib import Path

TODAY = dt.date(2027, 1, 10)
PRESET = """
version = 1
[[exceptions]]
finding = "naming.case:column:*"
reason = "Legacy names."
expires = "2027-03-01"
since = "2026-12-01"
[[exceptions]]
finding = "naming.case:table:orders"
reason = "Renamed next quarter."
expires = "2027-01-01"
[[exceptions]]
finding = "registry.grain_missing:*"
reason = "Pending design."
expires = "2027-06-30"
since = "2026-10-01"
"""
REGISTRY = """
version = 1
[[overrides]]
table = "main.sales.orders"
column = "amount"
type = "double"
reason = "Upstream feed."
author = "data-team"
expires = "2027-02-01"
since = "2026-11-01"
"""


def _entries() -> tuple:
    registry = parse_registry(tomllib.loads(REGISTRY))
    preset = parse_preset(tomllib.loads(PRESET))
    return collect_debt(registry, preset, ["naming.case:column:Total", "registry.type_missing:x.y"], TODAY)


def test_rule_is_the_text_before_the_first_colon() -> None:
    assert rule_of("naming.case:column:*") == "naming.case"
    assert rule_of("*") == "*"


def test_every_kind_of_exemption_is_collected_in_a_stable_order() -> None:
    entries = _entries()
    assert [(e.kind, e.rule) for e in entries] == [
        ("exception", "naming.case"),
        ("baseline", "naming.case"),
        ("exception", "naming.case"),
        ("override", "override"),
        ("exception", "registry.grain_missing"),
        ("baseline", "registry.type_missing"),
    ]
    assert entries == _entries()


def test_age_and_days_left_follow_since_and_expires() -> None:
    column = next(e for e in _entries() if e.subject == "naming.case:column:*")
    assert (column.age_days, column.days_left, column.expired) == (40, 50, False)


def test_missing_since_leaves_age_unknown_and_baseline_has_no_expiry() -> None:
    entries = {e.subject: e for e in _entries()}
    assert entries["naming.case:table:orders"].age_days is None
    assert entries["naming.case:column:Total"].days_left is None
    assert not entries["naming.case:column:Total"].expired


def test_an_exemption_past_its_expiry_is_expired() -> None:
    table = next(e for e in _entries() if e.subject == "naming.case:table:orders")
    assert (table.days_left, table.expired) == (-9, True)


def test_per_rule_rows_count_age_and_nearest_expiry() -> None:
    rows = {r.rule: r for r in per_rule(_entries())}
    case = rows["naming.case"]
    assert (case.count, case.oldest_age_days, case.nearest_expiry, case.expired) == (3, 40, "2027-01-01", 1)
    assert rows["override"].oldest_age_days == 70
    assert rows["registry.type_missing"].nearest_expiry is None
    assert list(rows) == sorted(rows)


def test_since_must_be_an_iso_date() -> None:
    bad = PRESET.replace('since = "2026-12-01"', 'since = "last week"')
    with pytest.raises(RegistryFormatError, match="since"):
        parse_preset(tomllib.loads(bad))
    with pytest.raises(RegistryFormatError, match="since"):
        parse_registry(tomllib.loads(REGISTRY.replace('since = "2026-11-01"', 'since = "soon"')))


def test_exception_expires_must_be_an_iso_date() -> None:
    bad = PRESET.replace('expires = "2027-01-01"', 'expires = "next month"')
    with pytest.raises(RegistryFormatError, match=r"naming\.case:table:orders.*'next month' in 'expires'"):
        parse_preset(tomllib.loads(bad))


def _rows() -> tuple:
    return per_rule(_entries())


def test_debt_above_a_ceiling_is_reported_and_a_missing_ceiling_is_zero() -> None:
    assert over_ceiling(_rows(), {"naming.case": 3, "override": 1, "registry.grain_missing": 1}) == (
        "registry.type_missing",
    )
    assert over_ceiling(_rows(), {"naming.case": 2, "override": 1}) == (
        "naming.case",
        "registry.grain_missing",
        "registry.type_missing",
    )


def test_raised_ceilings_name_rules_above_the_previous_value() -> None:
    assert raised_ceilings({"a": 3, "b": 1, "c": 1}, {"a": 3, "b": 2}) == ("c",)
    assert raised_ceilings({"a": 4}, {"a": 3}) == ("a",)
    assert raised_ceilings({"a": 2}, {"a": 3}) == ()


def test_first_write_records_current_counts() -> None:
    written, refused = lowered_ceilings(_rows(), None)
    assert written == {"naming.case": 3, "override": 1, "registry.grain_missing": 1, "registry.type_missing": 1}
    assert refused == ()


def test_write_lowers_never_raises_and_drops_cleared_rules() -> None:
    existing = {"naming.case": 5, "override": 1, "gone": 2}
    written, refused = lowered_ceilings(_rows(), existing)
    assert refused == ("registry.grain_missing", "registry.type_missing")
    assert written == {"naming.case": 3, "override": 1}


def test_ceilings_round_trip_and_a_missing_file_means_none(tmp_path: Path) -> None:
    path = tmp_path / "ceilings.json"
    assert load_ceilings(path) == {}
    write_ceilings(path, {"b": 2, "a": 1})
    assert load_ceilings(path) == {"a": 1, "b": 2}
    assert path.read_text(encoding="utf-8").index('"a"') < path.read_text(encoding="utf-8").index('"b"')


@pytest.mark.parametrize("text", ["{", '{"version": 2, "ceilings": {}}', '{"version": 1, "ceilings": {"a": -1}}'])
def test_invalid_ceilings_files_fail(tmp_path: Path, text: str) -> None:
    path = tmp_path / "ceilings.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(RegistryFormatError, match="ceilings"):
        load_ceilings(path)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_ceilings_at_reads_a_ref_and_treats_a_missing_file_as_first_adoption(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "start")
    path = tmp_path / "registry" / "ceilings.json"
    path.parent.mkdir()
    assert ceilings_at("HEAD", path, tmp_path) == {}
    write_ceilings(path, {"naming.case": 3})
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "ceilings")
    write_ceilings(path, {"naming.case": 9})
    assert ceilings_at("HEAD", path, tmp_path) == {"naming.case": 3}
    assert raised_ceilings(load_ceilings(path), ceilings_at("HEAD", path, tmp_path)) == ("naming.case",)


def test_an_unknown_ref_fails(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    with pytest.raises(RegistryFormatError, match="nope"):
        ceilings_at("nope", tmp_path / "c.json", tmp_path)


def _project(work: Path) -> list[str]:
    (work / "columns.toml").write_text(REGISTRY, encoding="utf-8")
    (work / "naming.toml").write_text(PRESET, encoding="utf-8")
    (work / "baseline.json").write_text('{"version": 1, "findings": ["naming.case:column:Total"]}', encoding="utf-8")
    return [
        "registry",
        "debt",
        "--registry",
        str(work / "columns.toml"),
        "--preset",
        str(work / "naming.toml"),
        "--baseline",
        str(work / "baseline.json"),
        "--ceilings",
        str(work / "ceilings.json"),
        "--today",
        "2027-01-10",
    ]


def test_cli_reports_without_ceilings_and_does_not_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = _project(tmp_path)
    assert main([*args, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [r["rule"] for r in payload["rules"]] == ["naming.case", "override", "registry.grain_missing"]
    assert payload["rules"][0]["count"] == 3
    assert payload["ceilings_file"] is False
    assert main(args) == 0
    assert "no ceilings file" in capsys.readouterr().out


def test_cli_ratchet_writes_then_fails_when_debt_grows_or_a_ceiling_is_raised(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _project(tmp_path)
    assert main([*args, "--write-ceilings"]) == 0
    assert load_ceilings(tmp_path / "ceilings.json") == {"naming.case": 3, "override": 1, "registry.grain_missing": 1}
    assert main(args) == 0
    capsys.readouterr()
    (tmp_path / "baseline.json").write_text(
        '{"version": 1, "findings": ["naming.case:column:Total", "naming.case:column:Id"]}', encoding="utf-8"
    )
    assert main(args) == 4
    assert "over ceiling: naming.case" in capsys.readouterr().out
    assert main([*args, "--write-ceilings"]) == 4
    assert load_ceilings(tmp_path / "ceilings.json")["naming.case"] == 3
    assert "refused to raise the ceiling of naming.case" in capsys.readouterr().out


def test_cli_against_fails_when_a_ceiling_was_raised(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = _project(tmp_path)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    assert main([*args, "--write-ceilings"]) == 0
    _git(tmp_path, "add", "ceilings.json")
    _git(tmp_path, "commit", "-q", "-m", "ceilings")
    against = [*args, "--against", "HEAD", "--repo", str(tmp_path)]
    assert main(against) == 0
    write_ceilings(tmp_path / "ceilings.json", {"naming.case": 4, "override": 1, "registry.grain_missing": 1})
    capsys.readouterr()
    assert main(against) == 4
    assert "ceiling raised against HEAD: naming.case" in capsys.readouterr().out


def test_cli_against_fails_when_the_ceilings_file_was_deleted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _project(tmp_path)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    assert main([*args, "--write-ceilings"]) == 0
    _git(tmp_path, "add", "ceilings.json")
    _git(tmp_path, "commit", "-q", "-m", "ceilings")
    (tmp_path / "ceilings.json").unlink()
    (tmp_path / "baseline.json").write_text(
        '{"version": 1, "findings": ["naming.case:column:Total", "naming.case:column:Id"]}', encoding="utf-8"
    )
    capsys.readouterr()
    assert main([*args, "--against", "HEAD", "--repo", str(tmp_path), "--json"]) == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["raised"] == ["naming.case", "override", "registry.grain_missing"]
    assert payload["over_ceiling"] == ["naming.case"]
    assert next(row for row in payload["rules"] if row["rule"] == "naming.case")["ceiling"] == 3
    assert main(args) == 0


def test_cli_against_fails_when_an_empty_committed_ceilings_file_was_deleted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _project(tmp_path)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    write_ceilings(tmp_path / "ceilings.json", {})
    _git(tmp_path, "add", "ceilings.json")
    _git(tmp_path, "commit", "-q", "-m", "ceilings")
    against = [*args, "--against", "HEAD", "--repo", str(tmp_path), "--json"]
    capsys.readouterr()
    assert main(against) == 4
    present = json.loads(capsys.readouterr().out)
    assert present["over_ceiling"] == ["naming.case", "override", "registry.grain_missing"]
    (tmp_path / "ceilings.json").unlink()
    assert main(against) == 4
    deleted = json.loads(capsys.readouterr().out)
    assert deleted["over_ceiling"] == present["over_ceiling"]
    assert deleted["raised"] == []


def test_cli_against_a_ref_without_a_ceilings_file_still_only_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _project(tmp_path)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "start")
    capsys.readouterr()
    assert main([*args, "--against", "HEAD", "--repo", str(tmp_path)]) == 0


def test_cli_refuses_a_non_iso_exception_expires_as_a_validation_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _project(tmp_path)
    preset = (tmp_path / "naming.toml").read_text(encoding="utf-8")
    (tmp_path / "naming.toml").write_text(
        preset.replace('expires = "2027-01-01"', 'expires = "next month"'), encoding="utf-8"
    )
    capsys.readouterr()
    assert main(args) == 4
    err = capsys.readouterr().err
    assert "naming.case:table:orders" in err
    assert "next month" in err
