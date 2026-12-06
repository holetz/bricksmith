"""``bricksmith powerbi publish``: a dry run by default, ``--apply`` over a fake transport, no secret in the output."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.groups import GROUPS
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_RUN_FAILED
from bricksmith.portal.bi import powerbi
from bricksmith.powerbi import artifacts

if TYPE_CHECKING:
    from pathlib import Path

SECRET = "cli-secret-value"  # noqa: S105 - a fake


class FakeTransport:
    def __init__(self, final: str = "Succeeded") -> None:
        self.calls: list[tuple[str, str, bytes | None]] = []
        self.final = final

    def __call__(self, method: str, url: str, headers: Any, body: bytes | None) -> tuple[int, Any]:  # noqa: ANN401, ARG002
        self.calls.append((method, url, body))
        if "oauth2" in url:
            return 200, {"access_token": "tok", "expires_in": 3600}
        if method == "POST":
            return 202, {"id": "imp-7"}
        reply: dict[str, Any] = {"id": "imp-7", "importState": self.final, "reports": [{"id": "rep-7"}]}
        if self.final == "Failed":
            reply["error"] = {"code": "PackageNotValid"}
        return 200, reply


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> FakeTransport:
    fake = FakeTransport()
    monkeypatch.setattr(powerbi, "urllib_http", fake)
    return fake


def argv(pbix: Path, *extra: str) -> list[str]:
    return [
        "powerbi",
        "publish",
        str(pbix),
        "--workspace-id",
        "ws-1",
        "--name",
        "Sales",
        "--tenant-id",
        "tn",
        "--client-id",
        "cid",
        "--secret-env",
        "TEST_PBI_SECRET",
        *extra,
    ]


@pytest.fixture
def pbix(tmp_path: Path) -> Path:
    path = tmp_path / "sales.pbix"
    path.write_bytes(b"report-bytes")
    return path


def test_the_group_is_registered_and_offers_the_client_conflict_modes() -> None:
    assert "bricksmith.powerbi.cli" in GROUPS
    with pytest.raises(SystemExit):
        main(["powerbi", "publish", "--help"])


def test_conflict_choices_match_the_client() -> None:
    from bricksmith.powerbi import cli  # noqa: PLC0415

    assert cli.CONFLICTS == powerbi.CONFLICT_MODES
    assert cli.DEFAULT_SECRET_ENV == "POWERBI_CLIENT_SECRET"  # noqa: S105 - a variable name


def test_the_default_is_a_dry_run_that_sends_and_writes_nothing(
    tmp_path: Path, pbix: Path, transport: FakeTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "artifacts"
    assert main([*argv(pbix, "--artifacts", str(root)), "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is False
    assert payload["plan"]["artifact_version"] == 1
    assert transport.calls == []
    assert not root.exists()


def test_the_dry_run_text_names_the_plan_and_the_apply_flag(
    pbix: Path, transport: FakeTransport, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(argv(pbix)) == EXIT_OK
    out = capsys.readouterr().out
    assert "dry run" in out
    assert "--apply" in out
    assert "no artifact stored" in out
    assert transport.calls == []


def test_apply_stores_the_artifact_uploads_and_reports(
    tmp_path: Path,
    pbix: Path,
    transport: FakeTransport,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TEST_PBI_SECRET", SECRET)
    root = tmp_path / "artifacts"
    assert main([*argv(pbix, "--artifacts", str(root), "--apply"), "--json"]) == EXIT_OK
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert (payload["applied"], payload["import_id"], payload["state"]) == (True, "imp-7", "Succeeded")
    assert payload["reports"] == ["rep-7"]
    assert payload["artifact"]["version"] == 1
    assert artifacts.latest(root, "sales") is not None
    assert [c[0] for c in transport.calls] == ["POST", "POST", "GET"]
    assert SECRET not in out


def test_apply_without_the_secret_is_a_config_error_before_anything_is_stored(
    tmp_path: Path,
    pbix: Path,
    transport: FakeTransport,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("TEST_PBI_SECRET", raising=False)
    root = tmp_path / "artifacts"
    assert main([*argv(pbix, "--artifacts", str(root), "--apply")]) == EXIT_CONFIG
    assert "TEST_PBI_SECRET is not set" in capsys.readouterr().err
    assert transport.calls == []
    assert not root.exists()


def test_a_failed_import_exits_as_a_failed_run_without_the_secret(
    pbix: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(powerbi, "urllib_http", FakeTransport(final="Failed"))
    monkeypatch.setenv("TEST_PBI_SECRET", SECRET)
    assert main(argv(pbix, "--apply")) == EXIT_RUN_FAILED
    err = capsys.readouterr().err
    assert "publish_failed" in err
    assert "PackageNotValid" in err
    assert SECRET not in err
