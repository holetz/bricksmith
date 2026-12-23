"""``[portal.brand]`` in Chromium: the logo and name in the top bar, the accent in both themes, and an inert SVG."""

from __future__ import annotations

import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.config import load
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import TOKEN, Harness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "branded"
ACCENT = "#0f7b6c"
#: An invented mark for a dark background. Its script must never run; its style sheet must still draw it.
LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 92 18" width="92" height="18">
<style>.mark { fill: rgb(255, 255, 255) }</style>
<script>document.documentElement.setAttribute("data-ran", "1");
if (window.parent) window.parent.logoRan = true;</script>
<path class="mark" d="M9 0l9 9-9 9-9-9zM28 3h10v3h-7v2h6v3h-6v4h-3zM42 3h3v12h-3z
M49 3h5a6 6 0 0 1 0 12h-5zM66 3h3v9h8v3H66z"/>
</svg>"""


class Branded(Harness):
    """The built-in panels over a project whose ``bricksmith.toml`` declares a brand."""

    def __init__(self, root: Path) -> None:
        """Write the project's brand and serve it, bound to a free port."""
        project = root / "demo-project"
        project.mkdir()
        (project / "logo.svg").write_text(LOGO, encoding="utf-8")
        (project / "bricksmith.toml").write_text(
            f'[portal.brand]\nlogo = "logo.svg"\nname = "Acme data"\naccent = "{ACCENT}"\n', encoding="utf-8"
        )
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            Registry.load(), project=project, config=load(project), allowed_hosts=hosts, session=self.session
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


@pytest.fixture
def branded(tmp_path: Path) -> Iterator[Any]:
    started = Branded(tmp_path).start()
    yield started
    started.stop()


def _token(page: Page, name: str) -> str:
    return page.page.evaluate("(n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim()", name)


def test_the_top_bar_shows_the_logo_and_the_name_and_the_accent_applies(page: Page) -> None:
    page.sign_in("#/settings")
    logo = page.page.locator(".top [data-test=brand-logo]")
    expect(logo).to_have_attribute("src", "/brand/logo")
    assert logo.evaluate("(img) => img.complete && img.naturalWidth > 0")
    assert logo.evaluate("(img) => img.offsetHeight") == 17
    expect(page.page.locator(".top .brand-name")).to_have_text("Acme data")
    expect(page.page).to_have_title("Acme data · Project portal")
    assert page.page.evaluate("window.logoRan") is None
    assert _token(page, "--primary") == ACCENT
    page.page.click("[data-pick=brand]")
    card = page.page.locator("[data-test=brand-settings]")
    expect(card).to_contain_text("Acme data")
    expect(card).to_contain_text("logo.svg")
    expect(card).to_contain_text(ACCENT)
    assert page.page.locator("[style]").count() == 0
    for _ in range(2):
        assert violations(page.page) == []
        page.page.click("[data-test=theme]")
    page.shot("brand-settings")
    page.page.goto(f"{page.portal.url}/#/")
    page.ready()
    page.shot("brand-home")
    assert page.console == []


@pytest.mark.parametrize("width", [480, 980, 1440])
def test_a_long_name_never_grows_the_top_bar(page: Page, width: int) -> None:
    page.page.set_viewport_size({"width": width, "height": 800})
    page.sign_in("#/settings")
    page.page.locator(".brand-name").evaluate("(e) => { e.textContent = 'x'.repeat(120); }")
    assert page.page.evaluate("document.querySelector('.top').offsetHeight") == 48
    assert page.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.page.locator("[data-test=brand-logo]")).to_be_visible()


def test_the_logo_opened_on_its_own_runs_no_script_and_keeps_its_style(page: Page) -> None:
    page.sign_in("#/settings")
    reply = page.page.goto(f"{page.portal.url}/brand/logo")
    assert reply is not None
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in reply.headers["content-security-policy"]
    assert page.page.evaluate("document.documentElement.getAttribute('data-ran')") is None
    fill = page.page.evaluate("getComputedStyle(document.querySelector('.mark')).fill")
    assert fill == "rgb(255, 255, 255)"


@pytest.mark.parametrize("width", [980, 1440])
def test_with_every_built_in_panel_the_foot_is_inside_a_1000_px_window(page: Page, width: int) -> None:
    page.page.set_viewport_size({"width": width, "height": 1000})
    page.sign_in("#/settings")
    groups = page.page.locator(".nav-scroll")
    assert groups.evaluate("(e) => e.scrollHeight > e.clientHeight")
    expect(page.page.locator("[data-test=connection]")).to_be_in_viewport(ratio=1)
    for theme in ("light", "dark"):
        page.page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
        page.page.screenshot(path=str(page.shots / f"window-{theme}-{width}.png"))
