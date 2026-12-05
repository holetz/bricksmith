---
type: project
title: "Portal evidence: free environment"
description: "Live proof of the project portal against a Databricks Free Edition workspace, driven end to end in Chromium (spec 249, epic 230), re-measured after the cold-load fix (spec 257, epic 255) and re-run with masked, published screenshots (spec 271, epic 272)."
resource: "tests/remote/test_portal.py, docs/project/evidence/portal-free/**"
timestamp: "2026-12-05T19:55:00-03:00"
audience: both
authority: current
---

# Portal evidence: free environment

- Date: 2026-12-05
- Specification: spec 249 (epic 230); cold load re-measured by spec 257 (epic 255); screenshots re-taken masked by spec 271 (epic 272), all on 2026-12-05
- Environment: `free` (explicit named profile selected with `BRICKSMITH_TEST_ENV=free`, read from the primary checkout's `.env`; serverless SQL warehouse). The workspace host and identity are intentionally not recorded; the screenshots show the profile's label, which is the generic Free Edition one.
- Command: `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_TEST_ENV=free BRICKSMITH_PROOF_OUT=docs/project/evidence/portal-free uv run --group remote --extra portal pytest tests/remote/test_portal.py -q`
- Result (spec 271): 1 passed in 70 s, then 1 passed in 56 s after the job-id mask; the second run is the one published
- Raw record: [results.json](portal-free/results.json) and one screenshot per registered panel (17) under [portal-free/](portal-free/), all from the spec 271 run

## Masked screenshots

Before each screenshot the proof rewrites the temporary project's path to `/project`, the workspace host to
`workspace.example` and the disposable job's id to `1234567890`, then fails if the page text, a form value or a label
still shows the path, the home directory, the host, the job id or an email (`tests/fixtures/portal_proof.py`). The first
spec 271 run passed that check but its jobs screen showed the job's real id, so the mask was extended to it and the proof
re-run. Every published image was then viewed: the only workspace identifier left is the Free SQL warehouse id (Settings,
Costs); the disposable schema's generated name (`bricksmith_ci_<hex>`) appears in Settings and in the `unknown` reasons.

The test starts `bricksmith portal serve --json` as a subprocess over a temporary project (explicit profile and warehouse in
`bricksmith.toml`, a temporary git repository with a `quenching` store branch and no launcher, so the git-store fallback
answers), signs in with the one-use link of the handshake, and opens every registered panel's screen in Chromium. It
creates one disposable schema with one table and one disposable job (never run) and deletes both.

## Scenario states

Times are from the published spec 271 run.

| Panel | State | Time to a settled screen | What it showed |
|---|---|---|---|
| home | ok | 1.5 s (16.9 s before spec 257) | the inbox across every panel |
| about | ok | 0.08 s | version and project |
| tasks | ok | 0.19 s | 1 open spec from the git store |
| portfolio | ok | 0.21 s | 1 epic, 0 members at risk |
| sessions | ok | 0.08 s | 0 sessions |
| jobs | ok | 0.47 s | the disposable job, listed under its bundle, `never-run`, with its `run-now` command |
| stability | unknown | 0.01 s | the scope has no stability tables; the reason names the missing table |
| costs | ok | 0.14 s | 0.0 DBU in 30 days, no budget declared (the billing tables answered) |
| runs | ok | 0.05 s | no run recorded |
| quality | unknown | 0.01 s | no `[portal.quality]` dimensions declared; the reason says what to add |
| model-monitoring | unknown | 0.01 s | the scope has no model monitoring tables; the reason names the missing table |
| models | ok | 6.3 s | 0 models in the scope |
| bi | unknown | 0.01 s | nothing declared; the reason says what to declare |
| genie | ok | 2.4 s | 0 triaged, 0 in the backlog (spaces listing answered) |
| help | ok | 0.03 s | every screen with its source and command |
| settings | ok | 0.10 s | the explicit profile, the warehouse id and the current `bricksmith.toml` |
| states | ok | 0.01 s | the states gallery |

Before spec 257, `GET /api/panels` (every summary, serially, cold) took about 52 s and `GET /api/summary` after it about
9 s. No panel logged a console error or a page error. Every `unknown` carries its reason on screen.

## Cold load after spec 257

Summaries are now computed concurrently, cached per identity and warmed when `portal serve` starts; the list waits at
most 0.25 s and the aggregate 1.5 s for a summary it does not hold. The passing run (2026-12-05, 1 passed in 56 s):

| Read | Time |
|---|---|
| `GET /api/panels`, right after start-up (cold) | 0.57 s (five data panels still pending) |
| `GET /api/summary`, cold | 1.52 s (bounded by the deadline) |
| every summary settled (the slowest: costs) | 24.6 s |
| `GET /api/panels`, warm | 0.004 s |
| `GET /api/summary`, warm | 0.007 s |

The spec 271 run measured the same reads: the list cold in 0.56 s, the aggregate cold in 1.56 s, every summary settled
in 26.0 s, and both warm reads in 0.003 s or less.

The other screens settled within the times of the table above (models 6.3 s and genie 2.4 s read their own data). Of
three live runs, one stalled: the costs panel's billing statements ran past five minutes on the Free warehouse, so its
summary stayed pending (the tray and the list still answered within their deadlines) and its screen, which shares the
panel's computation, timed out the proof. The first run also found the stale-while-refresh gap fixed by task 1.5 of the
spec and the states gallery's permanent loading sample, which the proof now ignores.

## What Free Edition could not prove

- **Power BI**: no tenant or service principal; the `bi` panel reports `unknown` with its reason, and the refresh path stays unproven live.
- **Genie conversations**: the panel answered (0 triaged, 0 in the backlog) but no conversation or triage was driven; the question and answer path stays unproven live.
- **Billing**: the billing system tables answered with no usage; real cost aggregation over data stays unproven live.
- **Stability and model-monitoring data**: the proof declared an empty scope, so the screens were driven in their `unknown` state, not over populated tables (those are proven by their own evidence pages).
- **Quality**: no dimensions were declared, so the screen was driven in its `unknown` state only.
- **Writes** (`run-now`, `repair`, refresh) were not triggered: the disposable job was never run.
- **Settings writes and the assistant**: the Settings screen was only read (no preview or save), and no AI provider was configured, so the assistant was not driven.

## Findings

- The first load of every summary was slow when the data panels cold-started a warehouse (home 16.9 s, `/api/panels` 52 s); spec 257 bounded both reads by a deadline (see above).
- A missing table surfaces as the warehouse's raw multi-line SQL error in the `unknown` reason; a short reason is a follow-up.

## Cleanup

The test deleted its job and schema and verified both were gone. The demo schema, app and job of the project were not
listed by the test for any decision, not touched, and still exist. One schema from an earlier proof (created 2026-11-24, not
owned by this run) was left untouched.
