"""What the two browser harnesses share: a page whose console and requests are recorded, and its first load.

``ERR_NETWORK_CHANGED`` is what Chromium reports when the runner's interfaces change. It is a transport failure, not a
behaviour of the page: its console line is left out when a failed request explains it, and a first load lost to it is
opened once more.
"""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

NETWORK_CHANGED = "net::ERR_NETWORK_CHANGED"
NETWORK_CHANGED_LINE = f"error: Failed to load resource: {NETWORK_CHANGED}"

#: The charts inside the element of a selector that are not drawn yet, by name. A screen writes its words first and
#: builds its chart after them, so words on the page say nothing of the chart. Drawn is: it has its option and its
#: canvas, in the colours of the theme of now.
UNDRAWN = """(within) => [...document.querySelectorAll(`${within} .chart[role=img]`)].filter((host) => {
  const chart = window.echarts.getInstanceByDom(host), option = chart && chart.getOption();
  const muted = getComputedStyle(host).getPropertyValue("--muted").trim();
  return !option || !host.querySelector("canvas") || option.xAxis[0].axisLabel.color !== muted;
}).map((host) => `the chart ${host.dataset.test}`)"""


def wait_for_charts(page: Any, within: str) -> None:  # noqa: ANN401 - Playwright's page
    """Wait until ``within`` shows a chart and every chart inside it is drawn; read a chart only after this."""
    page.wait_for_selector(f"{within} .chart[role=img]")
    page.wait_for_function(f"(within) => !({UNDRAWN})(within).length", arg=within)


class FirstRenderRetried(UserWarning):
    """The first render was lost to a transport failure and the page was opened once more."""


class TransportErrorIgnored(UserWarning):
    """A console ``ERR_NETWORK_CHANGED`` explained by a failed request was left out of a session's ``console``."""


class RecordedSession:
    """A page with its console, its failed requests and its refused responses recorded."""

    def __init__(self, context: Any) -> None:  # noqa: ANN401 - Playwright's browser context
        """Listen to the console, the page errors, the requests that failed and the refused responses."""
        self.context, self.page = context, context.new_page()
        page = self.page
        self._console: list[str] = []
        self._noted = 0  # how many transport console errors already went into a warning
        self.failed: list[tuple[str, str]] = []  # (url, transport error) of every request that got no response
        self.refused: list[tuple[str, int]] = []  # (url, status) of every response with status 400 or more
        page.on(
            "console", lambda m: self._console.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None
        )
        page.on("pageerror", lambda e: self._console.append(f"pageerror: {e}"))
        page.on("requestfailed", lambda r: self.failed.append((r.url, r.failure or "")))
        page.on("response", lambda r: self.refused.append((r.url, r.status)) if r.status >= 400 else None)

    @property
    def console(self) -> list[str]:
        """The console errors and warnings, without the ``ERR_NETWORK_CHANGED`` a failed request of the page explains.

        Only the exact console line of :data:`NETWORK_CHANGED_LINE` is left out, one per request that failed with
        :data:`NETWORK_CHANGED`, and a :class:`TransportErrorIgnored` warning names what was left out.
        """
        budget = sum(error == NETWORK_CHANGED for _, error in self.failed)
        kept: list[str] = []
        ignored = 0
        for line in self._console:
            if line == NETWORK_CHANGED_LINE and ignored < budget:
                ignored += 1
            else:
                kept.append(line)
        if ignored > self._noted:
            self._noted = ignored
            warnings.warn(TransportErrorIgnored(f"left out {ignored} x {NETWORK_CHANGED_LINE!r}"), stacklevel=2)
        return kept

    def load(
        self,
        url: str,
        go: Callable[[int], object],
        *,
        rendered: str,
        transport: Callable[[str, str], bool],
        go_errors: tuple[type[Exception], ...] = (),
    ) -> None:
        """Run ``go`` until ``rendered`` matches; run it once more when only ``transport`` failures lost the render.

        ``go`` takes the attempt (0, then 1), ``transport`` a failed request's URL and error. An error of
        ``go_errors`` raised by ``go`` is judged like a page that did not render.
        """
        lost = ""
        for attempt in (0, 1):
            console, failed, refused, noted = len(self._console), len(self.failed), len(self.refused), self._noted
            error = None
            try:
                go(attempt)
                if self.page.locator(rendered).count():
                    return
            except go_errors as raised:
                error = raised
            self.page.wait_for_load_state("networkidle")  # the failure events reach this side before they are read
            evidence = self._evidence(console, failed, refused)
            again = (
                len(self.failed) > failed
                and all(transport(u, e) for u, e in self.failed[failed:])
                and len(self.refused) == refused
                and not any(c.startswith("pageerror") for c in self._console[console:])
            )
            if attempt or not again:
                if error:
                    raise error
                pytest.fail(f"the page at {url} did not render ({lost}{evidence})", pytrace=False)
            lost = f"first attempt: {evidence}; again: "
            warnings.warn(FirstRenderRetried(f"opened {url} again: {evidence}"), stacklevel=3)
            del self._console[console:], self.failed[failed:], self.refused[refused:]
            self._noted = noted

    def _evidence(self, console: int, failed: int, refused: int) -> str:
        """The failed requests, the refused responses and the console of one attempt, on one line."""
        lost = [f"{urlsplit(u).path} {error}" for u, error in self.failed[failed:]]
        said_no = [f"{urlsplit(u).path} {status}" for u, status in self.refused[refused:]]
        return f"failed requests: {lost}; refused responses: {said_no}; console: {self._console[console:]}"
