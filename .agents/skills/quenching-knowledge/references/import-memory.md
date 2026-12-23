---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*), Bash(py:*), Bash(rm:*), Write, Edit, Task, AskUserQuestion
---

# /quenching-knowledge import-memory — drain project memory into the OKF bundle

**Input**: `$ARGUMENTS` (an optional subset or scope; omit to drain all project memory).

Promotes the durable facts in **project memory** (the folder step 1 resolves) into the
canonical OKF `/docs/` bundle, then clears them from memory. Assumes the bundle already exists (run `/quenching-align knowledge` first if not). The memory-type → home routing
and the deletion contract are in [knowledge-import-memory/memory-routing.md](.agents/skills/quenching-knowledge/references/knowledge-import-memory/memory-routing.md)
§Routing table — memory `type` → likely home (content overrides) §Deletion contract;
the home boundaries, `type` vocabulary, and molds are shared with
`/quenching-knowledge add` ([knowledge-add/homes.md](.agents/quenching/references/knowledge-add/homes.md)
§Classification — one question decides the home §Boundary tie-breakers §The frontmatter stamp) and
`/quenching-align knowledge` ([knowledge-align/taxonomy.md](.agents/quenching/references/knowledge-align/taxonomy.md)
§The canonical tree §The `type` vocabulary §Boundary rules,
[knowledge-align/conformance.md](.agents/quenching/references/knowledge-align/conformance.md)
§Concept docs (`check_concept`) §Resource integrity (per-doc — every mode)). Molds live at
`.agents/quenching/assets/templates/`.

## Doctrine

- **Plan first, execute on one confirmation.** Cover every memory, classify each, and present
  ONE table — every memory → its target home + doc path + whether it will be deleted. One OK executes the
  whole batch. **Cycle-authorized runs:** invoked as a stage of `/quenching-align knowledge`'s cycle (or of `/quenching-align`) under the cycle-authorization contract
  ([align/convergence.md](.agents/quenching/references/align/convergence.md)
  §The cycle-authorization contract), the plan is presented as narration, not a gate; the write-then-verify-then-delete contract is unchanged.
- **Three destinations.** This skill writes into `/docs/standards/` and `/docs/concepts/`, plus the provider-owned `plans` phase for a **unit of work**
  outside the OKF bundle. A memory whose natural fit is a `vision`, `documentation`, `external` or `catalog` doc is **re-routed to the nearest of the three** per the routing
  table ([knowledge-import-memory/memory-routing.md](.agents/skills/quenching-knowledge/references/knowledge-import-memory/memory-routing.md)
  §Routing table — memory `type` → likely home (content overrides)); a memory that fits none of
  them **stays** in memory and is flagged, like a `user` or unroutable fact.
- **Bounded reconnaissance.** Inspect only the two `/docs/` homes it writes to: read a home's top `index.md` plus one
  `Glob` of its immediate subjects, and a concept doc's body only when MERGE-writing into it
  (Step 5). The whole bundle (`find docs -type f`) and `catalog/` stay unread.
- **Metadata-first orchestrator.** Read `MEMORY.md` (index + hooks) and each
  memory's frontmatter (`name`/`description`/`metadata.type`) up front; that routes most memories.
  Read a full body only when the hook is too thin to route — for a large dir, the per-slice sub-agents do.
- **Fan out by slice, still one plan.** When the set is too large for one pass, split it into disjoint slices
  (~10–15 memories per agent, or by filename type-prefix `feedback_*` / `project_*` / `reference_*`) and dispatch a sub-agent per slice (via `Task`)
  to read the bodies and classify against [knowledge-import-memory/memory-routing.md](.agents/skills/quenching-knowledge/references/knowledge-import-memory/memory-routing.md)
  §Routing table — memory `type` → likely home (content overrides), each returning a partial table. Dispatch
  **classification** sub-agents with `model: sonnet`, `effort: low`. The orchestrator draws the slice
  boundaries from `MEMORY.md` and frontmatter, merges the partials into the **one** plan, and a single confirmation gates every write and delete.
  Execution may fan out per slice too, each agent honoring write-then-verify-then-delete.
  **Executor** sub-agents (the write-verify-delete leg) inherit the session model: their self-check
  authorizes deleting a memory.
