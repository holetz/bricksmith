---
type: how-to
title: "External inputs, connectors and volume artifacts"
description: "How to move small, bounded data between tasks and external inputs, SQL connectors and volume artifacts."
resource: "src/bricksmith/io/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# External inputs, connectors and volume artifacts

`bricksmith.io` moves small, bounded data between tasks and the outside world. It imports only the
standard library; drivers are chosen by the caller (`pip install 'bricksmith[postgres]'` adds
`psycopg`). Design record: [BS-09](https://github.com/holetz/bricksmith/blob/quenching/specs/archive/16.md).

## Declare external I/O

```python
from bricksmith.tasks import Task


class Pull(Task):
    external = "orders_src"
    external_sinks = ("orders_dst",)

    def run(self, ctx):
        table = ctx.read_external("orders_src")  # bricksmith.io.Table, bounded
        ctx.write_external("orders_dst", table)  # only declared sinks are accepted
```

Inputs are graph edges of kind `external`; sinks are the task's `external_sinks` attribute. `io_lineage(graph)` returns the
`in`/`out` links, and `PlanEntry.sinks` carries the sinks in the plan.

```python
resources = ExternalResources(
    sources={"orders_src": lambda: SqlSource(connector, "orders", columns=("id", "label"), bookmark_column="id")},
    sinks={"orders_dst": lambda: SqlSink(connector, "orders_copy", columns=("id", "label"))},
    limits=Limits(max_rows=100_000, max_bytes=64 * 2**20, batch_rows=1_000),
)
apply_plan(plan, graph, ..., externals=resources)  # also run_plan, apply_from_args, run_entrypoint
```

## SQL connector, secrets and errors

`SqlConnector(driver.connect, params, paramstyle="qmark"|"format", resolver=...)`. A parameter value
`secret:<scope>/<key>` is resolved inside `connect()` by the resolver
(`workspace_resolver(clients.secrets())`) and never stored, logged or reported; error text is
scrubbed and reports show `<secret-ref>`. Failures are `TransientIoError` (retried by `IoRetry`) or
`PermanentIoError` (never retried). Table and column names are validated identifiers.

## Credential chain

A credential may live in workspace secrets on a job and in the local keyring or an environment variable
on a laptop. `chain_resolver(*sources)` asks each source in the order given and the first one that has a
value answers; it is a resolver, so it goes wherever `workspace_resolver` does:

```python
from bricksmith.io import EnvSource, KeyringSource, SqlConnector, WorkspaceSource, chain_resolver

resolver = chain_resolver(WorkspaceSource(clients.secrets()), KeyringSource(), EnvSource())
connector = SqlConnector(driver.connect, {"password": "secret:app/db-password"}, resolver=resolver)
```

| Source | Where `secret:<scope>/<key>` is read | A miss |
|---|---|---|
| `WorkspaceSource(secrets_client)` | the workspace secret scope | a not-found error |
| `KeyringSource(service="bricksmith")` | the OS keyring, user name `<scope>/<key>` | no stored value |
| `EnvSource(prefix="BRICKSMITH_SECRET_")` | `BRICKSMITH_SECRET_<SCOPE>__<KEY>`, upper case, other characters as `_` | unset or empty |

Every value the chain returns is added to its `Redactor` (`chain.redactor`, or the one passed as
`redactor=`) before it is returned, so `redactor.scrub(text)` masks it. A source that fails (denied
access, no keyring backend, the `keyring` package missing) does not stop the chain; when no source
answers, `SecretError` names each source and its reason, never a value. `chain.which(ref)` names the
answering source. `KeyringSource` needs `pip install 'bricksmith[keyring]'`, imported on first use.

Store a local credential once and check which source answers it; the value is read from standard
input or a hidden prompt, never from an argument, and only the local keyring is written:

```bash
bricksmith credentials set app/db-password            # prompts, or: printf %s "$VALUE" | bricksmith credentials set app/db-password
bricksmith credentials which app/db-password          # "secret:app/db-password is answered by keyring"; exit 3 when none
bricksmith credentials which app/db-password --workspace   # ask workspace secrets first, through the selected context
bricksmith credentials delete app/db-password
```

`--service` picks another keyring service and `which --env-prefix` another variable prefix.

## Incremental transfer and replay

`resources.transfer("orders_src", "orders_dst", key="orders")` (or `transfer(...)`) reads rows
after the stored bookmark in batches, commits each batch with a ledger token in the sink's
transaction and records progress. The bookmark moves only after the whole transfer succeeds, so an
interrupted run leaves it unchanged and a rerun resumes and skips already committed batches.

| Situation | Outcome |
|---|---|
| Failure between batches | committed batches stay; rerun continues; no duplicates |
| Crash after sink commit, before progress save | rerun trims the already delivered rows |
| `max_rows` / `max_bytes` reached | stops cleanly (`truncated=True`), bookmark advances to what was delivered |
| First batch over `max_bytes` | `LimitExceededError` |

Limits of the guarantee: the bookmark column must be unique and increasing; a transfer is atomic
per batch, never across source, sink and bookmark store (no distributed transaction); a sink without
transactions gives at-least-once. Stores: `MemoryBookmarkStore`, `FileBookmarkStore(dir)` (works on
a volume path) or your own `BookmarkStore`.

## Volume artifacts

```python
store = ArtifactStore("catalog.schema.exports", files_api_client(clients))  # local: Files API
store = ArtifactStore("catalog.schema.exports", FilesystemVolumeClient())  # deployed: /Volumes
store.write("reports/summary.json", "{}")
store.read_text(...)
store.list("reports")
store.delete(...)
```

Volumes are named explicitly; several can share one schema and no naming per model is required.

### Large files, directories and the model layout

`read` and `write` stay bounded by `max_bytes`. A larger file moves through a stream: it is read and
written in 1 MiB chunks and never loaded whole, and the SHA-256 of the exact bytes moved comes back
with the byte count.

```python
sent = store.upload_file("exports/big.parquet", "/tmp/big.parquet")  # FileTransfer(path, size, sha256)
got = store.download_file("exports/big.parquet", "/tmp/copy.parquet")  # appears only when complete
assert sent.sha256 == got.sha256
store.mkdir("exports/2026/05")  # parents included
store.list("exports", recursive=True)  # names like 2026/05/a.csv, directories too
store.delete("exports", recursive=True)  # a non-empty directory needs recursive=True
```

A download lands in a temporary sibling and is renamed once the body is complete, so a failed
transfer leaves no partial file. Both shipped clients implement `StreamingVolumeClient`; a custom
`VolumeClient` that only has the byte methods keeps working for those and is refused clearly by the
streaming and directory calls.

A model task can ask for its three working directories with `ModelVolumePaths("scorecard")`:
`models/scorecard/tables`, `.../tracking` (temporary files of the tracking server) and
`.../artifacts`, from the model id and an optional prefix only. `paths.ensure(store, environment)`
creates them for a development environment (`free` and `dev` by default, `dev_environments=` to
change) and raises `ModelError` for any other, so a task never provisions a shared volume.
Paths must be relative, `/`-separated, without `..`, `.`, empty segments, backslashes or control
characters; reads and writes are capped by `max_bytes`.

## Materialization, checkpoints and exports (opt-in)

`Materializer(store, MaterializationPolicy(enabled=True, max_rows=..., max_files=...))` offers
`checkpoint/restore`, `export(fmt="csv"|"jsonl")` and `cleanup(run_id)`, all under
`<prefix>/<run_id>/`. Disabled by default.

| Capability | Local (SDK) | Databricks compute |
|---|---|---|
| Artifact I/O, checkpoints, exports | Files API client | `/Volumes` filesystem client |
| SQL connectors | any reachable database | needs outbound network (restricted on Free Edition) |
| Spark `cache`/`persist`/`checkpoint` | not provided | not provided (unavailable on serverless) |
| Directory removal by `cleanup` | not provided | not provided |
