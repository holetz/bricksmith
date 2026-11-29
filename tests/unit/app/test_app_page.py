"""The app's page: no-build static assets shipped in the package, served under the guards, data written as text."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import re
import shutil
import subprocess
from importlib.resources import files

import pytest
from starlette.testclient import TestClient

from bricksmith.app.server import create_app

HOST = "localhost:8765"
STATIC = files("bricksmith.app") / "static"


def _client() -> TestClient:
    return TestClient(create_app(lambda _t: {}, allowed_hosts=(HOST,)), base_url=f"http://{HOST}")


def test_the_page_and_its_assets_are_served_from_the_package() -> None:
    client = _client()
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert page.text == STATIC.joinpath("index.html").read_text()
    for name, kind in (("app.js", "javascript"), ("app.css", "text/css")):
        asset = client.get(f"/static/{name}")
        assert asset.status_code == 200 and kind in asset.headers["content-type"]
        assert asset.headers["x-content-type-options"] == "nosniff"
        assert asset.text == STATIC.joinpath(name).read_text()
    assert client.get("/static/missing.js").status_code == 404
    assert client.get("/", headers={"host": "evil.example"}).status_code == 403


def test_the_page_needs_no_inline_code_and_never_writes_markup_from_data() -> None:
    page = STATIC.joinpath("index.html").read_text()
    script = STATIC.joinpath("app.js").read_text()
    assert re.findall(r"<script[^>]*>(.*?)</script>", page, re.DOTALL) == [""]  # only the external file
    assert "<style" not in page and " style=" not in page and " on" + "click=" not in page
    assert '<script src="/static/app.js"' in page and 'href="/static/app.css"' in page
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in script
    assert "textContent" in script


def test_the_page_covers_the_overview_the_detail_and_the_writes() -> None:
    page = STATIC.joinpath("index.html").read_text()
    script = STATIC.joinpath("app.js").read_text()
    for element in ("entities", "chart", "alerts", "runs", "marks", "actform", "markform", "redoform"):
        assert f'id="{element}"' in page and f'"{element}"' in script
    for route in ("/api/overview", '"series"', '"alerts"', '"runs"', '"marks"', "/action", "/api/stability/mark",
                  "/api/stability/unmark", "/api/stability/reprocess"):  # fmt: skip
        assert route in script
    assert "trend_lower" in script and "trend_upper" in script and "p.mark" in script  # band and marks


def test_the_page_offers_every_decision_with_its_window_bulk_versions_and_the_pending_badge() -> None:
    page = STATIC.joinpath("index.html").read_text()
    script = STATIC.joinpath("app.js").read_text()
    for element in ("action", "resolution", "until", "replay", "replayform", "rerunform"):
        assert f'id="{element}"' in page and f'"{element}"' in script
    for kind in ("ignore", "snooze", "closed", "analysis"):
        assert f'<option value="{kind}">' in page
    assert 'type="date"' in page and 'class="model-only"' in page and "pending" in page
    for route in ("/api/policy", '/actions"', "/api/model/replay", "/api/model/rerun"):
        assert route in script
    for field in ("ignore_until", "ignore_max_days", "snooze_max_days", "resolutions", "seen", "targets", "decision"):
        assert field in script
    assert "row.pending" in script and "error.status === 409" in script
    assert ".stability .model-only" in STATIC.joinpath("app.css").read_text()


def test_the_page_offers_the_settings_panel_with_preview_proposals_and_four_eyes_decisions() -> None:
    page = STATIC.joinpath("index.html").read_text()
    script = STATIC.joinpath("app.js").read_text()
    for element in ("settings", "seteffective", "setpending", "sethistory", "setform", "setdecideform", "setkind",
                    "setpreview"):  # fmt: skip
        assert f'id="{element}"' in page and f'"{element}"' in script
    assert 'id="settings" hidden' in page and 'value="preview"' in page and 'value="propose"' in page
    for route in (
        "/api/settings",
        "/api/settings/preview",
        "/api/settings/propose",
        '"/api/settings/" + body.decision',
    ):
        assert route in script
    assert '<option value="approve">' in page and '<option value="reject">' in page
    assert (
        "seen: state.setseen" in script
        and "error.status !== 404" in script
        and "#setbody" in STATIC.joinpath("app.css").read_text()
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_script_parses() -> None:
    done = subprocess.run(
        ["node", "--check", str(STATIC.joinpath("app.js"))], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
