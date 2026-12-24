"""The glossary on Help in Chromium: each read outcome of ``docs/glossary.md``, the search and markup shown as text."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from bricksmith.portal import glossary
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.test_support import SupportHarness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "orchard"
pytestmark = pytest.mark.usefixtures("orchard")

TERMS = ["Bud", "Bark", "Graft", "Grain", "Pith", "Root", "Sap", "Scion", "Spur", "Stem", "Sucker"]
TEXT = "## Terms\n\n" + "".join(f"* **{t}** — what a {t.lower()} is.\n" for t in TERMS)
MARKUP = (
    "## Terms\n\n* **Graft** — <img src=x onerror=alert(1)> joins `num_loss_value` and num_loss_value, "
    "[here](javascript:alert(1)), [the guide](how-to/graft.md) or [the site](https://example.test/a).\n"
)


@pytest.fixture
def orchard(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[SupportHarness]:
    started = SupportHarness(tmp_path)
    text = getattr(request, "param", TEXT)
    if text is not None:
        path = started.project / glossary.PATH
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")
    started.start()
    yield started  # type: ignore[misc]
    started.stop()


def open_help(page: Page) -> None:
    page.sign_in("#/help")
    page.page.wait_for_selector("[data-test=entries]")


def test_the_terms_show_in_part_and_the_search_reaches_all_of_them(page: Page) -> None:
    open_help(page)
    card = page.page.locator(".glossary")
    terms = card.locator("[data-test=terms] li")
    expect(terms).to_have_count(9)
    expect(card.locator(".card-head")).to_contain_text("11 terms · docs/glossary.md")
    card.locator("[data-test=more-terms]").click()
    expect(terms).to_have_count(11)
    page.page.fill("[data-test=search]", "a sucker")
    expect(terms).to_have_count(1)
    expect(terms).to_contain_text("Sucker · what a sucker is.")
    page.page.fill("[data-test=search]", "zzz")
    expect(card.locator("[data-test=no-term]")).to_have_text("No term matches “zzz”.")
    page.page.fill("[data-test=search]", "")
    for _ in range(2):
        assert violations(page.page) == []
        page.page.click("[data-test=theme]")
    assert page.console == []


@pytest.mark.parametrize("orchard", [MARKUP], indirect=True)
def test_markup_is_text_and_only_a_web_address_is_a_link(page: Page) -> None:
    open_help(page)
    term = page.page.locator("[data-test=terms] li")
    expect(term).to_contain_text(
        "<img src=x onerror=alert(1)> joins num_loss_value and num_loss_value, here, the guide or the site."
    )
    expect(term.locator("img, em")).to_have_count(0)
    expect(term.locator("a")).to_have_count(1)
    expect(term.locator("a")).to_have_attribute("href", "https://example.test/a")
    assert page.console == []


@pytest.mark.parametrize("orchard", [None], indirect=True)
def test_with_no_file_the_card_says_why(page: Page) -> None:
    open_help(page)
    expect(page.page.locator("[data-test=no-glossary]")).to_contain_text("This project has no docs/glossary.md")


@pytest.mark.parametrize("orchard", ["## Terms\n"], indirect=True)
def test_a_file_with_no_term_says_so(page: Page) -> None:
    open_help(page)
    expect(page.page.locator("[data-test=no-term]")).to_contain_text(
        "No term was read from docs/glossary.md: a term is"
    )
    expect(page.page.locator(".glossary .card-head")).not_to_contain_text("0 term")


@pytest.mark.parametrize("orchard", ["## Terms\n\n* **Bud** — a shoot.\n* Sap\n"], indirect=True)
def test_an_entry_left_out_makes_the_count_a_floor(page: Page) -> None:
    open_help(page)
    card = page.page.locator(".glossary")
    expect(card.locator("[data-test=skipped]")).to_contain_text("1 entry of docs/glossary.md could not be read")
    expect(card.locator(".card-head")).to_contain_text("at least 1 term")
    page.page.fill("[data-test=search]", "sap")
    expect(card.locator("[data-test=no-term]")).to_have_text("No term that was read matches “sap”.")


@pytest.mark.parametrize("orchard", ["x" * (glossary.MAX_BYTES + 1)], indirect=True)
def test_a_file_too_large_says_so_and_the_screens_stay(page: Page) -> None:
    open_help(page)
    card = page.page.locator(".glossary")
    expect(card.locator("[data-test=error]")).to_contain_text("docs/glossary.md is larger than 256 KB")
    expect(page.page.locator("[data-test=entries] li").first).to_be_visible()


def test_a_refresh_that_fails_keeps_the_terms_and_says_so(page: Page, orchard: SupportHarness) -> None:
    open_help(page)
    expect(page.page.locator("[data-test=terms] li")).to_have_count(9)
    (orchard.project / glossary.PATH).write_text("x" * (glossary.MAX_BYTES + 1))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("docs/glossary.md is larger than 256 KB")
    expect(page.page.locator("[data-test=terms] li")).to_have_count(9)
