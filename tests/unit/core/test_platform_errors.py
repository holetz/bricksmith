"""SDK exceptions map to the stable platform error family without importing the SDK."""

from __future__ import annotations

import subprocess
import sys

import pytest

from bricksmith.errors import EXIT_CONFIG, EXIT_PLATFORM, ConfigError
from bricksmith.platform_errors import translate

MODULE = "databricks.sdk.errors.platform"


def _fake(name: str, *bases: type, module: str = MODULE) -> type:
    return type(name, bases or (Exception,), {"__module__": module})


DatabricksError = _fake("DatabricksError", module="databricks.sdk.errors.base")


@pytest.mark.parametrize(
    ("name", "code", "exit_code"),
    [
        ("PermissionDenied", "platform_permission_denied", EXIT_PLATFORM),
        ("NotFound", "platform_not_found", EXIT_PLATFORM),
        ("ResourceDoesNotExist", "platform_not_found", EXIT_PLATFORM),
        ("Unauthenticated", "platform_unauthenticated", EXIT_CONFIG),
        ("TooManyRequests", "platform_unavailable", EXIT_PLATFORM),
        ("TemporarilyUnavailable", "platform_unavailable", EXIT_PLATFORM),
        ("DeadlineExceeded", "platform_unavailable", EXIT_PLATFORM),
        ("ResourceExhausted", "platform_unavailable", EXIT_PLATFORM),
        ("InternalError", "platform_unavailable", EXIT_PLATFORM),
        ("SomethingNew", "platform_error", EXIT_PLATFORM),
    ],
)
def test_sdk_exception_maps_to_its_code(name: str, code: str, exit_code: int) -> None:
    error = _fake(name, DatabricksError)("boom")
    translated = translate(error)
    assert translated is not None
    assert translated.code == code
    assert translated.exit_code == exit_code
    assert translated.message == f"{name}: boom"
    assert translated.__cause__ is error


def test_authentication_failure_is_a_config_error() -> None:
    translated = translate(_fake("Unauthenticated", DatabricksError)("expired"))
    assert isinstance(translated, ConfigError)


def test_non_platform_exceptions_are_not_translated() -> None:
    assert translate(RuntimeError("bug")) is None
    assert translate(_fake("PermissionDenied", module="elsewhere")("nope")) is None


def test_importing_platform_errors_imports_no_databricks_module() -> None:
    code = "import sys, bricksmith.platform_errors\nassert not [m for m in sys.modules if m.startswith('databricks')]\n"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
