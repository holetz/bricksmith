---
type: project
title: "Genie agent lifecycle evidence: free environment"
description: "Remote test evidence for the Genie agent lifecycle (declare, check, deploy, rehearse, promote, roll back, sustain, retire; spec 449, epic 450) on the free Databricks environment."
resource: "tests/remote/test_genie_lifecycle.py"
timestamp: "2026-12-08T15:00:00-03:00"
audience: both
authority: current
---

# Genie agent lifecycle evidence: free environment

- Date: 2026-12-08
- Environment: `free` (explicit named profile from the main checkout's `.env`, serverless SQL warehouse). The workspace
  host, profile, identity and every resource id are intentionally not recorded (`<free-workspace-host>`).
- Versions: `databricks-sdk` 0.171.0, Databricks CLI 1.22.1
- Command: `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_TEST_ENV=free uv run pytest tests/remote/test_genie_lifecycle.py -q -s`
- Result: 16 passed
- Project: synthetic, written at test time into a temporary git repository (its remote a local bare repository), one
  declared agent over the built-in sample table `samples.nyctaxi.trips`, a non-production target `ci` and a protected
  target `prod`. Every title carries a unique run label. The monitoring demo workspace, app and job were never touched.
  Every command that changes the workspace ran as a preview first and acted only with `--apply`.

## Scenario states

| Scenario | State | Note |
|---|---|---|
| Declare, `bundle validate`, `genie-check` offline | passed | one space counted; the benchmark-count warning fired, no error |
| `genie-check --explain` on the warehouse | passed | the example and the benchmark were both planned by `EXPLAIN` |
| `genie-grants` for a declared user at `CAN_MANAGE` | passed | the principal was read; nothing missing |
| `genie-preflight` preview, then `--apply` to the non-production target | passed | the preview created no space; `--inventory` matched the deployed space by title |
| `genie-import` of the deployed agent | passed | title, source table, example, benchmark and instruction came back; the preview wrote no file; the serialized body was readable by its owner |
| `genie-test --benchmark` on the deployed space | passed | the sample ran as the caller; the benchmark graded `GOOD` |
| `genie-rehearse` preview and `--apply` | passed | candidate and published compared by benchmark id, 0 regressions, the rehearsal space trashed |
| Promotion to the protected target without evidence | passed | refused with `genie_gate_refused`; nothing deployed |
| Promotion after a rehearsal at the same revision | passed | deployed, the deploy marker recorded the revision and branch |
| A second revision gated, then `genie-rollback` preview and `--apply` | passed | the update was gated by a fresh rehearsal; rollback restored the previous ledger entry |
| Usage and cost rows from the platform (messages, agent cost, model cost) | passed | the message row was read through the SDK with its text left null; the cost statements ran on the warehouse and returned rows for the day's other agents, none yet for this run's own agent (see below) |
| `monitor genie-cost` budget and `monitor genie` quality over the live rows | passed | budget report built; quality states `insufficient_count` and `unavailable` for one message |
| A real thumbs-down through `send_message_feedback` into `genie-propose` | passed | the rating reached the `messages` row; the proposal was a benchmark; the preview wrote nothing |
| `genie-doctor` on the deployed agent | passed | the six checks (space, warehouse, grants, benchmark, error rate, budget) read live |
| Client chat mode and a follow-up | passed | an answer with SQL; the follow-up kept the conversation |
| Client Agent mode | passed | a completed report with streamed events, on the free tier |
| `genie-retire` preview, then `--apply` | passed | the preview trashed nothing; apply exported the body, declaration, benchmarks and usage, then trashed the space |

## Defects found

- **The first guarded deploy to a protected target failed.** The Databricks CLI answers a missing workspace file with
  `Path (...) doesn't exist` and no error code. The marker and ledger readers matched only "does not exist", "not found"
  and the code, so they treated an absent file as a failure. Fixed in task 5.1 with a unit test per reader, written from
  the live message and shown to fail on the base.

## Unproven

- **Cost of this run's own agent**: `system.billing` and `system.query` lag the day, so the cost statements returned
  rows for other agents and none for the agent the run created minutes earlier. The attribution method is proven by
  the statements running and the rows being read, not by this agent's line.
- **A second identity**: the identity checks, a consumer other than the deploying user, and a permission refused to a
  non-owner need another principal; the free workspace has one user.
- **`attributed` cost method** (`system.billing.attributed_cost`, a beta table) was not run; the `estimate` method was.
- **Gating on Agent mode benchmarks**: the public evaluation API grades chat mode only; Agent mode was proven as a
  client, not as a graded gate.
- **Recovery from the workspace trash** and the corporate-only features (a classic compute warehouse, enterprise
  authentication) were not run; no corporate profile was used.

## Cleanup

The module fixture trashes every space titled with the run label, destroys both bundle targets, deletes the target's
marker and ledger folder and the bundle's workspace folder, and the shared marker root when the run created it. Teardown
then lists spaces and probes each path, failing the run on anything left, a CLI error other than "does not exist"
included. A listing after the final run held only the workspace's pre-existing sample space, and no `bsgenie` folder or
marker remained. Two earlier runs left a bundle folder and a marker folder behind: the cleanup's workspace calls ran inside the project
directory, where the CLI asked for a target and refused, and the old check read that refusal as "gone". The check now
fails closed and the calls run beside the project; the final run above passed with that teardown, and the leftovers of
the earlier runs were deleted by path. The scratch project and its benchmark histories lived in a temporary directory and were deleted.