- **Write, verify, then delete, per memory.** A memory is removed only after its concept doc is written and passes the conformance self-check; a failed
  insert leaves that memory untouched.
- **Keep what has no documentary home.** A `user` memory usually does not belong in shared repo
  docs: flag it and ask, and migrate only a durable, team-relevant fact. Any memory with no home
  stays in memory and is reported.
- **Content decides the home; `metadata.type` is a hint.** Route by what the fact IS ([knowledge-import-memory/memory-routing.md](.agents/skills/quenching-knowledge/references/knowledge-import-memory/memory-routing.md)
  §Routing table — memory `type` → likely home (content overrides)), reusing `/quenching-knowledge add`'s home
  boundaries. A memory that carries several facts becomes one concept per file.
- **Salvage, don't transcribe.** A memory is terse; the doc is structured. Keep the
  `**Why:**`/`**How to apply:**` prose in the body, derive `resource` from evidence, and
  resolve `[[links]]` to the migrated docs' paths.
- **Full OKF stamp.** Every doc gets a non-empty `type`, the OKF recommended
  fields and the method labels; `source` defaults to "project memory"; an unproven rule enters
  `authority: background`.
- **Feed the glossary.** When a migrated memory introduces a repo-specific term, add its entry to
  `glossary.md` as the tail of that memory's insert, as `/quenching-knowledge add` and `learn` do.
- **One resolver.** The memory directory comes from `components_read(verb="session_memory")`.

Resolve `cq` per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the **exit code** (0 ok · 1 findings · 2 refusal), never on prose.

## Workflow

### 1. Locate the memory dir
```text
components_read(verb="session_memory")   # root=<worktree> when the work is in one
```

The tool spells the folder name as Claude Code does and never looks above the current repository.
Branch on the exit code, never on a guess:
- **0** — `directory` is this repository's memory and `files` its content. `memories: 0` → report
  that and stop.
- **1 `se-memory-unconfirmed`** — the folder may hold another project's memory: two paths such as
  `a_b` and `a-b` share one. Show the person `directory`, `of`, `ownSessions` and `foreignSessions`
  and ask whether the folder is this repository's, before step 2. Without a yes, delete nothing there and
  go to `other`, or stop when there is none. A cycle-authorized run asks too; with nobody to ask, report it and do the same.
- **2 `se-no-memory`** — there is none: report that and stop. Never look for a folder by hand; a
  path the person names is used as given.

`other`, when present, is a second folder of the same directory that also holds memories. Treat it
after the first: once step 5 finishes `directory`, run steps 2 to 5 again on `other.directory`, with
its own plan. Its proof is its own: `other.code` `se-memory-unconfirmed` follows the exit 1 branch
above even when the first folder was proven, and the same holds the other way round. A first folder
left untouched does not skip the second.

**Done when:** the exact memory directory, the `other` one when there is one, and their scope are resolved, or the run stops without
deleting anything.

### 2. Take inventory (metadata-first)
Read `MEMORY.md` (the index) and, for each memory `.md`, its **frontmatter** (`name`,
`description`, `metadata.type`) and MEMORY.md hook. Do **not** read every body here — that is what
drowns a large dir at startup. Judge the volume: if the set is small enough to read+classify in one
pass, read the bodies inline as you go; if it is large (dozens of files, or any very large ones),
switch to the fan-out posture (see the fan-out doctrine) — slice the dir and let a sub-agent
(`model: sonnet`, `effort: low`) read the bodies for each slice. Full bodies are salvaged either
inline (small dir) or by the per-slice sub-agent (large dir) — never all at once in the
orchestrator.
**Done when:** every memory has metadata, a body-reading route, and a bounded classification plan.

### 3. Classify each → destination + `type` + mold
First **orient, bounded** — only the required `Read`s and `Glob`s, no shell, so it behaves identically on
every platform. Never enumerate the whole tree (`catalog/` and `external/repositories/` will
overflow the session):

