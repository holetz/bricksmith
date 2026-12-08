---
type: decision
title: "0038. Agent skills route to the public CLI and hold no rule"
description: "Why an agent skill is a router whose every step is one registered bricksmith command with --json and an exit code as its done condition, why rules live in the CLI and the docs instead, and why a lint checks skills against the live command parser."
resource: "src/bricksmith/agentpack/**"
timestamp: "2026-12-07T19:00:00-03:00"
audience: both
authority: current
---

# 0038. Agent skills route to the public CLI and hold no rule

## Status

Accepted. It applies the delivery contract of the agent surface (skills operate the public API/CLI, no duplicate
engine) and leaves the harness install and the plugin manifest to their own work.

## Context

Skills written as free prose repeat rules that the standards and tests already hold, then drift from both. A rule a
skill states binds only the agent that reads it, in the harness that loads it; the same rule as a CLI refusal binds
every harness and every person. Long flows of manual steps also cost context on every load.

## Decision

- **A skill holds no rule.** It is a router: a short entry file picks one flow, and each flow is numbered steps.
- **Each step is one registered command with machine-readable output.** One `bricksmith <group> <command> … --json`
  call per step, without shell operators that would hide its exit code.
- **Done is an exit code.** Each step says `Done when: exit <n>.` and may route other exits (`On exit <n>: …`).
- **Act after a preview.** A step with `--apply` follows a step running the same command without it.
- **Size budgets per file.** A router at most 40 lines, a flow at most 80; a whole-pack budget is separate.
- **A lint enforces it.** `bricksmith agents lint` parses each command with the live parser, so a skill naming a
  command or flag that no longer exists fails in the change that removed it.
- **The pack ships inside the library** as package data, so any harness installer reads it from an installed wheel.

## Consequences

- A guard a skill would have stated becomes a CLI refusal or a documented exit code first.
- The "no rule" check is structural: it bounds the prose a step may carry but cannot read its intent.
- Projects lint their own skills with the same command and rules.
