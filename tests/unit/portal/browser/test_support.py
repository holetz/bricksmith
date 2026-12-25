"""Help, Settings, States and the shell's keyboard behaviour in Chromium, over a real project file, no workspace."""

from __future__ import annotations

import re
import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.app.access import Identity
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.fixtures.portal_browser import Page, new_context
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


PORTAL_FIXTURE = "support_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def support_portal(tmp_path: Path) -> Iterator[SupportHarness]:
    """The portal over the support panels, on its own port."""
    started = SupportHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_help_lists_every_screen_with_its_command_and_filters_by_search(page: Page) -> None:
    page.sign_in("#/help")
    page.page.wait_for_selector("[data-test=entries]")
    ids = [e.get_attribute("data-entry") for e in page.page.locator("[data-test=entries] li").all()]
    assert {"home", "about", "help", "settings", "states"} <= set(ids)
    expect(page.page.locator("[data-entry=settings] code")).to_have_text(
        re.compile(r"^bricksmith portal serve"), use_inner_text=True
    )
    expect(page.page.locator("[data-entry=about] a")).to_have_attribute("href", "#/about")
    page.page.fill("[data-test=search]", "settings")
    expect(page.page.locator("[data-test=entries] li")).to_have_count(1)
    expect(page.page.locator("[data-test=entries] li")).to_have_attribute("data-entry", "settings")
    page.page.fill("[data-test=search]", "zzz-nothing")
    expect(page.page.locator("[data-test=no-match]")).to_contain_text("No screen matches", use_inner_text=True)
    page.page.fill("[data-test=search]", "")
    keys = page.page.locator("[data-test=shortcuts] th[scope=row]").all_inner_texts()
    assert any("Ctrl K" in k for k in keys)
    assert any(k.strip() == "?" for k in keys)
    page.page.click("[data-topic=support]")
    expect(page.page.locator("[data-test=entries] li")).to_have_count(4)
    page.page.click("[data-topic=support]")
    page.shot("help")
    assert page.console == []


def test_settings_previews_then_saves_a_validated_change(page: Page) -> None:
    portal: Any = page.portal
    page.sign_in("#/settings")
    page.page.wait_for_selector("[data-test=settings] form")
    expect(page.page.locator("[name=profile]")).to_have_value("free")
    expect(page.page.locator("[data-test=save]")).to_be_disabled()
    page.shot("settings-connections")
    page.page.fill("[name=refresh_seconds]", "45")
    expect(page.page.locator("[name=notifications]")).to_be_hidden()  # one group at a time
    page.page.click("[data-pick=notifications]")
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
    expect(page.page.locator("[data-test=notice]")).to_contain_text("Saved", use_inner_text=True)
    written = portal.file.read_text(encoding="utf-8")
    assert "# mine" in written
    assert "refresh_seconds = 45" in written
    assert "notifications = false" in written
    page.page.wait_for_selector("[data-test=restart]")
    page.shot("settings")
    page.page.click("[data-pick=screens]")
    page.shot("settings-screens")
    assert page.console == []


PASTED = "hunter2-invented"


def test_settings_hides_secrets_from_a_person_who_cannot_save_and_says_so(page: Page) -> None:
    portal: Any = page.portal
    portal.file.write_text(f'{TOML}warehouse = "https://someone:{PASTED}@wh.example"\n', encoding="utf-8")
    page.sign_in("#/settings")
    page.page.click("[data-pick=file]")
    expect(page.page.locator("[data-test=file]")).to_contain_text(PASTED)
    expect(page.page.locator("[data-test=file-hidden]")).to_have_count(0)
    portal.app.state.portal.local = Identity("ana@example.com", "viewer")
    page.page.reload()
    page.page.click("[data-pick=file]")
    expect(page.page.locator("[data-test=file-hidden]")).to_contain_text("what looks like a secret is hidden here")
    expect(page.page.locator("[data-test=file]")).to_contain_text("@wh.example")
    page.shot("settings-file-hidden")
    assert PASTED not in page.page.content()
    assert PASTED not in page.page.locator("[name=warehouse]").input_value()
    portal.file.write_text(f'{TOML}warehouse = "https://someone:{PASTED}@wh.example\n', encoding="utf-8")
    page.page.reload()
    page.page.wait_for_selector("[data-test=settings]")
    expect(page.page.locator("article.screen")).to_contain_text("not be valid TOML")
    assert PASTED not in page.page.content()
    portal.file.unlink()
    page.page.reload()
    page.page.click("[data-pick=file]")
    expect(page.page.locator("[data-test=no-file]")).to_be_visible()
    expect(page.page.locator("[data-test=file-hidden]")).to_have_count(0)


def test_settings_opens_the_group_of_a_field_the_browser_refuses(page: Page) -> None:
    page.sign_in("#/settings")
    page.page.fill("[name=refresh_seconds]", "1")
    page.page.click("[data-pick=screens]")
    page.page.click("[data-test=save]")
    expect(page.page.locator("[name=refresh_seconds]")).to_be_visible()
    expect(page.page.locator("[data-pick=connections]")).to_have_attribute("aria-current", "true")


