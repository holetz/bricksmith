"""Publish: a plan that sends and writes nothing, then store, upload and poll the import over a fake client."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import UsageError
from bricksmith.portal.bi.powerbi import ImportState
from bricksmith.powerbi import artifacts
from bricksmith.powerbi.publish import PublishError, plan_publish, publish

if TYPE_CHECKING:
    from pathlib import Path


class FakeClient:
    def __init__(self, states: list[ImportState], workspace_id: str = "ws-1") -> None:
        self.workspace_id = workspace_id
        self.states = states
        self.uploads: list[tuple[str, bytes, str, str]] = []

    def upload(self, name: str, data: bytes, filename: str, conflict: str = "CreateOrOverwrite") -> str:
        self.uploads.append((name, data, filename, conflict))
        return "imp-1"

    def import_state(self, import_id: str) -> ImportState:
        assert import_id == "imp-1"
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


PUBLISHING = ImportState("imp-1", "Publishing")
DONE = ImportState("imp-1", "Succeeded", ("rep-1",), ("ds-1",))


@pytest.fixture
def pbix(tmp_path: Path) -> Path:
    path = tmp_path / "sales.pbix"
    path.write_bytes(b"report-bytes")
    return path


def test_the_plan_reads_the_file_and_writes_no_artifact(tmp_path: Path, pbix: Path) -> None:
    root = tmp_path / "artifacts"
    plan = plan_publish("ws-1", "Sales", pbix, artifact_root=root)
    assert plan.sha256 == hashlib.sha256(b"report-bytes").hexdigest()
    assert (plan.size, plan.conflict, plan.artifact_name, plan.artifact_version) == (
        12,
        "CreateOrOverwrite",
        "sales",
        1,
    )
    assert not plan.artifact_reused
    assert not root.exists()


def test_publish_stores_the_artifact_uploads_and_polls_to_success(tmp_path: Path, pbix: Path) -> None:
    root = tmp_path / "artifacts"
    client = FakeClient([PUBLISHING, PUBLISHING, DONE])
    clock = Clock()
    plan = plan_publish("ws-1", "Sales", pbix, conflict="Abort", artifact_root=root, artifact_name="sales-report")
    result = publish(client, plan, poll_seconds=2, sleep=clock.sleep, clock=clock)
    assert client.uploads == [("Sales", b"report-bytes", "sales.pbix", "Abort")]
    assert (result.state, result.reports, result.datasets) == ("Succeeded", ("rep-1",), ("ds-1",))
    assert result.artifact is not None
    assert result.artifact.version == 1
    assert artifacts.latest(root, "sales-report") == result.artifact
    assert clock.now == 4
    assert result.payload()["artifact"]["sha256"] == plan.sha256


def test_publish_without_an_artifact_root_only_uploads(pbix: Path) -> None:
    result = publish(FakeClient([DONE]), plan_publish("ws-1", "Sales", pbix))
    assert result.artifact is None
    assert result.payload()["artifact"] is None


def test_a_failed_import_raises_with_the_service_code(pbix: Path) -> None:
    client = FakeClient([ImportState("imp-1", "Failed", error="PackageNotValid")])
    with pytest.raises(PublishError, match="failed \\(PackageNotValid\\)"):
        publish(client, plan_publish("ws-1", "Sales", pbix))


def test_an_import_that_never_finishes_times_out(pbix: Path) -> None:
    clock = Clock()
    with pytest.raises(PublishError, match="did not finish within 10s"):
        publish(
            FakeClient([PUBLISHING]),
            plan_publish("ws-1", "Sales", pbix),
            poll_seconds=5,
            timeout_seconds=10,
            sleep=clock.sleep,
            clock=clock,
        )


def test_a_file_changed_after_the_plan_or_another_workspace_is_refused(pbix: Path) -> None:
    plan = plan_publish("ws-1", "Sales", pbix)
    with pytest.raises(UsageError, match="workspace"):
        publish(FakeClient([DONE], workspace_id="ws-2"), plan)
    pbix.write_bytes(b"edited")
    client = FakeClient([DONE])
    with pytest.raises(UsageError, match="changed after the plan"):
        publish(client, plan)
    assert client.uploads == []


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [({"conflict": "Replace"}, "conflict must be one of"), ({"name": " "}, "name is empty")],
)
def test_bad_plan_inputs_are_usage_errors(pbix: Path, kwargs: dict[str, str], message: str) -> None:
    name = kwargs.pop("name", "Sales")
    with pytest.raises(UsageError, match=message):
        plan_publish("ws-1", name, pbix, **kwargs)


def test_a_missing_file_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="not a file"):
        plan_publish("ws-1", "Sales", tmp_path / "absent.pbix")
