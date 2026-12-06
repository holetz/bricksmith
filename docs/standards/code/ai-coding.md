---
type: standard
title: "AI coding guidelines"
description: "How to use an AI coding assistant on a bricksmith project so its changes stay small, proven and reviewable"
resource: "**/*.py"
tags: [code, ai, review]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# AI coding guidelines

An assistant writes code quickly; the cost is in reviewing and trusting it. These rules keep that cost low.
They apply to the person driving the assistant, who owns the change.

## Rules

- **Give it the contract, not a guess.** Point the assistant at the standards in `docs/standards/`, the
  relevant how-to and the failing test. Ask it to cite the standard it follows.
- **One change at a time.** Ask for the smallest change that makes one test pass; review that diff before
  asking for the next. A large generated diff is split before review, not after.
- **Test first, and read the test.** A test the assistant wrote and then made pass proves only that the two
  agree. Check that the test fails without the change and asserts the behavior you want.
- **Never weaken a check to get green.** Skipping, `xfail`, loosening an assertion or editing the gate is not a
  fix. If the assistant proposes it, stop and find the cause.
- **Use synthetic data.** Prompts, tests and fixtures carry made-up tables and values, never production rows,
  credentials or organization-specific names.
- **Check every API it names.** Assistants invent methods and options that look plausible. Run the code, or
  find the call in the library's documentation, before you merge it.
- **Keep Spark on the executors.** Generated code often reaches for `collect()`, `toPandas()` or loops over
  rows; apply [Spark performance](spark-performance.md) to every diff.
- **Workspace-changing commands preview first.** Let the assistant run a preview; apply only after you read
  the plan it shows.
- **The author reviews before anyone else does.** Submit generated code only after you can explain each line.
