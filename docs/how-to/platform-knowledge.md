---
type: how-to
title: "Platform knowledge"
description: "How to keep a versioned, offline store of Databricks platform changes with bricksmith platform: declare the release feeds, sync, render, list and search the store, derive the platform surface your project uses, report the impact of releases on it and triage findings."
resource: "src/bricksmith/platformkb/**"
timestamp: "2026-12-11T19:10:00-03:00"
audience: both
authority: current
---

# Platform knowledge

Databricks changes weekly, and a project only learns of a change when something breaks. `bricksmith platform` keeps
what the public release feeds say as plain files in your project: dated, diffable and reviewed in pull requests like
any other change. The store holds a title, a link, the dates, the categories and a short excerpt of each entry, never
the full note; the link is where the text lives.

## Configure

The `[platform]` table is optional. Without it the store is `platform/` under the project and the sources are the
release-notes feed of AWS plus the release feeds of the Python SDK and the CLI.

```toml
[platform]
dir = "platform"        # the store directory, relative to the file holding the table
cloud = "aws"           # aws or gcp: selects the default release-notes feed

[[platform.sources]]    # optional: replaces the default sources
name = "databricks-docs"
url = "https://docs.databricks.com/aws/en/feed.xml"
kind = "rss"            # rss or atom
```

`--config <file>` reads the table from another TOML file and resolves `dir` against that file's folder, which lets a
repository without a `bricksmith.toml` at its root keep the store next to its docs. A source URL must be `https`.

## Sync

```bash
uv run bricksmith platform sync                          # every declared source
uv run bricksmith platform sync --source databricks-cli  # one source
uv run bricksmith platform sync --from-file feed.xml --source notes --kind rss   # a saved feed, no network
```

`sync` is the only command that reads the network: one HTTPS GET per source, no redirect followed, a 20-second timeout,
a 30 MB cap and a `bricksmith/<version>` user agent that carries no project or user identity. It appends the entries the
store does not hold and reports new, known and refused counts per source.

Records live in `<dir>/records/<yyyy>/<mm>.jsonl`, one per line with sorted keys, ordered by publication date and then
id. The id is the first 16 hex digits of the SHA-256 of the source and the feed's `guid`. A record is never rewritten:
running the sync twice changes no byte, and an entry whose text changed in the feed keeps its stored record.

Each record carries a release `stage` read from the title and categories:

| Stage | Read from |
| --- | --- |
| `coming` | the `whatscoming` category |
| `public-preview`, `private-preview` | "(Public Preview)", "(Private Preview)" |
| `beta` | "(Beta)" |
| `ga` | "is generally available" |
| `unspecified` | none of the above |

A Databricks Runtime entry also carries `runtime`, the version its title names.

### What the sync refuses

A feed with a `DOCTYPE` or an entity declaration, a body over the cap, a non-HTTPS URL, a redirect, malformed XML or a
root that does not match the declared kind fails the whole sync with a `validation_error` (exit 4) and writes nothing.
An item that cannot be used, such as one with no date, no title or a non-HTTPS link, is counted as refused with its
reason and the rest of the feed is still appended.

## Render, list, show, search

```bash
uv run bricksmith platform render --frontmatter   # digest/<yyyy>-<mm>.md and index.md
uv run bricksmith platform list --stage beta --month 2026-12
uv run bricksmith platform show <id or prefix>
uv run bricksmith platform search "attributed cost"
```

These read the store files only; none needs the network. `render` writes one digest per month, entries grouped by
stage and then category, and an index; its output is deterministic for a given store. `--frontmatter` adds the front
matter a knowledge bundle requires to each digest. Every command takes `--json`.

## Surface

The surface is the list of platform things your project depends on. It is the manifest the library ships (system
tables, SDK methods and features bricksmith itself uses, each naming the modules that use it), plus the items you watch,
plus one `runtime` item per distinct `spark_version` of your declared job clusters.

```toml
[[platform.watch]]
id = "serverless-gpu"
kind = "feature"          # system-table, rest-path, sdk-method, feature or runtime (default: feature)
stage = "ga"              # the stage you assume (default: ga)
terms = ["serverless gpu"]
used_by = ["my_project.train"]
```

```bash
uv run bricksmith platform surface          # the full surface, with who uses each item
uv run bricksmith platform surface --json
```

## Impact

```bash
uv run bricksmith platform impact                   # stored records of the last 30 days against the surface
uv run bricksmith platform impact --since 2026-11-01
uv run bricksmith platform impact --window-days 90 --json
```

A record matches an item when a `terms` phrase appears, case-insensitively and as a whole phrase, in the record's
title, categories or excerpt. The match is deliberately simple and over-reports; triage is how you close a false hit.
Each finding has a class, a severity and a code, and lists the record, the surface item and the modules in `used_by`:

| Code | Class | Rule | Severity |
| --- | --- | --- | --- |
| `PK001` | `deprecation` | deprecation, end of support, removal or retirement wording on a surface term | high |
| `PK002` | `behavior-change` | "breaking", "no longer", "now requires" or similar wording on a surface term | high |
| `PK003` | `stage-change` | the record's stage differs from the stage the item assumes | medium |
| `PK004` | `coming` | an upcoming (`whatscoming`) record that names a surface term | medium |
| `PK005` | `runtime` | a Databricks Runtime newer than every runtime your jobs declare | low |
| `PK006` | `mention` | a surface term mentioned with none of the above | low |

`impact` reads the store only and needs no network. It exits 4 (`validation_error`) while an untriaged high finding
remains, so it can gate a pipeline; otherwise it exits 0.

## Triage

A finding is settled once, in `<dir>/triage.jsonl`, one line per record and item with a decision, a note and a date.
Commit it with the code: the file is the review trail.

```bash
uv run bricksmith platform impact --ack <record id> --note "no cluster uses it"            # decision: ack
uv run bricksmith platform impact --ack <record id> --decision action --note "spec 123"    # a change is planned
uv run bricksmith platform impact --ack-all-before 2026-11-01                              # clear an old backlog
```

`--ack` needs `--note`. A settled pair leaves the exit decision and is listed under "triaged" in the report. A triage
line is never rewritten; a later finding for another record is new.

## Check it on a schedule

The `platform-impact` routine runs the same report through the routines runner (see [routines](routines.md)). It
returns `failed` on an untriaged high finding, `attention` on lower ones, and `unknown` when the store is empty or its
newest record is older than `stale_days` (14), so a store nobody syncs does not read as healthy. Options under
`[routines.platform-impact] options` are `window_days` (30) and `stale_days` (14).

## Scope

The store records what the platform announced, and the impact report matches those records to what your project
declares and derives. It does not read your code beyond that surface, so an item you never list is never reported. It
does not schedule the sync: run `platform sync` when you want to know, or from your own scheduler, and review the diff.
