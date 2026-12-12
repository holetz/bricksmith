---
type: project
title: "Releasing the library"
description: "The release sequence of the bricksmith library, which steps the scripts/release.py rehearsal covers and which stay the human's."
resource: "scripts/release.py"
timestamp: "2026-12-12T12:00:00-03:00"
audience: both
authority: current
---

# Releasing the library

The library ships as one distribution with one version. `scripts/release.py rehearse <version>` (recipe
`just release-rehearse <version>`) tries the whole sequence in a temporary copy and prints a readiness report. It
never edits the working tree, creates a tag, uploads or changes the repository's visibility.

## The rehearsal

The copy is `git archive HEAD` extracted into a temporary directory, so ignored and untracked files (credentials,
`.env`, build outputs) never enter it and the leak scan reads exactly what a release would hold. Changes that are
not committed are not rehearsed. Add `--json` for the stable report and `--keep` to leave the copy for inspection.

| # | Step | What it runs in the copy |
| --- | --- | --- |
| 1 | version | sets `version` in `pyproject.toml` and drops the `Private :: Do Not Upload` classifier; refuses a version that is not `MAJOR.MINOR.PATCH` or not greater than the current one |
| 2 | template pin | fails unless `template/project/pyproject.toml.jinja` pins the rehearsed version (the real release changes both together) |
| 3 | changelog | `scripts/changelog.py release <version> --apply`; the report states how many fragments were consumed |
| 4 | kernel | `scripts/build_kernel.py`; `skipped (no JDK)` or `skipped (no sbt)` on a machine without the toolchain |
| 5 | build | `uv build` into `dist/` |
| 6 | clean install | `scripts/verify_dist.py --dist dist`, with `--require-kernel` when the kernel was built |
| - | kernel packaging | the `--require-kernel` verdict; `skipped` whenever the kernel was not built, never passed |
| 7 | leak scan, tree | `scripts/leak_check.py --all` with the private denylist when it exists, `--generic-only` otherwise; the report says which |
| 8 | leak scan, history | every commit's header and added lines against the generic patterns and the private denylist; `skipped (no denylist)` without it |

A failed step marks the steps that depend on it `skipped`. The exit code is 0 when no step failed (skips are listed)
and 4 otherwise; 2 means the version was refused.

## What the rehearsal does not prove

- Upload validation: the index's own metadata checks run only at upload.
- A skipped step: a machine without the JDK or the denylist leaves those lines `skipped`, and a later run on a full
  machine completes the record.
- Grouping the (many) changelog fragments into a readable section is an editorial choice made at release time.

## The real release

1. Rehearse on a machine with the JDK and the denylist: `just release-rehearse <version>`; every line is `passed`.
2. **Human:** commit the version bump, the dropped classifier, the template pin and the rendered changelog (the
   edits steps 1 to 3 apply in the copy).
3. **Human:** decide the repository's visibility (see the [roadmap](../vision/roadmap.md)).
4. **Human:** create the tag and upload the built distributions.

Steps 1 to 8 are the rehearsal; steps 2 to 4 of this list are never run by a script here. The release-readiness
page records each rehearsal: [release readiness](evidence/release-readiness.md).