def test_settings_refuses_an_invalid_value_and_writes_nothing(page: Page) -> None:
    portal: Any = page.portal
    page.sign_in("#/settings")
    page.page.wait_for_selector("[data-test=settings] form")
    page.page.fill("[name=profile]", "DEFAULT")
    page.page.click("[data-test=save]")
    page.page.wait_for_selector("[data-test=notice]")
    notice = page.page.locator("[data-test=notice]")
    expect(notice).to_have_attribute("role", "alert")
    expect(notice).to_contain_text("never DEFAULT", use_inner_text=True)
    assert portal.file.read_text(encoding="utf-8") == TOML


def test_settings_disables_saving_when_the_portal_is_read_only(browser: Any, tmp_path: Path) -> None:  # noqa: ANN401
    started = SupportHarness(tmp_path, read_only=True).start()
    context = new_context(browser)
    try:
        page = Page(context, started, tmp_path)
        page.sign_in("#/settings")
        page.page.wait_for_selector("[data-test=read-only]")
        page.page.fill("[name=refresh_seconds]", "45")
        expect(page.page.locator("[data-test=save]")).to_be_disabled()
    finally:
        context.close()
        started.stop()


def test_the_states_gallery_shows_every_state_with_its_word(page: Page) -> None:
    page.sign_in("#/states")
    page.page.wait_for_selector("[data-test=states]")
    words = [t.split()[-1] for t in page.page.locator("[data-sample=badges] [data-state]").all_inner_texts()]
    assert words == ["ok", "unknown", "running", "attention", "critical"]
    expect(page.page.locator("[data-sample=forbidden]")).to_contain_text("403")
    expect(page.page.locator("[data-sample=conflict]")).to_contain_text("409")
    for sample in ("loading", "empty", "error", "offline", "unavailable"):
        expect(page.page.locator(f"[data-sample={sample}]")).to_have_count(1)
    expect(page.page.locator("[data-sample=error] [role=alert] button")).to_have_text("Retry", use_inner_text=True)
    expect(page.page.locator("[data-sample=unavailable]")).to_contain_text("Unavailable", use_inner_text=True)
    page.shot("states")
    assert page.console == []


def test_about_names_the_project_and_the_runtime(page: Page) -> None:
    page.sign_in("#/about")
    expect(page.page.locator("[data-test=project]")).to_have_text("demo-project")
    page.shot("about")
    assert page.console == []


def test_the_skip_link_is_the_first_tab_stop_and_moves_focus_to_main(page: Page) -> None:
    page.sign_in()
    page.page.keyboard.press("Tab")
    expect(page.page.locator("[data-test=skip-link]")).to_be_focused()
    page.page.keyboard.press("Enter")
    expect(page.page.locator("#main-content")).to_be_focused()
    assert page.page.evaluate("location.hash") in ("", "#/")  # the skip link did not become a route


def test_a_route_change_moves_focus_to_main_and_is_announced(page: Page) -> None:
    page.sign_in()
    page.page.click("a[data-panel=help]")
    page.page.wait_for_selector("[data-test=help]")
    expect(page.page.locator("#main-content")).to_be_focused()
    expect(page.page.locator("[data-test=announce]")).to_have_text("Opened Help", use_inner_text=True)


def test_question_mark_opens_help_and_slash_opens_the_palette(page: Page) -> None:
    page.sign_in()
    page.page.keyboard.press("?")
    page.page.wait_for_selector("[data-test=screen][data-panel=help]")
    page.page.keyboard.press("/")
    field = page.page.locator("[data-test=palette] input[type=search]")
    expect(field).to_be_focused()
    page.page.keyboard.type("?")  # typing in the field is never a shortcut
    expect(field).to_have_value("?")
    expect(page.page).to_have_url(re.compile(r"#/help$"))


def test_the_palette_traps_focus_and_returns_it_on_escape(page: Page) -> None:
    page.sign_in()
    page.page.focus("[data-test=refresh]")
    page.page.keyboard.press("Control+k")
    expect(page.page.locator("[data-test=palette] input")).to_be_focused()
    for _ in range(3):
        page.page.keyboard.press("Tab")
        assert page.page.evaluate("document.activeElement.closest('[data-test=palette]') !== null")
    expect(page.page.locator("[data-test=palette] input")).to_have_attribute("role", "combobox")
    page.page.keyboard.press("ArrowDown")
    field = page.page.locator("[data-test=palette] input")
    expect(field).to_have_attribute("aria-activedescendant", re.compile(r".+"))
    active = field.get_attribute("aria-activedescendant")
    expect(page.page.locator(f"#{active}")).to_have_attribute("aria-selected", "true")
    page.page.keyboard.press("Escape")
    page.page.wait_for_selector("[data-test=palette]", state="detached")
    expect(page.page.locator("[data-test=refresh]")).to_be_focused()
