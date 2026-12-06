"""Launch Playwright's Chromium for the offline browser tests, and let the repository gate require it.

Without a browser the tests skip with the reason, so an ad-hoc ``pytest`` run and CI behave as before. The gate
(``scripts/verify_repo.sh``) sets ``BRICKSMITH_REQUIRE_BROWSER=1``: a missing browser then fails the test with the
reason and the fix instead of a silent skip. ``python -m tests.unit.browser_gate`` is the gate's preflight: it
launches Chromium once and exits 1 with the same message when it cannot.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Set to ``1`` by the gate: a Chromium that cannot launch fails the browser tests instead of skipping them.
REQUIRE_ENV = "BRICKSMITH_REQUIRE_BROWSER"
#: The gate's explicit opt-out: the browser tests skip, and the gate says so.
OPT_OUT_ENV = "BRICKSMITH_SKIP_BROWSER_TESTS"
#: The install command the messages name (``scripts/setup.sh`` runs it).
INSTALL = "uv run playwright install --only-shell chromium"


def required(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the gate asked for the browser tests to fail instead of skipping without Chromium."""
    return (os.environ if environ is None else environ).get(REQUIRE_ENV) == "1"


def unavailable(error: BaseException) -> str:
    """The one-line reason and the fixes, for a Chromium that could not launch."""
    reason = (str(error).strip().splitlines() or [type(error).__name__])[0]
    return (
        f"Playwright's Chromium is not available ({reason}); run `scripts/setup.sh` or `{INSTALL}`, "
        f"or opt out of the browser tests explicitly with {OPT_OUT_ENV}=1"
    )


def launch(driver: Any, error_type: type[BaseException]) -> Any:  # noqa: ANN401 - Playwright's driver and browser
    """Launch Chromium; on ``error_type`` fail under the gate's switch, skip otherwise, both with the reason."""
    try:
        return driver.chromium.launch()
    except error_type as error:
        message = unavailable(error)
        if required():
            pytest.fail(f"{message} (required by the gate: {REQUIRE_ENV}=1)", pytrace=False)
        pytest.skip(message)


def main() -> int:
    """The gate's preflight: 0 when Chromium launches, 1 with the reason and the fix when it does not."""
    from playwright.sync_api import Error, sync_playwright  # noqa: PLC0415 - only the preflight needs the driver

    with sync_playwright() as driver:
        try:
            driver.chromium.launch().close()
        except Error as error:
            sys.stderr.write(f"browser preflight: {unavailable(error)}\n")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
