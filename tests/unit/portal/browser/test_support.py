"""Help, Settings, States and the shell's keyboard behaviour in Chromium, over a real project file, no workspace."""

from __future__ import annotations

import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.conftest import Page
from tests.unit.portal.browser.harness import TOKEN, Harness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

BUILTINS = tuple(f"bricksmith.portal.panels.{name}" for name in ("home", "about", "help", "settings", "states"))
TOML = '# mine\n[portal]\nprofile = "free"\nrefresh_seconds = 600\n'


class SupportHarness(Harness):
    """The home, about, help, settings and states built-ins over a project that holds a ``bricksmith.toml``."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        self.project = root / "demo-project"
        self.project.mkdir()
        self.file = self.project / "bricksmith.toml"
        self.file.write_text(TOML, encoding="utf-8")
        registry = Registry.load(builtins=BUILTINS, plugins=[])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            registry, project=self.project, config=PortalConfig(profile="free", refresh_seconds=600),
            allowed_hosts=hosts, session=self.session, read_only=read_only,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[SupportHarness]:
    """The portal over the support panels, on its own port."""
    started = SupportHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_help_lists_every_screen_with_its_command_and_filters_by_search(page: Page) -> None:
    page.sign_in("#/help")
    page.page.wait_for_selector("[data-test=entries]")
    ids = [e.get_attribute("data-entry") for e in page.page.locator("[data-test=entries] li").all()]
    assert {"home", "about", "help", "settings", "states"} <= set(ids)
    assert page.page.locator("[data-entry=settings] code").inner_text().startswith("bricksmith portal serve")
    assert page.page.locator("[data-entry=about] a").get_attribute("href") == "#/about"
    page.page.fill("[data-test=search]", "settings")
    assert [e.get_attribute("data-entry") for e in page.page.locator("[data-test=entries] li").all()] == ["settings"]
    page.page.fill("[data-test=search]", "zzz-nothing")
    assert "No screen matches" in page.page.locator("[data-test=no-match]").inner_text()
    page.page.fill("[data-test=search]", "")
    keys = page.page.locator("[data-test=shortcuts] th[scope=row]").all_inner_texts()
    assert any("Ctrl K" in k for k in keys)
    assert any(k.strip() == "?" for k in keys)
    page.shot("help")
    assert page.console == []


def test_settings_previews_then_saves_a_validated_change(page: Page) -> None:
    portal: Any = page.portal
    page.sign_in("#/settings")
    page.page.wait_for_selector("[data-test=settings] form")
    assert page.page.locator("[name=profile]").input_value() == "free"
    assert page.page.locator("[data-test=save]").is_disabled()
    page.page.fill("[name=refresh_seconds]", "45")
    page.page.uncheck("[name=notifications]")
    page.page.click("[data-test=preview]")
    page.page.wait_for_selector("[data-test=diff]")
    diff = page.page.locator("[data-test=diff]").inner_text()
    assert "-refresh_seconds = 600" in diff
    assert "+refresh_seconds = 45" in diff
    assert "+notifications = false" in diff
    assert portal.file.read_text(encoding="utf-8") == TOML
    page.page.click("[data-test=save]")
    page.page.wait_for_selector("[data-test=notice]")
    assert "Saved" in page.page.locator("[data-test=notice]").inner_text()
    written = portal.file.read_text(encoding="utf-8")
    assert "# mine" in written
    assert "refresh_seconds = 45" in written
    assert "notifications = false" in written
    page.page.wait_for_selector("[data-test=restart]")
    page.shot("settings")
    assert page.console == []


def test_settings_refuses_an_invalid_value_and_writes_nothing(page: Page) -> None:
    portal: Any = page.portal
    page.sign_in("#/settings")
    page.page.wait_for_selector("[data-test=settings] form")
    page.page.fill("[name=profile]", "DEFAULT")
    page.page.click("[data-test=save]")
    page.page.wait_for_selector("[data-test=notice]")
    notice = page.page.locator("[data-test=notice]")
    assert notice.get_attribute("role") == "alert"
    assert "never DEFAULT" in notice.inner_text()
    assert portal.file.read_text(encoding="utf-8") == TOML


def test_settings_disables_saving_when_the_portal_is_read_only(browser: Any, tmp_path: Path) -> None:  # noqa: ANN401
    started = SupportHarness(tmp_path, read_only=True).start()
    context = browser.new_context(viewport={"width": 1280, "height": 860})
    try:
        page = Page(context, started, tmp_path)
        page.sign_in("#/settings")
        page.page.wait_for_selector("[data-test=read-only]")
        page.page.fill("[name=refresh_seconds]", "45")
        assert page.page.locator("[data-test=save]").is_disabled()
    finally:
        context.close()
        started.stop()


def test_the_states_gallery_shows_every_state_with_its_word(page: Page) -> None:
    page.sign_in("#/states")
    page.page.wait_for_selector("[data-test=states]")
    words = [t.split()[-1] for t in page.page.locator("[data-sample=badges] [data-state]").all_inner_texts()]
    assert words == ["ok", "unknown", "running", "attention", "critical"]
    for sample in ("loading", "empty", "error", "offline", "unavailable"):
        assert page.page.locator(f"[data-sample={sample}]").count() == 1
    assert page.page.locator("[data-sample=error] [role=alert] button").inner_text() == "Retry"
    assert "Unavailable" in page.page.locator("[data-sample=unavailable]").inner_text()
    page.shot("states")
    assert page.console == []


def test_the_skip_link_is_the_first_tab_stop_and_moves_focus_to_main(page: Page) -> None:
    page.sign_in()
    page.page.keyboard.press("Tab")
    assert page.page.evaluate("document.activeElement.getAttribute('data-test')") == "skip-link"
    page.page.keyboard.press("Enter")
    assert page.page.evaluate("document.activeElement.id") == "main-content"
    assert page.page.evaluate("location.hash") in ("", "#/")  # the skip link did not become a route


def test_a_route_change_moves_focus_to_main_and_is_announced(page: Page) -> None:
    page.sign_in()
    page.page.click("a[data-panel=help]")
    page.page.wait_for_selector("[data-test=help]")
    assert page.page.evaluate("document.activeElement.id") == "main-content"
    assert page.page.locator("[data-test=announce]").inner_text() == "Opened Help"


def test_question_mark_opens_help_and_slash_opens_the_palette(page: Page) -> None:
    page.sign_in()
    page.page.keyboard.press("?")
    page.page.wait_for_selector("[data-test=screen][data-panel=help]")
    page.page.keyboard.press("/")
    page.page.wait_for_selector("[data-test=palette]")
    assert page.page.evaluate("document.activeElement.type") == "search"
    page.page.keyboard.type("?")  # typing in the field is never a shortcut
    assert page.page.locator("[data-test=palette] input").input_value() == "?"
    assert page.page.evaluate("location.hash") == "#/help"


def test_the_palette_traps_focus_and_returns_it_on_escape(page: Page) -> None:
    page.sign_in()
    page.page.focus("[data-test=refresh]")
    page.page.keyboard.press("Control+k")
    page.page.wait_for_selector("[data-test=palette]")
    for _ in range(3):
        page.page.keyboard.press("Tab")
        assert page.page.evaluate("document.activeElement.closest('[data-test=palette]') !== null")
    assert page.page.locator("[data-test=palette] input").get_attribute("role") == "combobox"
    page.page.keyboard.press("ArrowDown")
    active = page.page.locator("[data-test=palette] input").get_attribute("aria-activedescendant")
    assert active is not None
    assert page.page.locator(f"#{active}").get_attribute("aria-selected") == "true"
    page.page.keyboard.press("Escape")
    page.page.wait_for_selector("[data-test=palette]", state="detached")
    assert page.page.evaluate("document.activeElement.getAttribute('data-test')") == "refresh"
