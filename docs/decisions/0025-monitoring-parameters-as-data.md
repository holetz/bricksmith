---
type: decision
title: "0025. Monitoring parameters are an append-only settings table changed with four eyes"
description: "Why some parameters of both monitors live in one append-only settings table beside the rules table, where a tightening change applies at once and a relaxing one waits for a second person."
resource: "src/bricksmith/monitor/settings.py, src/bricksmith/monitor/settings_ops.py, src/bricksmith/app/settings.py"
timestamp: "2026-11-29T12:00:00-03:00"
audience: both
authority: current
---

# 0025. Monitoring parameters are an append-only settings table changed with four eyes

- Status: accepted
- Date: 2026-11-29
- Builds on: [0021](0021-limit-rules-selectors.md) (limit rules, and the stability rules table)

## Context

Limit rules, persistence, ownership and notification policy were declared in code: changing a threshold meant a
commit and a deploy, and nothing separated a change that makes a monitor stricter from one that hides alerts. The
stability rules table already kept rule bodies as data, keyed by `(rule_id, version)`, but it carries no monitor,
entity, effective date or approval state, and model monitoring had nothing alike.

## Decision

- A `settings: {table: catalog.schema.name}` key on both monitors names one append-only table shared by them. One row
  is one change of one parameter of one entity: `monitor`, `entity`, `kind` (`rule`, `limits` for models,
  `persistence`, `owner` and `notify` for stability), `key`, `body` as JSON, `effective_from`, `state`, `direction`,
  `refers_to`, `author`, `reason`, `created_at`. The key is serialized only when declared, so existing fingerprints
  stay.
- Every body is validated when written with the parser the run uses, so a row the run would refuse is never stored.
- A change is classified against the value in effect on its date. It **tightens** only when that is provable and is
  stored `applied`; anything else, a first value included, **relaxes** and is stored `proposed`, taking effect only
  through an `approved` row written by somebody other than its author (or closed by a `rejected` one).
- The run folds `applied` and `approved` rows, the latest per `(kind, key)` in effect on the run's date, over the
  declaration. A declared table that cannot be read fails the check.
- The monitoring workspace app reads, previews (a replay of stored results under both values), proposes, approves
  and rejects; stale writes are refused `409`, like decisions on alerts.

## Alternatives considered

- **Extend the stability rules table.** It would change its columns and the meaning of rows already written, and it
  would still not hold non-rule parameters. Kept unchanged beside the new table.
- **Approve every change.** A second person for a stricter threshold slows exactly the changes that cannot hide a
  problem; only relaxing changes need the second pair of eyes.
- **Update rows in place.** It loses the audit trail; the append-only table is its own history.

## Consequences

- A team changes thresholds without a deploy, and every relaxation has two names on it.
- The classification is conservative: a change it cannot prove stricter needs an approver.
- Model write-time validation knows no out-of-time reference, so a relative limit naming `out_of_time` is refused in
  the table and stays declared in code.
