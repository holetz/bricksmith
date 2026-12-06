"""Report upload and import state of the Power BI client over a fake HTTP callable."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from bricksmith.portal.bi.powerbi import ImportState, PowerBI
from bricksmith.portal.bi.semantic import SemanticError

SECRET = "upload-secret-value"  # noqa: S105 - a fake


class FakeHttp:
    def __init__(self, upload: tuple[int, Any] = (202, {"id": "imp-1"}), state: tuple[int, Any] | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self.upload = upload
        self.state = state or (200, {"id": "imp-1", "importState": "Publishing"})

    def __call__(self, method: str, url: str, headers: Any, body: bytes | None) -> tuple[int, Any]:  # noqa: ANN401
        self.calls.append((method, url, dict(headers), body))
        if "oauth2" in url:
            return 200, {"access_token": "tok", "expires_in": 3600}
        if method == "POST":
            return self.upload
        return self.state


def client(http: FakeHttp) -> PowerBI:
    return PowerBI(
        workspace_id="ws-1",
        model_ids=[],
        tenant_id="tn",
        client_id="cid",
        secret=lambda: SECRET,
        http=http,
        clock=lambda: 0.0,
    )


def test_upload_sends_one_multipart_file_part_and_returns_the_import_id() -> None:
    http = FakeHttp()
    assert client(http).upload("Sales report", b"PBIX\x00bytes", "sales.pbix") == "imp-1"
    method, url, headers, body = http.calls[-1]
    assert method == "POST"
    parts = urlsplit(url)
    assert parts.path.endswith("/groups/ws-1/imports")
    assert parse_qs(parts.query) == {"datasetDisplayName": ["Sales report"], "nameConflict": ["CreateOrOverwrite"]}
    content_type = headers["Content-Type"]
    assert content_type.startswith("multipart/form-data; boundary=")
    boundary = content_type.split("boundary=", 1)[1]
    assert body is not None
    assert body.startswith(f"--{boundary}\r\n".encode())
    assert body.endswith(f"\r\n--{boundary}--\r\n".encode())
    assert b'name="file"; filename="sales.pbix"' in body
    assert b"PBIX\x00bytes" in body
    assert headers["Authorization"] == "Bearer tok"


def test_upload_refuses_an_unknown_conflict_mode_without_a_request() -> None:
    http = FakeHttp()
    with pytest.raises(SemanticError, match="conflict must be one of"):
        client(http).upload("r", b"x", "r.pbix", conflict="Replace")
    assert http.calls == []


def test_a_refused_upload_names_status_and_code_but_never_the_secret() -> None:
    http = FakeHttp(upload=(400, {"error": {"code": "InvalidFileFormat"}}))
    with pytest.raises(SemanticError) as caught:
        client(http).upload("r", b"x", "r.pbix", conflict="Abort")
    assert "400" in str(caught.value)
    assert "InvalidFileFormat" in str(caught.value)
    assert SECRET not in str(caught.value)


def test_import_state_reads_reports_datasets_and_error() -> None:
    http = FakeHttp(
        state=(
            200,
            {
                "id": "imp-1",
                "importState": "Succeeded",
                "reports": [{"id": "rep-1"}],
                "datasets": [{"id": "ds-1"}],
            },
        )
    )
    assert client(http).import_state("imp-1") == ImportState("imp-1", "Succeeded", ("rep-1",), ("ds-1",), "")
    assert http.calls[-1][1].endswith("/groups/ws-1/imports/imp-1")
    failed = FakeHttp(state=(200, {"importState": "Failed", "error": {"code": "PackageNotValid"}}))
    assert client(failed).import_state("imp-1").error == "PackageNotValid"


def test_an_unreadable_import_is_an_error() -> None:
    with pytest.raises(SemanticError, match="could not be read"):
        client(FakeHttp(state=(404, None))).import_state("imp-9")
