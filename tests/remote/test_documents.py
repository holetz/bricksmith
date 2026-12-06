"""Publishing a versioned document to a test-owned managed volume on the selected workspace."""

from __future__ import annotations

import contextlib
import hashlib
from typing import TYPE_CHECKING

import pytest

from bricksmith.documents import parse_document
from bricksmith.documents.citations import Git, check_documents
from bricksmith.documents.publish import plan_publish, publish
from bricksmith.io import ArtifactStore, files_api_client
from bricksmith.preflight import _managed_volume_type
from tests.unit.documents.gitrepo import Repo, document

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext


@pytest.fixture
def released(remote_context: ExecutionContext, remote_clients: Clients, test_schema: str) -> Iterator[str]:
    """Create one managed volume in the test schema; the schema fixture verifies nothing is left."""
    catalog = remote_context.catalog or ""
    workspace = remote_clients.workspace()
    workspace.volumes.create(
        catalog_name=catalog, schema_name=test_schema, name="released", volume_type=_managed_volume_type()
    )
    name = f"{catalog}.{test_schema}.released"
    try:
        yield name
    finally:
        with contextlib.suppress(Exception):  # the schema teardown verifies what is left
            workspace.volumes.delete(name)


def test_issued_version_is_published_once(released: str, remote_clients: Clients, tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    repo.write("src/job.py", "first\nsecond\n")
    sha = repo.commit()
    path = repo.write("docs/runbook.md", document([f"src/job.py@{sha}:1-2"], version="1.0"))
    head = repo.commit()
    doc = parse_document(path)
    git = Git(repo.root)
    findings = check_documents(git, [doc])
    assert findings == []
    store = ArtifactStore(released, files_api_client(remote_clients))

    preview = plan_publish(doc, store, revision=head, findings=findings)
    assert preview.action == "write"
    assert not store.exists("documents/runbook/1.0/runbook.md")

    publish(preview, doc, store)
    assert store.read("documents/runbook/1.0/runbook.md") == doc.raw
    manifest = store.read_json("documents/runbook/1.0/manifest.json")
    assert isinstance(manifest, dict)
    assert (manifest["sha256"], manifest["revision"]) == (hashlib.sha256(doc.raw).hexdigest(), head)

    assert plan_publish(doc, store, revision=head).action == "unchanged"
    repo.write("docs/runbook.md", path.read_text(encoding="utf-8") + "Edited.\n")
    refused = plan_publish(parse_document(path), store, revision=head)
    assert refused.action == "refused"
    assert store.read("documents/runbook/1.0/runbook.md") == doc.raw
