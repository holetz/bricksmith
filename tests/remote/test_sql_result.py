"""Live proof that a statement whose result the API splits into chunks is read whole and in order.

One read-only ``SELECT`` over generated rows on a serverless SQL warehouse: about 20 MB, below the API's 25 MiB limit
of an inline result. The API does not document the size of a chunk, so the test fails when the result comes in one.
Nothing is written to the workspace.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.stability.sql import SqlRunner

if TYPE_CHECKING:
    import pytest

    from bricksmith.clients import Clients

ROWS = 20_000
WIDTH = 1_000


def test_a_result_of_several_chunks_is_read_whole_and_in_order(
    remote_clients: Clients, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = remote_clients.workspace()
    found = [w for w in workspace.warehouses.list() if getattr(w, "enable_serverless_compute", False)]
    assert found, "the selected workspace has no serverless SQL warehouse"
    api, read = workspace.statement_execution, []
    fetch = api.get_statement_result_chunk_n

    def counted(statement_id: str, chunk_index: int) -> Any:  # noqa: ANN401 - an SDK response
        read.append(chunk_index)
        return fetch(statement_id, chunk_index)

    monkeypatch.setattr(api, "get_statement_result_chunk_n", counted)
    runner = SqlRunner(workspace, str(found[0].id), timeout_seconds=600)

    rows = runner.run(f"SELECT id, repeat('x', {WIDTH}) AS filler FROM range({ROWS}) ORDER BY id")  # noqa: S608

    sys.stderr.write(f"PROOF sql_result rows={len(rows)} chunks={len(read) + 1}\n")
    assert read, "the result came in one chunk: this run proves nothing about the others"
    assert [int(row["id"]) for row in rows] == list(range(ROWS))
