---
type: how-to
title: "Genie agent runbooks"
description: "How to run a Genie agent in production: check its health with bundle genie-doctor, one numbered runbook per incident (wrong or slow answers, warehouse down or saturated, a broken or renamed source, a revoked grant, a bad deploy) and how to retire an agent with an export."
resource: "src/bricksmith/dab/genie_doctor.py"
timestamp: "2026-12-08T13:00:00-03:00"
audience: both
authority: current
---

# Genie agent runbooks

Start every incident with the doctor. It is read-only and answers in one pass:

```bash
bricksmith --profile <profile> --target prod bundle genie-doctor sales --project .
```

`<agent>` is the key of an agent declared under `[bundle] genie_spaces`; `--space-id` pins the deployed id when two agents
share a title. Each check has a stable code and answers `ok`, `failed` or `unknown`. `unknown` means the doctor could
not read or was not given the input, and it is never counted as a pass. The command exits 4 when any check failed.

| Code | What it checks | Input it needs |
| --- | --- | --- |
| GD001 | the agent is deployed and its id resolves | the workspace |
| GD002 | its warehouse is `RUNNING` | the workspace |
| GD003 | the declared consumers hold the grants on its sources | the workspace |
| GD004 | the last finished benchmark run is recent (`--max-benchmark-days`, 14) and passes enough (`--min-pass-rate`, 0.8) | `--history` (default `.bricksmith/genie/<agent>`) |
| GD005 | the failed share of messages in the last `--window-days` (7) stays at or below `--max-error-rate` (0.1) | `--messages`, the usage `messages` rows |
| GD006 | the month-to-date list cost is under every threshold of the agent's budget | `--budgets` and `--cost` |

```bash
bricksmith --profile <profile> bundle genie-doctor sales --messages messages.csv --cost agent_cost.csv --budgets budgets.json
```

