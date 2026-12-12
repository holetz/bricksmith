"""Publishing an issued document version to a volume (``/Volumes`` client on a temporary root)."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.documents import Finding, parse_document
from bricksmith.documents.publish import plan_publish, publish
from bricksmith.io.volumes import ArtifactStore, FilesystemVolumeClient
from tests.unit.documents.gitrepo import document

if TYPE_CHECKING:
    from pathlib import Path

SHA = "b" * 40
ROOT = "/Volumes/cat/sch/vol"


@pytest.fixture
def publish_store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore("cat.sch.vol", FilesystemVolumeClient(tmp_path / "volumes"))


def _file(tmp_path: Path, *, status: str = "issued", body: str = "Text.\n") -> Path:
    path = tmp_path / "src" / "runbook.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(document([f"src/a.py@{SHA}:1-2"], status=status, version="2.1", body=body), encoding="utf-8")
    return path


def test_plan_writes_nothing_and_apply_stores_file_and_manifest(tmp_path: Path, publish_store: ArtifactStore) -> None:
    doc = parse_document(_file(tmp_path))
    plan = plan_publish(doc, publish_store, revision="c" * 40, prefix="docs/released")
    assert plan.action == "write"
    assert plan.file == f"{ROOT}/docs/released/runbook/2.1/runbook.md"
    assert plan.manifest_file == f"{ROOT}/docs/released/runbook/2.1/manifest.json"
    assert not (tmp_path / "volumes").exists()

    assert publish(plan, doc, publish_store).action == "write"
    assert publish_store.read("docs/released/runbook/2.1/runbook.md") == doc.raw
    manifest = publish_store.read_json("docs/released/runbook/2.1/manifest.json")
    assert manifest == {
        "id": "runbook",
        "version": "2.1",
        "status": "issued",
        "owner": "team",
        "sources": [f"src/a.py@{SHA}:1-2"],
        "file": "runbook.md",
        "sha256": hashlib.sha256(doc.raw).hexdigest(),
        "revision": "c" * 40,
    }


def test_same_bytes_again_are_unchanged_and_other_bytes_refused(tmp_path: Path, publish_store: ArtifactStore) -> None:
    doc = parse_document(_file(tmp_path))
    publish(plan_publish(doc, publish_store, revision="r"), doc, publish_store)
    again = plan_publish(doc, publish_store, revision="r2")
    assert (again.action, publish(again, doc, publish_store).action) == ("unchanged", "unchanged")
    assert json.loads(publish_store.read_text("documents/runbook/2.1/manifest.json"))["revision"] == "r"

    edited = parse_document(_file(tmp_path, body="Edited without a new version.\n"))
    plan = plan_publish(edited, publish_store, revision="r3")
    assert plan.action == "refused"
    assert "already published with different content" in plan.reason
    assert publish(plan, edited, publish_store) is plan
    assert publish_store.read("documents/runbook/2.1/runbook.md") == doc.raw


def test_missing_manifest_is_completed_without_rewriting_the_file(tmp_path: Path, publish_store: ArtifactStore) -> None:
    doc = parse_document(_file(tmp_path))
    publish_store.write("documents/runbook/2.1/runbook.md", doc.raw)
    plan = plan_publish(doc, publish_store, revision="r")
    assert (plan.action, plan.write_file) == ("write", False)
    publish(plan, doc, publish_store)
    assert publish_store.exists("documents/runbook/2.1/manifest.json")


@pytest.mark.parametrize("status", ["draft", "review", "superseded"])
def test_only_issued_documents_are_published(tmp_path: Path, publish_store: ArtifactStore, status: str) -> None:
    plan = plan_publish(parse_document(_file(tmp_path, status=status)), publish_store, revision="r")
    assert plan.action == "refused"
    assert f"status is {status}" in plan.reason


def test_findings_refuse_the_document(tmp_path: Path, publish_store: ArtifactStore) -> None:
    doc = parse_document(_file(tmp_path))
    finding = Finding(doc.path.as_posix(), "changed", f"src/a.py@{SHA}:1-2", "changed")
    plan = plan_publish(doc, publish_store, revision="r", findings=[finding])
    assert plan.action == "refused"
    assert "changed src/a.py" in plan.reason
    assert plan.as_dict()["action"] == "refused"


def test_front_matter_findings_refuse_even_when_not_passed(tmp_path: Path, publish_store: ArtifactStore) -> None:
    path = tmp_path / "broken.md"
    path.write_text('+++\nstatus = "issued"\nowner = "o"\nsources = []\n+++\n', encoding="utf-8")
    plan = plan_publish(parse_document(path), publish_store, revision="r")
    assert (plan.action, plan.write_file) == ("refused", False)
    assert "version version" in plan.reason
    assert publish(plan, parse_document(path), publish_store) is plan
    assert not (tmp_path / "volumes").exists()


def test_other_file_name_for_a_published_version_is_refused_and_writes_nothing(
    tmp_path: Path, publish_store: ArtifactStore
) -> None:
    doc = parse_document(_file(tmp_path))
    publish(plan_publish(doc, publish_store, revision="r"), doc, publish_store)

    renamed = tmp_path / "src" / "other.md"
    text = doc.raw.decode("utf-8").replace('version = "2.1"', 'id = "runbook"\nversion = "2.1"')
    renamed.write_text(text, encoding="utf-8")
    other = parse_document(renamed)
    plan = plan_publish(other, publish_store, revision="r2")
    assert (plan.id, plan.version) == (doc.id, doc.version)
    assert plan.action == "refused"
    assert "already published as a different file" in plan.reason
    assert publish(plan, other, publish_store) is plan
    assert not publish_store.exists("documents/runbook/2.1/other.md")
