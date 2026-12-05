---
type: project
title: "Portal evidence: free environment"
description: "Live proof of the project portal against a Databricks Free Edition workspace, driven end to end in Chromium (spec 249, epic 230)."
resource: "tests/remote/test_portal.py, docs/project/evidence/portal-free/**"
timestamp: "2026-12-05T16:00:00-03:00"
audience: both
authority: current
---

# Portal evidence: free environment

- Date: 2026-12-05
- Specification: spec 249 (epic 230)
- Environment: `free` (explicit named profile loaded with `uv run --env-file`, serverless SQL warehouse). The workspace host and identity are intentionally not recorded; the screenshots show the profile's label, which is the generic Free Edition one.
- Command: `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_PROOF_OUT=docs/project/evidence/portal-free uv run --env-file <.env> --group remote --extra portal pytest tests/remote/test_portal.py -q`
- Result: 1 passed on the final code, after the quality panel (spec 243) merged (about 102 s; four runs in all)
- Raw record: [results.json](portal-free/results.json), one screenshot per panel under [portal-free/](portal-free/)

The test starts `bricksmith portal serve --json` as a subprocess over a temporary project (explicit profile and warehouse in
`bricksmith.toml`, a temporary git repository with a `quenching` store branch and no launcher, so the git-store fallback
answers), signs in with the one-use link of the handshake, and opens every registered panel's screen in Chromium. It
creates one disposable schema with one table and one disposable job (never run) and deletes both.

## Scenario states

| Panel | State | Time to a settled screen | What it showed |
|---|---|---|---|
| home | ok | 16.9 s (cold: waits for every summary) | the inbox across every panel |
| about | ok | 0.07 s | version and project |
| tasks | ok | 0.18 s | 1 open spec from the git store |
| portfolio | ok | 0.23 s | 1 epic, 0 members at risk |
| sessions | ok | 0.09 s | 0 sessions |
| jobs | ok | 0.63 s | the disposable job, listed under its bundle, `never-run`, with its `run-now` command |
| stability | unknown | 0.01 s | the scope has no stability tables; the reason names the missing table |
| costs | ok | 0.18 s | 0.0 DBU in 30 days, no budget declared (the billing tables answered) |
| quality | unknown | 0.01 s | no `[portal.quality]` dimensions declared; the reason says what to add |
| runs | ok | 0.05 s | no run recorded |
| model-monitoring | unknown | 0.01 s | the scope has no model monitoring tables; the reason names the missing table |
| models | ok | 6.7 s | 0 models in the scope |
| bi | unknown | 0.01 s | nothing declared; the reason says what to declare |
| genie | ok | 2.5 s | 0 triaged, 0 in the backlog (spaces listing answered) |

`GET /api/panels` (every summary, cold) took about 52 s; `GET /api/summary` after it took about 9 s. No panel logged a
console error or a page error. Every `unknown` carries its reason on screen.

## What Free Edition could not prove

- **Power BI**: no tenant or service principal; the `bi` panel reports `unknown` with its reason, and the refresh path stays unproven live.
- **Genie conversations**: the panel answered (0 triaged, 0 in the backlog) but no conversation or triage was driven; the question and answer path stays unproven live.
- **Billing**: the billing system tables answered with no usage; real cost aggregation over data stays unproven live.
- **Stability and model-monitoring data**: the proof declared an empty scope, so the screens were driven in their `unknown` state, not over populated tables (those are proven by their own evidence pages).
- **Quality**: no dimensions were declared, so the screen was driven in its `unknown` state only.
- **Writes** (`run-now`, `repair`, refresh) were not triggered: the disposable job was never run.

## Findings

- The first load of every summary is slow when the data panels cold-start a warehouse (home 16.9 s, `/api/panels` 52 s); a persisted or lazily staged summary would help the tray.
- A missing table surfaces as the warehouse's raw multi-line SQL error in the `unknown` reason; a short reason is a follow-up.

## Cleanup

The test deleted its job and schema and verified both were gone. The demo schema, app and job of the project were not
listed by the test for any decision, not touched, and still exist. One schema from an earlier proof (created 2026-11-24, not
owned by this run) was left untouched.
