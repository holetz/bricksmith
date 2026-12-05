"""The proof's screenshot mask and leak guard, on a static page (no workspace, no portal)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures import portal_proof

if TYPE_CHECKING:
    from collections.abc import Iterator

playwright_sync = pytest.importorskip("playwright.sync_api", reason="playwright is not installed (dev group)")

HOST = "https://dbc-0000.cloud.databricks.com"
JOB_ID = "987654321012345"


@pytest.fixture(scope="module")
def chromium() -> Iterator[Any]:
    """One Chromium for the module; skip with the reason when it cannot start."""
    with playwright_sync.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except playwright_sync.Error as error:
            pytest.skip(f"Playwright's Chromium is not available ({str(error).splitlines()[0]})")
        yield browser
        browser.close()


def _page(chromium: Any, project: Path) -> Any:  # noqa: ANN401
    page = chromium.new_page()
    page.set_content(
        f"<footer>project {project}</footer><pre>root = '{project}/bricksmith.toml' on {HOST}</pre>"
        f"<input value='{project}'><p title='{project}'>warehouse abc123</p>"
    )
    return page


def test_mask_removes_the_project_path_and_host_but_keeps_the_warehouse(chromium: Any, tmp_path: Path) -> None:  # noqa: ANN401
    page = _page(chromium, tmp_path / "proof-project")
    portal_proof.mask_and_check(page, tmp_path / "proof-project", HOST)
    text = page.evaluate(portal_proof.READ_JS)
    assert "/project/bricksmith.toml" in text
    assert "workspace.example" in text
    assert "warehouse abc123" in text
    assert str(tmp_path) not in text


def test_the_guard_refuses_a_page_that_still_leaks(chromium: Any, tmp_path: Path) -> None:  # noqa: ANN401
    page = _page(chromium, tmp_path / "proof-project")
    page.set_content("<p>mail someone@example.com</p>")
    with pytest.raises(AssertionError, match="local details"):
        portal_proof.mask_and_check(page, tmp_path / "proof-project", HOST)


def test_leaks_names_the_home_directory(tmp_path: Path) -> None:
    assert str(Path.home()) in portal_proof.leaks(f"in {Path.home()}/x", tmp_path)


def test_mask_replaces_an_object_id_and_the_guard_refuses_it_unmasked(chromium: Any, tmp_path: Path) -> None:  # noqa: ANN401
    project = tmp_path / "proof-project"
    page = chromium.new_page()
    page.set_content(f"<td>job {JOB_ID}</td><code>databricks jobs run-now {JOB_ID}</code>")
    portal_proof.mask_and_check(page, project, HOST, [JOB_ID])
    text = page.evaluate(portal_proof.READ_JS)
    assert JOB_ID not in text
    assert f"run-now {portal_proof.NEUTRAL_ID}" in text
    assert JOB_ID in portal_proof.leaks(f"job {JOB_ID}", project, ids=[JOB_ID])


def _synthetic(project: Path) -> dict[str, Any]:
    return {
        "panels": {
            "jobs": {"reason": f"read {project}/x on {HOST} job {JOB_ID}", "text": [f"{project}", f"run {JOB_ID}"]},
            "ok": {"state": "ready", "count": 3},
        },
        f"{project}": True,
    }


def test_publish_results_masks_path_host_and_job_id(tmp_path: Path) -> None:
    project = tmp_path / "proof-project"
    out = tmp_path / "results.json"
    portal_proof.publish_results(_synthetic(project), out, project, HOST, [JOB_ID])
    text = out.read_text(encoding="utf-8")
    assert not portal_proof.leaks(text, project, HOST, [JOB_ID])
    assert "/project/x on https://workspace.example" in text
    assert f"job {portal_proof.NEUTRAL_ID}" in text
    assert '"count": 3' in text


def test_publish_results_refuses_a_leak_the_mask_cannot_fix_and_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "results.json"
    with pytest.raises(AssertionError, match="not published"):
        portal_proof.publish_results({"reason": "mail someone@example.com"}, out, tmp_path / "p", HOST, [JOB_ID])
    assert not out.exists()
