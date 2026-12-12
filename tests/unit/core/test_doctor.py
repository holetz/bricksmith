"""Doctor checks driven by in-memory probes: stable codes, instructions, nothing installed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.doctor import (
    CODES,
    FAILED,
    OK,
    SKIPPED,
    Probes,
    _installed_version,
    _requirements,
    run_doctor,
)

if TYPE_CHECKING:
    import pytest


def _probes(tmp_path: Path, **over: object) -> Probes:
    calls: list[list[str]] = []
    base = Probes(
        python=(3, 12),
        which=lambda name: f"/bin/{name}",
        in_virtualenv=lambda: True,
        environ={},
        run=lambda argv, _cwd: (calls.append(argv), 0)[1],
        editable_target=lambda: str(tmp_path),
        requirements=list,
    )
    for key, value in over.items():
        setattr(base, key, value)
    base.calls = calls  # type: ignore[attr-defined]
    return base


def _by_code(tmp_path: Path, probes: Probes, **kwargs: object) -> dict[str, object]:
    report = run_doctor(tmp_path, probes=probes, **kwargs)  # type: ignore[arg-type]
    return {f.code: f for f in report.findings}


def test_healthy_project_has_no_failure(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    report = run_doctor(tmp_path, probes=_probes(tmp_path))
    assert not report.failed
    assert {f.code for f in report.findings} == set(CODES)


def test_each_failure_has_code_and_instruction(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    probes = _probes(
        tmp_path,
        python=(3, 9),
        which=lambda name: "/bin/uv" if name == "uv" else None,
        in_virtualenv=lambda: False,
        run=lambda *_: 1,
        editable_target=lambda: "/elsewhere/tree",
    )
    found = _by_code(tmp_path, probes)
    for code in ("DR001", "DR003", "DR004", "DR006", "DR007"):
        finding = found[code]
        assert finding.status == FAILED  # type: ignore[attr-defined]
        assert finding.instruction  # type: ignore[attr-defined]
    assert found["DR002"].status == OK  # type: ignore[attr-defined]


def test_missing_package_manager_skips_lock_and_nothing_runs(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    probes = _probes(tmp_path, which=lambda _name: None)
    found = _by_code(tmp_path, probes)
    assert found["DR002"].status == FAILED  # type: ignore[attr-defined]
    assert found["DR007"].status == SKIPPED  # type: ignore[attr-defined]
    assert probes.calls == []  # type: ignore[attr-defined]


def test_lock_check_only_compares(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    probes = _probes(tmp_path)
    run_doctor(tmp_path, probes=probes)
    assert probes.calls == [["uv", "lock", "--check"]]  # type: ignore[attr-defined]


def test_non_editable_install_is_skipped(tmp_path: Path) -> None:
    found = _by_code(tmp_path, _probes(tmp_path, editable_target=lambda: False))
    assert found["DR006"].status == SKIPPED  # type: ignore[attr-defined]


def test_profile_authentication(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    cfg.write_text("[free]\nhost = https://example.invalid\n", encoding="utf-8")
    ok = _by_code(tmp_path, _probes(tmp_path, environ={"DATABRICKS_CONFIG_FILE": str(cfg)}), profile="free")
    assert ok["DR005"].status == OK  # type: ignore[attr-defined]
    missing = _by_code(tmp_path, _probes(tmp_path, environ={"DATABRICKS_CONFIG_FILE": str(cfg)}), profile="other")
    assert missing["DR005"].status == FAILED  # type: ignore[attr-defined]
    clash = _by_code(
        tmp_path,
        _probes(tmp_path, environ={"DATABRICKS_CONFIG_FILE": str(cfg), "DATABRICKS_TOKEN": "x"}),
        profile="free",
    )
    assert clash["DR005"].status == FAILED  # type: ignore[attr-defined]
    assert "x" not in clash["DR005"].detail.replace("exported", "")  # type: ignore[attr-defined]
    assert _by_code(tmp_path, _probes(tmp_path))["DR005"].status == SKIPPED  # type: ignore[attr-defined]


def test_exported_config_profile_conflict_fails_authentication(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    cfg.write_text("[a]\nhost = https://example.invalid\n", encoding="utf-8")
    base = {"DATABRICKS_CONFIG_FILE": str(cfg)}
    clash = _by_code(tmp_path, _probes(tmp_path, environ={**base, "DATABRICKS_CONFIG_PROFILE": "b"}), profile="a")
    assert clash["DR005"].status == FAILED  # type: ignore[attr-defined]
    assert "DATABRICKS_CONFIG_PROFILE" in clash["DR005"].detail  # type: ignore[attr-defined]
    same = _by_code(tmp_path, _probes(tmp_path, environ={**base, "DATABRICKS_CONFIG_PROFILE": "a"}), profile="a")
    assert same["DR005"].status == OK  # type: ignore[attr-defined]


def test_env_file_unknown_and_retired_keys(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "BRICKSMITH_ENVIRONMENT=free\nBRICKSMITH_FREE_PROFILEE=x\nBRICKSMITH_FREE_PROFILE=ok\nOTHER=1\n",
        encoding="utf-8",
    )
    finding = _by_code(tmp_path, _probes(tmp_path))["DR008"]
    assert finding.status == FAILED  # type: ignore[attr-defined]
    assert "BRICKSMITH_ENVIRONMENT is retired; use BRICKSMITH_TEST_ENV" in finding.detail  # type: ignore[attr-defined]
    assert "BRICKSMITH_FREE_PROFILEE is not a known key; did you mean BRICKSMITH_FREE_PROFILE?" in finding.detail  # type: ignore[attr-defined]
    assert "OTHER" not in finding.detail  # type: ignore[attr-defined]
    env.write_text("BRICKSMITH_FREE_PROFILE=ok\nBRICKSMITH_TEST_ENV=free\nBRICKSMITH_LAB_CATALOG=c\n", encoding="utf-8")
    assert _by_code(tmp_path, _probes(tmp_path))["DR008"].status == OK  # type: ignore[attr-defined]


def test_tracked_env_example_keys_are_known(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[3] / ".env.example"
    finding = _by_code(tmp_path, _probes(tmp_path), env_file=example)["DR008"]
    assert finding.status == OK, finding.detail  # type: ignore[attr-defined]


def test_cli_json_and_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / ".env").write_text("BRICKSMITH_MAX_CONCURRENT_TASKS=2\n", encoding="utf-8")
    code = main(["doctor", "--json", "--project", str(tmp_path)])
    payload = json.loads(capsys.readouterr().out)
    assert code == (0 if payload["ok"] else 3)
    row = next(f for f in payload["findings"] if f["code"] == "DR008")
    assert row["status"] == FAILED
    assert code == 3


def _ranges_probes(tmp_path: Path, installed: dict[str, str]) -> Probes:
    requirements = [
        'databricks-sdk>=0.171; extra == "sdk"',
        'databricks-connect<20,>=17.3; extra == "spark"',
        'psycopg[binary]>=3.3.6; extra == "postgres"',
        "pytest>=1",
    ]
    return _probes(tmp_path, requirements=lambda: requirements, installed_version=installed.get)


def test_dependency_ranges_pass_when_installed_versions_are_inside(tmp_path: Path) -> None:
    probes = _ranges_probes(tmp_path, {"databricks-sdk": "0.171.0", "databricks-connect": "18.3.9", "psycopg": "3.10"})
    finding = _by_code(tmp_path, probes)["DR009"]
    assert finding.status == OK, finding.detail  # type: ignore[attr-defined]


def test_dependency_ranges_fail_naming_package_version_and_range(tmp_path: Path) -> None:
    probes = _ranges_probes(tmp_path, {"databricks-sdk": "0.170.9", "databricks-connect": "20.0"})
    finding = _by_code(tmp_path, probes)["DR009"]
    assert finding.status == FAILED  # type: ignore[attr-defined]
    assert "databricks-sdk 0.170.9 is outside >=0.171" in finding.detail  # type: ignore[attr-defined]
    assert "databricks-connect 20.0 is outside <20,>=17.3" in finding.detail  # type: ignore[attr-defined]
    assert finding.instruction  # type: ignore[attr-defined]


def test_dependency_ranges_skip_when_no_extra_is_installed(tmp_path: Path) -> None:
    finding = _by_code(tmp_path, _ranges_probes(tmp_path, {}))["DR009"]
    assert finding.status == SKIPPED  # type: ignore[attr-defined]


def test_dependency_ranges_read_the_installed_distribution(tmp_path: Path) -> None:
    finding = _by_code(tmp_path, _probes(tmp_path, requirements=_requirements, installed_version=_installed_version))[
        "DR009"
    ]
    assert finding.status in {OK, SKIPPED}, finding.detail  # type: ignore[attr-defined]
