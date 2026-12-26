"""The app's page: no-build static assets shipped in the package, served under the guards, data written as text."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import re
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from bricksmith.app.server import create_app

HOST = "localhost:8765"
STATIC = files("bricksmith.app") / "static"
ROOT = Path(__file__).resolve().parents[3]
JS = Path(str(STATIC.joinpath("js")))
MODULES = sorted(p.relative_to(JS).as_posix() for p in JS.rglob("*.js"))
VIEWS = (
    *(
        "address",
        "alerts",
        "all-alerts",
        "api",
        "charts/core",
        "charts/filters",
        "charts/heatmap",
        "charts/periods",
        "charts/series-chart",
    ),
    *(
        "detail",
        "figures",
        "format",
        "keys",
        "lib",
        "main",
        "marks",
        "overview",
        "panel",
        "queue",
        "readings",
        "replay",
        "runs",
    ),
    *("series", "settings-form", "settings-preview", "settings", "ui"),
)


def _client() -> TestClient:
    return TestClient(create_app(lambda _t: {}, allowed_hosts=(HOST,)), base_url=f"http://{HOST}")


def _source() -> str:
    return "\n".join(STATIC.joinpath("js", name).read_text(encoding="utf-8") for name in MODULES)


def test_the_page_and_its_assets_are_served_from_the_package() -> None:
    client = _client()
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert page.content == STATIC.joinpath("index.html").read_bytes()
    vendored = ("vendor/echarts.min.js", "vendor/htm-preact-standalone.module.js")
    assets = [
        ("app.css", "text/css"),
        ("tokens.css", "text/css"),
        *[(v, "javascript") for v in vendored],
        *[(f"js/{n}", "javascript") for n in MODULES],
    ]
    for name, kind in assets:
        asset = client.get(f"/static/{name}")
        assert asset.status_code == 200 and kind in asset.headers["content-type"], name
        assert asset.headers["x-content-type-options"] == "nosniff"
        assert asset.content == STATIC.joinpath(name).read_bytes()
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert client.get("/static/missing.js").status_code == 404
    assert client.get("/", headers={"host": "evil.example"}).status_code == 403


def test_the_page_is_one_module_per_view_and_chart() -> None:
    assert tuple(n.removesuffix(".js") for n in MODULES) == VIEWS


def test_the_shell_needs_no_inline_code_and_loads_only_same_origin_files() -> None:
    page = STATIC.joinpath("index.html").read_text(encoding="utf-8")
    assert re.findall(r"<script[^>]*>(.*?)</script>", page, re.DOTALL) == ["", ""]  # external files only
    assert "<style" not in page and " style=" not in page and re.search(r"\son\w+=", page) is None
    assert 'src="/static/js/main.js"' in page and 'src="/static/vendor/echarts.min.js"' in page
    assert 'href="/static/app.css"' in page and "http://" not in page and "https://" not in page


def test_the_modules_never_write_markup_from_data() -> None:
    source = _source()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "dangerouslySetInnerHTML", "document.write", "eval(",
                 "new Function", ".style.cssText", 'setAttribute("style"'):  # fmt: skip
        assert sink not in source, sink
    assert re.search(r"\bstyle=", source) is None  # no style prop either: the design system is CSS
    assert "https://" not in source and "http://" not in source.replace("http://www.w3.org", "")


def test_the_page_covers_the_overview_the_detail_and_every_write() -> None:
    source = _source()
    for route in ("/api/overview", "/api/policy", '"series"', '"alerts"', '"runs"', '"marks"', "/api/settings",
                  '"/action"', "/actions", "/api/stability/mark", "/api/stability/unmark", "/api/stability/reprocess",
                  "/api/model/replay", "/api/model/rerun", "/api/settings/preview", "/api/settings/propose",
                  '"/api/settings/" + decision'):  # fmt: skip
        assert route.strip('"') in source, route
    for field in ("ignore_until", "ignore_max_days", "snooze_max_days", "resolutions", "seen", "targets", "decision",
                  "trend_lower", "trend_upper", "row.pending", "error.status === 409", "status === 404"):  # fmt: skip
        assert field in source, field
    assert "hashchange" in source and "visibilitychange" in source


def test_the_stylesheet_is_a_design_system_with_two_themes() -> None:
    css = STATIC.joinpath("app.css").read_text(encoding="utf-8")
    for token in ("--bg", "--surface", "--text", "--radius", "--green", "--yellow", "--red"):
        assert token + ":" in css
    assert ':root[data-theme="dark"]' in css and "prefers-color-scheme: dark" in css and "prefers-reduced-motion" in css
    for part in (".app-header", ".badge", ".card", ".tabs", ".skeleton", "position: sticky"):
        assert part in css


def test_the_tokens_are_the_design_build_and_the_stylesheet_names_no_colour_of_its_own() -> None:
    built = (ROOT / ".design" / "build" / "tokens.css").read_text(encoding="utf-8")
    assert STATIC.joinpath("tokens.css").read_text(encoding="utf-8") == built, (
        "copy .design/build/tokens.css to src/bricksmith/app/static/tokens.css after `cq design build`"
    )
    css = STATIC.joinpath("app.css").read_text(encoding="utf-8")
    assert re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(", css) == []
    named = set(re.findall(r"var\((--design-[\w-]+)\)", css))
    assert named <= set(re.findall(r"(--design-[\w-]+):", built))
    page = STATIC.joinpath("index.html").read_text(encoding="utf-8")
    assert page.index("/static/tokens.css") < page.index("/static/app.css")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_modules_parse() -> None:
    for name in MODULES:
        done = subprocess.run(
            ["node", "--check", str(STATIC.joinpath("js", name))], capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, f"{name}: {done.stderr}"
