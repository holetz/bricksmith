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

## Analysis records

An analysis document adds an `[analysis]` table to its front matter, so its lifecycle and how far
its result can be trusted are explicit:

```markdown
+++
version = "1.0"
status = "issued"
owner = "data-platform"
sources = ["src/project/cohort.py@3f2a9c1:1-40"]

[analysis]
type = "cohort comparison"
state = "concluded"
provenance = ["main.silver.visits, snapshot 2026-11-30"]
level = 4
tests = ["tests/test_cohort.py::test_ratio_matches_example"]
+++
```

| Key | Rule |
|---|---|
| `type` | non-empty text |
| `state` | `draft`, `running`, `concluded` or `archived` |
| `provenance` | list of texts naming the data used |
| `level` | integer 1 to 4 (below) |
| `tests` | list of test citations `path::name` or `path::Class::name` |

| Level | Name | What it allows |
|---|---|---|
| 1 | exploratory | state what was observed in the examined data |
| 2 | reproduced | assert the result for the examined data; needs `provenance` |
| 3 | reviewed | assert it for the population in scope; also needs state `concluded` or `archived` |
| 4 | verified | rely on it for a decision or publication; also needs at least one cited test |

`documents check` reports `analysis-*` findings for a malformed record or an unmet minimum. A cited
test must be a collected test at the checked revision, in committed history: the file matches the
pytest discovery pattern (`test_*.py` or `*_test.py`), the name starts with `test`, and each cited
class exists and directly contains the next part of the citation. The file is read as Python
syntax, so a commented-out definition does not count. A missing file is `test-missing-file`, a file
or name that is not a test (`src/app.py::run`, `tests/test_app.py::_helper`) is `test-not-a-test`,
a missing class or function `test-missing`, and a malformed citation `test-citation-syntax`. The
check proves the test exists, not that it passes. `documents render <file>` prints the document with the analysis
type, state, level, what the level allows and the provenance ahead of the body.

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
