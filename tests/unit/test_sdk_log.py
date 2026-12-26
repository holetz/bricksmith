"""The records of the Databricks SDK's logger are masked while the portal or the monitoring app runs."""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from bricksmith.app.server import create_app
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.sdk_log import LOGGERS, mask_sdk_log

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any

SECRET = "hunter2-invented"  # noqa: S105 - an invented value
TEXT = f"cannot open https://someone:{SECRET}@files.example/x"


@pytest.fixture
def unmasked_sdk_loggers() -> Iterator[None]:
    """Start and end with no mask on the SDK's loggers, so each test sees what it installs."""
    kept = {name: list(logging.getLogger(name).filters) for name in LOGGERS}
    for name in LOGGERS:
        logging.getLogger(name).filters.clear()
    yield
    for name, filters in kept.items():
        logging.getLogger(name).filters[:] = filters


@pytest.mark.usefixtures("unmasked_sdk_loggers")
def test_the_sdk_warning_about_the_hosts_metadata_is_masked_and_stays_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from tests.fixtures.jobs_api import JobsApi  # noqa: PLC0415 - skips this test alone without the SDK

    api = JobsApi({})

    def refused(_method: str, _url: str, _params: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        return 400, {"error_code": "INVALID_PARAMETER_VALUE", "message": TEXT}

    monkeypatch.setattr(api, "answer", refused)
    with caplog.at_level(logging.WARNING):
        api.client(monkeypatch)
    assert SECRET in caplog.text  # without the mask the SDK quotes the answer
    caplog.clear()
    mask_sdk_log()
    with caplog.at_level(logging.WARNING):
        api.client(monkeypatch)
    [record] = [r for r in caplog.records if "host metadata" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert SECRET not in caplog.text
    assert "someone:<redacted>@files.example" in record.getMessage()


@pytest.mark.usefixtures("unmasked_sdk_loggers")
@pytest.mark.parametrize("name", LOGGERS)
def test_every_logger_of_the_sdk_drops_the_text_of_an_exception(name: str, caplog: pytest.LogCaptureFixture) -> None:
    mask_sdk_log()
    mask_sdk_log()
    assert len(logging.getLogger(name).filters) == 1
    error = RuntimeError(TEXT)
    with caplog.at_level(logging.WARNING):
        logging.getLogger(name).warning("failed: %s", error, exc_info=error)
    [record] = caplog.records
    assert SECRET not in caplog.text
    assert record.exc_info is None
    assert "RuntimeError" in record.getMessage()


@pytest.mark.usefixtures("unmasked_sdk_loggers")
def test_an_ordinary_record_keeps_its_text(caplog: pytest.LogCaptureFixture) -> None:
    mask_sdk_log()
    with caplog.at_level(logging.WARNING):
        logging.getLogger("databricks.sdk").warning("Invalid azure workspace resource ID")
    assert [r.getMessage() for r in caplog.records] == ["Invalid azure workspace resource ID"]


def test_the_list_of_loggers_names_every_one_the_installed_sdk_creates() -> None:
    sdk = pytest.importorskip("databricks.sdk")
    root = Path(sdk.__file__).parent
    found = set()
    for path in root.rglob("*.py"):
        module = ".".join(("databricks.sdk", *path.relative_to(root).with_suffix("").parts)).removesuffix(".__init__")
        for argument in re.findall(r"getLogger\(([^)]*)\)", path.read_text(encoding="utf-8")):
            found.add(module if argument == "__name__" else argument.strip("\"'"))
    assert found
    assert found <= set(LOGGERS)


@pytest.mark.usefixtures("unmasked_sdk_loggers")
@pytest.mark.parametrize("server", ["portal", "app"])
def test_the_servers_install_the_mask(server: str, tmp_path: Path) -> None:
    if server == "portal":
        create_portal(
            Registry([]),
            project=tmp_path,
            config=PortalConfig(),
            allowed_hosts=("testserver",),
            session=Session("e" * 40),
        )
    else:
        create_app(lambda _token: {}, allowed_hosts=("testserver",))
    assert all(logging.getLogger(name).filters for name in LOGGERS)


def test_importing_the_library_leaves_the_sdks_logging_alone() -> None:
    code = (
        "import logging, bricksmith, bricksmith.portal.server, bricksmith.app.server\n"
        "assert not logging.getLogger('databricks.sdk').filters"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
