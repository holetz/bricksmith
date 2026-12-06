"""Run search and run deletion on the selected workspace: find runs by tags, delete them, leave nothing behind.

Version deletion is not exercised here: Unity Catalog registration is unavailable on Free Edition, so the fake-client
tests in ``tests/unit/mlops/test_store_runs.py`` carry it.
"""
# ruff: noqa: PT018 - dense assertions on hand-derived values

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from bricksmith.mlops.store import TAG_REGISTERED, ModelStore

if TYPE_CHECKING:
    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext


def test_find_runs_by_tags_and_delete_them(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str
) -> None:
    me = remote_clients.workspace().current_user.me().user_name  # type: ignore[attr-defined]
    token = uuid.uuid4().hex[:12]
    experiment = f"/Users/{me}/bricksmith_runs_{token}"
    store = ModelStore.from_clients(remote_clients)
    client = store.client
    try:
        experiment_id = store.experiment_id(experiment)
        made = []
        for tags in ({"m": token, "s": "x"}, {"m": token, "s": "x"}, {"m": token, "s": "y"}):
            run = client.create_run(experiment_id, tags=tags)
            client.set_terminated(run.info.run_id, "FINISHED")
            made.append(run.info.run_id)

        found = store.find_runs(experiment, m=token, s="x")
        assert sorted(found) == sorted(made[:2])
        assert store.find_runs(experiment, m=token) and len(store.find_runs(experiment, m=token)) == 3

        # The registered names a run records are read; a model that does not exist holds no version to drop.
        absent = f"{remote_context.catalog}.{test_schema}.absent_{token}"
        client.set_tag(found[0], TAG_REGISTERED, absent)
        assert store.delete_run(found[0]) == []
        assert store.delete_run(found[1], names=[absent]) == []
        assert store.find_runs(experiment, m=token, s="x") == []
        assert store.find_runs(experiment, m=token) == [made[2]]
        assert store.delete_run(f"missing{token}") == []
    finally:
        store.delete_experiment(experiment)
    assert store.find_runs(experiment, m=token) == []
