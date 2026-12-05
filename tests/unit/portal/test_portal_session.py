"""The local session: token, one-use nonces, the cookie answered 200 with a meta refresh, bearer access."""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from bricksmith.portal.session import COOKIE, NONCE_SECONDS, TOKEN_ENV, LocalSession, Session, link

TOKEN = "t" * 40


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _client(session: Session) -> TestClient:
    async def ok(_request: object) -> JSONResponse:
        return JSONResponse({"ok": True})

    routes = [Route("/", ok), Route("/api/health", ok), Route("/api/summary", ok)]
    app = Starlette(routes=routes)
    return TestClient(LocalSession(app, session=session), base_url="http://127.0.0.1:9000")


def test_a_nonce_is_spent_once_and_expires() -> None:
    clock = Clock()
    session = Session(TOKEN, clock=clock)
    first, second = session.mint(), session.mint()
    assert first != second
    assert session.redeem(first) is True
    assert session.redeem(first) is False
    clock.now += NONCE_SECONDS + 1
    assert session.redeem(second) is False
    assert session.redeem("never-minted") is False


def test_the_token_is_minted_or_taken_from_the_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(Session().token) >= 32
    assert Session().token != Session().token
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    assert Session.from_environment().token == TOKEN
    with pytest.raises(ValueError, match="at least 32"):
        Session("short")
    assert Session(TOKEN).holds(TOKEN)
    assert not Session(TOKEN).holds("")
    assert not Session(TOKEN).holds("x" * 40)


def test_the_nonce_link_sets_a_strict_http_only_cookie_with_a_meta_refresh_once() -> None:
    session = Session(TOKEN)
    client = _client(session)
    url = link(session, "127.0.0.1", 9000)
    assert url.startswith("http://127.0.0.1:9000/auth?nonce=")
    answer = client.get(url.removeprefix("http://127.0.0.1:9000"), follow_redirects=False)
    assert answer.status_code == 200
    cookie = answer.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}={TOKEN};")
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert '<meta http-equiv="refresh" content="0;url=/">' in answer.text
    assert answer.headers["referrer-policy"] == "no-referrer"
    assert client.get("/api/summary").json() == {"ok": True}  # the client kept the cookie
    again = _client(session).get(url.removeprefix("http://127.0.0.1:9000"))
    assert again.status_code == 401
    assert "already used or has expired" in again.text
    assert "set-cookie" not in again.headers


def test_without_the_cookie_or_bearer_only_health_answers() -> None:
    client = _client(Session(TOKEN))
    assert client.get("/api/health").status_code == 200
    refused = client.get("/api/summary")
    assert refused.status_code == 401
    assert "bricksmith portal open" in refused.json()["error"]
    assert client.get("/").status_code == 401
    assert client.get("/", headers={"cookie": f"{COOKIE}=wrong"}).status_code == 401
    assert client.get("/", headers={"cookie": "bad;;=\x7f"}).status_code == 401
    assert client.get("/api/summary", headers={"authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/summary", headers={"authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert client.get("/auth").status_code == 401


def test_a_token_holder_mints_a_fresh_nonce_link() -> None:
    session = Session(TOKEN)
    client = _client(session)
    assert client.post("/api/session/nonce").status_code == 401
    minted = client.post("/api/session/nonce", headers={"authorization": f"Bearer {TOKEN}"}).json()["url"]
    assert minted.startswith("http://127.0.0.1:9000/auth?nonce=")
    assert client.get(minted.removeprefix("http://127.0.0.1:9000")).status_code == 200
    assert link(session, "::1", 9000).startswith("http://[::1]:9000/auth?nonce=")
