"""The Power BI provider over a fake HTTP callable: token, history, trigger, 409 as a warning, no secret leaks."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

import pytest

from bricksmith.portal.bi.powerbi import PowerBI
from bricksmith.portal.bi.semantic import AlreadyRunning, Model, SemanticError

SECRET = "s3cret-value"  # noqa: S105 - a fake


class FakeHttp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self.trigger_status = 202
        self.token_status = 200
        self.history_body: Any = {
            "value": [
                {"status": "Completed", "startTime": "t1", "endTime": "t2", "refreshType": "Scheduled"},
                {"status": "Unknown", "startTime": "t3", "refreshType": "ViaApi"},
                {"status": "Failed", "startTime": "t0", "endTime": "t0", "serviceExceptionJson": '{"errorCode":"x"}'},
            ]
        }

    def __call__(self, method: str, url: str, headers: Any, body: bytes | None) -> tuple[int, Any]:  # noqa: ANN401
        self.calls.append((method, url, dict(headers), body))
        if "oauth2" in url:
            return self.token_status, {"access_token": "tok", "expires_in": 3600} if self.token_status == 200 else {
                "error": "invalid_client"
            }
        if url.endswith("/refreshes") and method == "POST":
            return self.trigger_status, None
        if "/refreshes" in url:
            return 200, self.history_body
        return 200, {"name": "Sales model"}


def provider(http: FakeHttp) -> PowerBI:
    return PowerBI(
        workspace_id="ws",
        model_ids=["m1"],
        tenant_id="tn",
        client_id="cid",
        secret=lambda: SECRET,
        http=http,
        clock=lambda: 0.0,
    )


def test_token_is_a_client_credentials_request_and_is_cached() -> None:
    http = FakeHttp()
    pbi = provider(http)
    assert pbi.models() == [Model("m1", "Sales model")]
    pbi.history("m1")
    tokens = [c for c in http.calls if "oauth2" in c[1]]
    assert len(tokens) == 1
    form = parse_qs((tokens[0][3] or b"").decode())
    assert form["grant_type"] == ["client_credentials"]
    assert form["client_id"] == ["cid"]
    assert tokens[0][1].startswith("https://login.microsoftonline.com/tn/")
    assert all(c[2].get("Authorization") == "Bearer tok" for c in http.calls if "oauth2" not in c[1])


def test_history_normalizes_status_words() -> None:
    http = FakeHttp()
    history = provider(http).history("m1", top=3)
    assert [h.status for h in history] == ["completed", "running", "failed"]
    assert history[0].kind == "Scheduled"
    assert "errorCode" in history[2].error
    assert any(c[1].endswith("/datasets/m1/refreshes?$top=3") for c in http.calls)


def test_trigger_accepts_202_and_treats_409_as_already_running() -> None:
    http = FakeHttp()
    pbi = provider(http)
    pbi.trigger("m1")
    post = next(c for c in http.calls if c[0] == "POST" and c[1].endswith("/refreshes"))
    assert json.loads(post[3] or b"{}") == {"notifyOption": "NoNotification"}
    http.trigger_status = 409
    with pytest.raises(AlreadyRunning):
        pbi.trigger("m1")
    http.trigger_status = 403
    with pytest.raises(SemanticError, match="refused \\(403\\)"):
        pbi.trigger("m1")


def test_an_undeclared_model_and_a_failed_token_are_refused_without_the_secret() -> None:
    http = FakeHttp()
    with pytest.raises(SemanticError, match="not a declared"):
        provider(http).trigger("other")
    http.token_status = 401
    with pytest.raises(SemanticError, match="token request failed \\(401, invalid_client\\)") as raised:
        provider(http).history("m1")
    assert SECRET not in str(raised.value)
    http.token_status = 200
    http.history_body = None
    with pytest.raises(SemanticError, match="could not be read"):
        provider(http).history("m1")
