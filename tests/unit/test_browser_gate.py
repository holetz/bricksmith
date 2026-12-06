"""The browser tests skip without Chromium, except under the gate's switch, where they fail with the reason."""

from __future__ import annotations

import pytest

from tests.unit import browser_gate


class LaunchError(Exception):
    """Stands for Playwright's ``Error``."""


class Chromium:
    """A browser type whose launch fails with ``error``, or returns ``launched``."""

    def __init__(self, error: Exception | None = None) -> None:
        """Remember what the launch does."""
        self.error, self.launched = error, object()

    def launch(self) -> object:
        """Fail with the error when there is one."""
        if self.error is not None:
            raise self.error
        return self.launched


class Driver:
    """A Playwright driver with one Chromium."""

    def __init__(self, chromium: Chromium) -> None:
        """Hold the browser type."""
        self.chromium = chromium


MISSING = LaunchError("BrowserType.launch: Executable doesn't exist at /cache/chromium_headless_shell\nmore detail")


def test_launch_returns_the_browser() -> None:
    chromium = Chromium()
    assert browser_gate.launch(Driver(chromium), LaunchError) is chromium.launched


def test_missing_browser_skips_with_the_reason_without_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(browser_gate.REQUIRE_ENV, raising=False)
    with pytest.raises(pytest.skip.Exception) as skipped:
        browser_gate.launch(Driver(Chromium(MISSING)), LaunchError)
    message = str(skipped.value)
    assert "Executable doesn't exist" in message
    assert "more detail" not in message
    assert browser_gate.INSTALL in message


def test_missing_browser_fails_with_the_reason_under_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(browser_gate.REQUIRE_ENV, "1")
    with pytest.raises(pytest.fail.Exception) as failed:
        browser_gate.launch(Driver(Chromium(MISSING)), LaunchError)
    message = str(failed.value)
    assert "Executable doesn't exist" in message
    assert "scripts/setup.sh" in message
    assert f"{browser_gate.OPT_OUT_ENV}=1" in message


def test_other_errors_propagate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(browser_gate.REQUIRE_ENV, "1")
    with pytest.raises(RuntimeError):
        browser_gate.launch(Driver(Chromium(RuntimeError("boom"))), LaunchError)


@pytest.mark.parametrize(("value", "expected"), [("1", True), ("0", False), ("", False), (None, False)])
def test_only_the_value_one_requires_the_browser(value: str | None, expected: bool) -> None:  # noqa: FBT001
    environ = {} if value is None else {browser_gate.REQUIRE_ENV: value}
    assert browser_gate.required(environ) is expected


def test_an_empty_error_still_names_a_reason() -> None:
    assert "(LaunchError)" in browser_gate.unavailable(LaunchError())
