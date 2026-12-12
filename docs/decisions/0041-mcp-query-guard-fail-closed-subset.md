---
type: decision
title: "0041. The MCP query guard accepts a fail-closed subset, and the read-only identity is the security boundary"
description: "Why the MCP query guard refuses comments, backslashes, $$ and control characters before reading instead of mirroring Spark's lexer, why no SQL parser library or EXPLAIN round trip replaces it, and why the server's read-only principal is the boundary."
resource: "src/bricksmith/mcp/sqlguard.py"
timestamp: "2026-12-12T15:30:00-03:00"
audience: both
authority: current
---

# 0041. The MCP query guard accepts a fail-closed subset, and the read-only identity is the security boundary

- Status: accepted
- Date: 2026-12-12

## Context

The MCP `query` tool runs free SQL on a warehouse. Its guard (`bricksmith.mcp.sqlguard`) accepts one statement that
starts with `SELECT` or `WITH` and names no write, DDL, permission or session keyword. To find statement boundaries
and keywords it blanked comments, string literals and quoted identifiers with a hand-written lexer that mirrored
Spark's `SqlBaseLexer`.

Each security review found a new place where that lexer and Spark read the same text differently, and each mismatch
hid a second statement from the guard: a raw literal read with escapes, nested block comments, a `/*+` inside a
comment, and a `*/` that Spark lexes as a hint end. A hand-written copy of a grammar it does not own does not converge.

## Decision

- The guard accepts a **fail-closed subset** instead of mirroring the lexer. Before any reading it refuses a text that
  contains, anywhere (inside literals too), `--`, `/*`, `*/`, a backslash, `$$` or a control character other than tab,
  CR and LF. Each refusal names the construct and how to rewrite it.
- Without comments and backslashes, every string literal, raw literal, double-quoted text and backquoted identifier
  ends at its next matching quote for every reader. The guard blanks those runs and then runs the same checks as
  before: one statement, the first word, and the refused keywords.
- The **security boundary is the identity of the profile the server runs as**: a principal with only
  `USE CATALOG`, `USE SCHEMA` and `SELECT`, on a warehouse it can only read through. The guard is a first layer that
  stops mistakes and obvious misuse early; it is not the boundary.

Rejected alternatives:

- **Keep mirroring the lexer, with a fuzz table against `SqlBaseLexer`.** Four rounds of review each found a new
  mismatch; a fuzz table finds the cases someone thought to generate, not the next grammar difference.
- **A SQL parser library such as sqlglot.** It adds a dependency and is one more reader that can disagree with the
  warehouse, which is exactly the kind of difference the bypasses used.
- **`EXPLAIN` or `parsePlan` on the warehouse.** It costs one more warehouse call per query and still depends on the
  guard to split statements.

## Consequences

- The guard refuses more than before, never less. A query with a comment, a backslash (for example a regular
  expression `'\d+'`), `$$` or a control character is refused, even when the construct is inside a literal. The
  message says how to rewrite it, for example `chr(92)` for a backslash.
- The guard no longer models comments, escapes or raw prefixes. The slice scope lexer in `bricksmith.mcp.scope`
  still reads comments for its own refusal and keeps using `line_comment_end` and `block_comment_close`.
- Operators must run the server as a read-only principal. The [MCP server guide](../how-to/mcp-server.md) says so.
