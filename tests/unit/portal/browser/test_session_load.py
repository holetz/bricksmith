"""The portal session's first load: opened once more when it is lost to the tolerated network error, and only then.

Playwright cannot produce ``ERR_NETWORK_CHANGED``, so the tests abort a request with another error and name that one
as the tolerated error; the browser, the portal and its one-use link are the real ones.
"""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures import browser_session
from tests.fixtures.browser_session import FirstRenderRetried

if TYPE_CHECKING:
    from tests.fixtures.portal_browser import Page

SHELL = "/static/js/shell.js"


@pytest.fixture(autouse=True)
def _tolerate_a_disconnection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_session, "NETWORK_CHANGED", "net::ERR_INTERNET_DISCONNECTED")


def _break(page: Page, path: str, times: int, *, code: str = "internetdisconnected", status: int = 0) -> list[str]:
    """Abort the first ``times`` requests of ``path`` with ``code`` (or answer ``status``); one entry per request."""
    seen: list[str] = []

    def handle(route: Any) -> None:  # noqa: ANN401 - Playwright's route
        seen.append(route.request.url)
        if len(seen) > times:
            route.continue_()
        elif status:
            route.fulfill(status=status, body="")
        else:
            route.abort(code)

    page.page.route(f"**{path}*", handle)
    return seen


@pytest.mark.parametrize("path", [SHELL, "/auth"], ids=["a-module", "the-link-itself"])
def test_a_first_load_lost_once_is_opened_again_with_a_new_link(page: Page, path: str) -> None:
    seen = _break(page, path, 1)
    with pytest.warns(FirstRenderRetried, match="ERR_INTERNET_DISCONNECTED"):
        page.sign_in("#/queue")
    assert len(seen) == 2
    assert page.console == []  # the lost attempt's console went into the warning


def test_a_first_load_lost_twice_fails_with_the_evidence(page: Page) -> None:
    seen = _break(page, SHELL, 99)
    with pytest.raises(pytest.fail.Exception, match=r"did not render .*shell\.js net::ERR_INTERNET_DISCONNECTED"):  # noqa: SIM117
        with pytest.warns(FirstRenderRetried):
            page.sign_in()
    assert len(seen) == 2


@pytest.mark.parametrize("broken", [{"code": "connectionreset"}, {"status": 404}], ids=["another-error", "refused"])
def test_any_other_failure_of_the_first_load_is_not_retried(page: Page, broken: dict[str, Any]) -> None:
    seen = _break(page, SHELL, 99, **broken)
    with warnings.catch_warnings():
        warnings.simplefilter("error", FirstRenderRetried)
        with pytest.raises(pytest.fail.Exception, match="did not render"):
            page.sign_in()
    assert len(seen) == 1