- `Read` — `/docs/standards/index.md` and `/docs/concepts/index.md` (a missing file means that
  home is empty). For what the `plans` phase already holds, run `specs_read(verb="list")`.
- `Glob` — `/docs/standards/*/index.md` and `/docs/concepts/*/index.md` for the existing subject
  folders, so a new concept path does not collide. One level only, and never a recursive file dump.

Then apply [knowledge-import-memory/memory-routing.md](.agents/skills/quenching-knowledge/references/knowledge-import-memory/memory-routing.md)
§Routing table — memory `type` → likely home (content overrides): map by content to its
destination, `type`, and mold, within the three destinations (Doctrine). Split multi-fact
memories. Mark `user` memories and any
unroutable fact as **KEEP (ask)** — not for deletion.
**Done when:** every memory has one destination/action or an explicit KEEP reason.

### 4. Present the migration plan
Show ONE table: `memory → target home → doc path (type) → action (migrate+delete | keep, ask)`.
Fan-out partials **merge into ONE table** — never one table per slice. Note any `[[link]]` that
will dangle. **Wait for a single confirmation** before writing anything.
**Done when:** the complete table is shown and its confirmation is settled.

### 5. Per memory: write, verify, then delete
For each **migrate** row that lands in `/docs/` (`standards/` / `concepts/`), run the full insert
procedure exactly as
[knowledge-add/homes.md](.agents/quenching/references/knowledge-add/homes.md)
§The frontmatter stamp §Updating `index.md` (the listing) §Enriching the glossary (tail step, every capture) §Self-check before finishing specifies it —
stamp → index → glossary → self-check (against
[knowledge-align/conformance.md](.agents/quenching/references/knowledge-align/conformance.md)
§Concept docs (`check_concept`) §Resource integrity (per-doc — every mode)) —
with this skill's deltas kept inline:
- `source` defaults to "project memory"; salvage the terse body into a structured doc.
- A **unit of work** row instead follows the `/quenching-specs create` path: run `specs_write(verb="create", name=<name>)` and
  write the memory's content into `## Problem` and nothing else, then
  `specs_read(verb="validate", spec=<id>)` — the ID the create reported — as the self-check per
  [specs-develop/spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md)
  §The spec document §The gates and the stage-scoped explicit-none rule
  (`knowledge_read(verb="validate")` never covers the specs front); carry the memory source in the spec's
  own record.
  **Never stamp an OKF `type:` on it** — a spec is not a concept doc, and never invent a
  `priority`: an unranked spec is `/quenching-specs triage`'s to place.
- **Only after the self-check passes:** delete the memory `.md` (`rm` — the one destructive shell
  this command runs, and the only reason `Bash(rm:*)` is granted) and prune its `- [..](..)` line
  from `MEMORY.md` with `Edit`. Pass the path the Step 1 resolver printed, quoted. A failed write
  leaves that memory untouched; a per-slice executor sub-agent honors the same contract.
**Done when:** every migrated memory is deleted only after its doc self-checks, and every kept or
failed row is named.

### 6. Report
Summarize: docs created (by home), memories deleted, and memories **kept** (with the reason —
`user` or unroutable/failed insert) so the user can decide on those. Leave `MEMORY.md` in place even
if it ends empty.
**Done when:** created docs, deleted memories, and kept memories with reasons are reported.

## Invariants

- A memory is deleted only after its doc is written **and** passes the self-check, and only with the person's confirmation of the path when step 1 reported `se-memory-unconfirmed` (`other` included).
- A `user` memory or an unroutable fact is deleted only on the user's explicit say-so.
- `other`, when present, is treated or reported as left.
- `resource` and `source` are derived from evidence, and a merge keeps every filled key; an `index.md` carries no frontmatter.
- The single up-front plan and confirmation gate every write and delete; a cycle-authorized run replaces the gate with narration, the plan still presented in full.
- No sub-agent deletes ahead of a landed, self-checked doc, and no memory is skipped.
- A glossary entry stays a one-liner plus link, and a filled entry is kept.
- The orchestrator loads no memory body, and `external/repositories/` stays unenumerated.
