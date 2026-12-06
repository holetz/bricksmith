---
type: how-to
title: "Versioned documents traceable to code"
description: "How to give a Markdown document a version, status, owner and sources, check its citations path@sha:lines against git, list the documents a diff affects and publish an issued version to a volume without ever overwriting it."
resource: "src/bricksmith/documents/**"
timestamp: "2026-12-06T12:10:00-03:00"
audience: both
authority: current
---

# Versioned documents traceable to code

A runbook, a methodology note or a model document describes code. `bricksmith documents` keeps
such a document tied to the exact code it cites: each citation names a file, a commit and lines, a
check rejects the citation once that file changes, a diff lists the documents it affects, and an
issued version is published to a Unity Catalog volume once and never overwritten. Everything is
offline except `publish`; the module needs no extra dependency and is not imported by `import
bricksmith`.

## Front matter

A document opens with TOML front matter between two `+++` lines:

```markdown
+++
version = "1.2"
status = "issued"
owner = "data-platform"
sources = [
  "src/project/jobs/load.py@3f2a9c1:10-42",
  "src/project/rules.py@3f2a9c1:5",
]
+++

# Load runbook

The retry rule lives in `src/project/jobs/load.py@3f2a9c1:30-35`.
```

| Key | Rule |
|---|---|
| `version` | text `MAJOR.MINOR` or `MAJOR.MINOR.PATCH` |
| `status` | `draft`, `review`, `issued` or `superseded` |
| `owner` | non-empty text |
| `sources` | list of citations; empty only while `draft` |
| `id` | optional folder name for publishing (default: the file stem) |

Other keys are kept and ignored.

## Citations

A citation is `path@sha:N` or `path@sha:N-M`: a repository-relative path, a commit (7 to 40 hex
characters) and 1-based inclusive lines. Citations are read from `sources` and from backtick spans
in the body. `documents check` rejects a citation when:

| Code | Meaning |
|---|---|
| `unknown-revision` | the sha is not a commit of the repository |
| `missing-file` | the file does not exist at that commit |
| `line-range` | the lines do not fit the file at that commit |
| `changed` | the file at the checked revision (default `HEAD`) differs from the file at the sha, deletion included |

Only committed history counts, so the check gives the same answer in CI as locally. A shallow clone
lacks old commits and reports `unknown-revision`; fetch full history (`fetch-depth: 0`) for this
check. Re-point a stale citation to a commit where the cited lines are right, and raise the version.

```bash
bricksmith documents check docs/runbooks            # every *.md opening with +++, recursively
bricksmith documents check docs/runbooks/load.md --revision origin/main --json
```

The exit code is 4 when there is any finding.

## Documents a change affects

```bash
bricksmith documents affected docs/runbooks --base origin/main          # report, exit 0
bricksmith documents affected docs/runbooks --base origin/main --fail   # exit 4 when any is affected
```

The diff is `base...head` (from their merge base, `head` defaults to `HEAD`); each affected
document is listed with the citations whose file changed. Use it in review to ask for the document
update together with the code change.

## Publishing an issued version

```bash
bricksmith documents publish docs/runbooks/load.md --volume main.docs.released            # preview
bricksmith documents publish docs/runbooks/load.md --volume main.docs.released --apply    # write
```

Only an `issued` document with no finding is published. The version lands in
`/Volumes/<catalog>/<schema>/<volume>/<prefix>/<id>/<version>/` (`--prefix` defaults to
`documents`) as the document file plus `manifest.json` with the id, version, status, owner,
sources, the file's SHA-256 and the git revision (`--revision`, default `HEAD`). The preview reads
the volume and writes nothing. Publishing the same bytes again reports `unchanged`; different bytes
for a version already published are refused with exit 4 — change the content by raising the
version. On Databricks compute, `--volumes-root /Volumes` writes through the mounted filesystem
instead of the Files API.

From Python, the same steps are `parse_document`, `bricksmith.documents.citations.check_documents`,
`bricksmith.documents.affected.affected` and `bricksmith.documents.publish.plan_publish` /
`publish` with an `ArtifactStore` from [external I/O](external-io.md).
