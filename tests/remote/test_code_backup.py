"""Workspace code backup on the selected workspace: a throwaway folder archived to a test-owned volume."""

from __future__ import annotations

import contextlib
import tarfile
import uuid
from typing import TYPE_CHECKING

import pytest

from bricksmith.clients import import_extra
from bricksmith.io import ArtifactStore, files_api_client
from bricksmith.ops import BackupConfig, SdkWorkspaceSource, plan_backup, run_backup
from bricksmith.preflight import _managed_volume_type

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext


@pytest.fixture
def code_folder(remote_clients: Clients) -> Iterator[str]:
    """Create a throwaway workspace folder with code, a binary and a hidden folder; delete it afterwards."""
    workspace_service = import_extra("databricks.sdk.service.workspace", "sdk")
    import_format, language = workspace_service.ImportFormat, workspace_service.Language

    workspace = remote_clients.workspace()
    me = workspace.current_user.me().user_name
    folder = f"/Users/{me}/bricksmith_backup_{uuid.uuid4().hex[:10]}"
    workspace.workspace.mkdirs(f"{folder}/.hidden")
    try:
        workspace.workspace.upload(f"{folder}/main.py", b"print('backup')\n", format=import_format.AUTO)
        workspace.workspace.upload(f"{folder}/data.bin", b"\x00\x01", format=import_format.AUTO)
        workspace.workspace.upload(f"{folder}/.hidden/tool.py", b"x = 1\n", format=import_format.AUTO)
        workspace.workspace.upload(
            f"{folder}/flow",
            b"# Databricks notebook source\nvalue = 41 + 1\n",
            format=import_format.SOURCE,
            language=language.PYTHON,
        )
        yield folder
    finally:
        workspace.workspace.delete(folder, recursive=True)


@pytest.fixture
def backup_volume(remote_context: ExecutionContext, remote_clients: Clients, test_schema: str) -> Iterator[str]:
    """Create a managed volume in the test schema; the schema fixture verifies nothing is left."""
    name = f"{remote_context.catalog}.{test_schema}.code_backups"
    workspace = remote_clients.workspace()
    workspace.volumes.create(
        catalog_name=remote_context.catalog or "",
        schema_name=test_schema,
        name="code_backups",
        volume_type=_managed_volume_type(),
    )
    try:
        yield name
    finally:
        with contextlib.suppress(Exception):  # the schema teardown verifies what is left
            workspace.volumes.delete(name)


def test_backup_archives_code_only(
    code_folder: str, backup_volume: str, remote_clients: Clients, tmp_path: Path
) -> None:
    source = SdkWorkspaceSource(remote_clients.workspace())
    client = files_api_client(remote_clients)
    config = BackupConfig(folders=(code_folder,), volume=backup_volume, prefix="proof")
    name = code_folder.rsplit("/", 1)[-1]

    preview = plan_backup(source, config, date="2026-12-06")
    assert [item.member for item in preview.folders[0].selected] == ["flow.py", "main.py"]
    reasons = {s.path.rsplit("/", 1)[-1]: s.reason for s in preview.folders[0].skipped}
    assert reasons == {".hidden": "hidden", "data.bin": "extension"}
    store = ArtifactStore(backup_volume, client)
    assert not store.exists("proof")

    report = run_backup(source, client, config, date="2026-12-06")
    folder = report.folders[0]
    assert folder.state == "written"
    local = tmp_path / "backup.tgz"
    transfer = store.download_file(f"proof/2026-12-06/{name}.tgz", local)
    assert transfer.sha256 == folder.sha256
    with tarfile.open(local, "r:gz") as archive:
        assert archive.getnames() == [f"{name}/flow.py", f"{name}/main.py"]
        notebook = archive.extractfile(f"{name}/flow.py")
        assert notebook is not None
        assert b"value = 41 + 1" in notebook.read()
    store.delete("proof", recursive=True)
    assert not store.exists("proof")
