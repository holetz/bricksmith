---
type: how-to
title: "Platform knowledge"
description: "How to keep a versioned, offline store of Databricks platform changes with bricksmith platform: declare the release feeds, sync new entries into JSON Lines records, render monthly digests, list, show and search the store, and what the sync refuses."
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

## Scope

The store records what the platform announced. It does not decide what a change means for your project, and it does
not schedule the sync: run it when you want to know, and review the diff.
