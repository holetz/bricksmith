Idempotent retrain: `ModelStore.find_runs(experiment, **tags)` returns the active runs whose tags equal every given
value, newest first, and `ModelStore.delete_run(run_id, drop_versions=True, names=())` deletes a stale run together
with the versions registered from it, refusing a version that carries an alias. `create_version` records each
registered name on its run (`bricksmith_registered_models`), because Unity Catalog cannot search versions by run.
See [Models](docs/how-to/models.md#idempotent-retrain).