`--budgets` is the JSON list `[{"agent": "<space id>", "monthly": 500, "thresholds": [0.8, 1.0]}]` that
[`monitor genie-cost`](genie-spaces.md#attribute-cost-per-agent) reads, and the cost rows are the usage `agent_cost` rows of
that page. The checks that need an input you did not pass say so. Every runbook below is numbered, and every numbered
step names the command that does it.

## Wrong or slow answers

GD004 and GD005 point here.

1. Read the benchmark age, the pass rate and the error rate with `bricksmith --profile <profile> bundle genie-doctor sales --messages messages.csv`.
2. Ask the sample questions as the consumer would, and see which fail, with `bricksmith --profile <profile> bundle genie-test --project . --space sales --benchmark`.
3. Look at which answers drifted and which alerts fired with `bricksmith monitor genie --messages messages.csv --benchmarks benchmarks.csv`.
4. Turn the triaged thumbs-down into proposed benchmarks, examples and instruction lines with `bricksmith bundle genie-propose sales --space-id <space id> --feedback feedback.csv`.
5. Judge the fix before it is published with `bricksmith --profile <profile> bundle genie-rehearse --project . --space sales --label fix --apply`.

## Warehouse down or saturated

GD002 points here. A stopped warehouse starts on demand, so the first answer is slow; a deleted or unreadable one fails
every answer.

1. Confirm the warehouse state with `bricksmith --profile <profile> --target prod bundle genie-doctor sales`.
2. Confirm the warehouse still carries the declared tags and budget policy with `bricksmith --profile <profile> --target prod bundle genie-warehouses --project .`.
3. If the declared warehouse id is wrong, check the declared spaces against the workspace with `bricksmith --profile <profile> --target prod bundle genie-preflight --project .`.
4. Watch the cost the saturated warehouse produces with `bricksmith monitor genie-cost --agent-cost agent_cost.csv --messages messages.csv --budgets budgets.json`, then redeploy with the corrected warehouse after a rehearsal.

Resizing or restarting a warehouse is a workspace action; bricksmith only reads it.

## A broken or renamed source

GD003 and failing answers point here: a table, view or function the agent reads was renamed or dropped.

1. Check the example SQL and the benchmarks of the declared agent offline with `bricksmith --target prod bundle genie-check --project .`.
2. Check them against the workspace, planning every statement without running it for results, with `bricksmith --profile <profile> --target prod bundle genie-check --project . --explain --warehouse-id <warehouse id>`.
3. Read what the deployed agent says now, so you can compare it with the declaration, with `bricksmith --profile <profile> bundle genie-import <space id> --project .`.
4. Fix the declaration, rehearse it with `bricksmith --profile <profile> bundle genie-rehearse --project . --space sales --label fix --apply`, then deploy.

## A revoked grant

GD003 points here: a consumer lost `USE CATALOG`, `USE SCHEMA`, `SELECT`, `EXECUTE` or the warehouse level.

1. Name the missing grant with `bricksmith --profile <profile> --target prod bundle genie-doctor sales`.
2. Read every consumer's missing privileges and the securable of each with `bricksmith --profile <profile> --target prod bundle genie-grants --project .`.
3. Restore the grant in the governance plan, previewed first, with `bricksmith --profile <profile> governance plan --config governance.toml`, then apply it with `bricksmith --profile <profile> governance apply --config governance.toml --confirm`.
4. Run `bricksmith --profile <profile> --target prod bundle genie-grants --project .` again until nothing is missing.

## A bad deploy that needs a rollback

1. Confirm the benchmark regression with `bricksmith --profile <profile> --target prod bundle genie-doctor sales`.
2. List the recorded bodies, oldest first, and what would be restored with `bricksmith --profile <profile> --target prod bundle genie-rollback --project . --space sales`.
3. Restore the previous body with `bricksmith --profile <profile> --target prod bundle genie-rollback --project . --space sales --apply`.
4. Revert the declaration in the repository and rehearse the fix before the next deploy with `bricksmith --profile <profile> bundle genie-rehearse --project . --space sales --label fix --apply`.

The rollback needs a protected target, where guarded deploys record each agent's bodies.

## Retire an agent

1. Tell the consumers it is going away, and check who they are with `bricksmith --profile <profile> --target prod bundle genie-grants --project .`.
2. Read its last health, so the record says what state it left in, with `bricksmith --profile <profile> --target prod bundle genie-doctor sales`.
3. Preview the retirement, which writes and trashes nothing, with `bricksmith --profile <profile> bundle genie-retire sales --project . --messages messages.csv`.
4. Retire it with `bricksmith --profile <profile> bundle genie-retire sales --project . --messages messages.csv --apply`.

`genie-retire` reads the deployed body first. With `--apply` it writes, under `.bricksmith/genie/<agent>/retired/<UTC
stamp>/`, `agent.json` (the deployed response), `declaration.py` (the body imported as a declaration, or the reason it
would not import), `benchmarks/` (the stored runs) and `usage.jsonl` (the `--messages` rows of this agent). Only when
every file is written and non-empty does it move the agent to the workspace trash and append one line to
`.bricksmith/genie/retirements.jsonl` (agent, space id, date, export directory). A failed read or export leaves the agent
untouched. The trash is recoverable from the workspace; nothing is purged. Afterwards remove the declaration from
`[bundle] genie_spaces`, or the next deploy creates the agent again.

## What is unproven

The live proof on the free tier ([evidence](../project/evidence/genie-lifecycle-free.md)) ran the doctor against a
deployed agent (all six checks read live: the space by title, the warehouse state, the benchmark age and pass rate, the
error rate and the budget), the retirement (export, then the workspace trash) and the chat and Agent mode client. What
it could not show on the free tier is listed there: a recovery from the workspace trash, a second identity for the
identity checks, and consumers declared with grants. A read the workspace refuses is reported as `unknown`, not as a
pass.
