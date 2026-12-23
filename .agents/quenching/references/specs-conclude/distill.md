# Distill — the OKF bridge from a concluded spec to `/docs/`

How `/quenching-specs conclude` offers to carry the **durable** knowledge a spec produced into the
repo's OKF `/docs/` bundle: this file decides **what crosses**; the insert mechanics live with
`/quenching-knowledge add` ([knowledge-add/homes.md](.agents/quenching/references/knowledge-add/homes.md)).

## What crosses, what stays

| The spec produced… | Cross? | OKF home / route |
| --- | --- | --- |
| a rule a task **explicitly named** under `## Impact` | **no** | `/quenching-specs execute` **already wrote it into `docs/standards/`** as part of that task — nothing to do here. There is no separate spec store to sync |
| a **decision** (rationale + considered alternatives, usually in `## Design`) not yet captured as a standard | yes | `standards/<subject>/<concept>.md` (`type: standard`; `authority: current` if the spec proved it, else `background`) — there is no separate ADR home |
| **generic understanding** gained (domain insight, mental model, a learning from implementation) | yes | `concepts/<subject>/<slug>.md` (`type: concept`) |
| a **repo-specific term** the spec coined or clarified | yes | an entry in `glossary.md` (`homes.md` §Enriching the glossary) |
| a **recurring finding** — the same finding code or review correction already recorded in archived specs | yes | **promover a check**: propose a gate check (`scripts/verify_repo.sh`, `quenching/assets/checks/`) or a hook (`/quenching-components hook-new`) as the owner, built by a fresh spec via `/quenching-specs create` — never prose in `standards/` alone |
| a **follow-up** the spec surfaced but did not pursue | yes | a fresh spec in `specs/plans/` via `/quenching-specs create` — outside the `/docs/` bundle, and never stamped with an OKF `type:` |
| `## Proposal` / `## Design` / `## Tasks` as documents | no | they are the archive's history; copying them into `/docs/` duplicates a source of truth |
| task checklists, progress notes, transient debugging chatter | no | transient by nature |

The `specs/` ↔ `/docs/` boundary is owned by
[`specs-develop/spec-driven.md`](.agents/quenching/references/specs-develop/spec-driven.md)
§Boundary — when it and this table seem to disagree, the boundary wins and this table is wrong.

Boundary tie-breakers **within** `/docs/` (standards vs concepts vs external) are the ones in
[homes.md](.agents/quenching/references/knowledge-add/homes.md) §Classification — apply them verbatim.

## Two moments, one table

<!-- rules -->
`/quenching-specs conclude` applies the table above **twice**, at two moments that differ only in
when the doc has to exist:

| Moment | What it catches | Where it lands |
| --- | --- | --- |
| **emergent** — right after the branch review | a rule the work *revealed*: a `## Discoveries` line worth a doc, something the branch review surfaced | `done` — the **work branch**, in its own commit, so the rule ships with the code that proved it. `abandoned` — the checkout holding `<base>`, since there is no merge left to carry it there |
| **distillation** — once `## Outcome` is written | the by-products that outlive the spec: a decision still in `## Design`, an understanding, a term, a follow-up | `done` — the **work branch** too, still before the merge. `abandoned` — the same checkout holding `<base>` as the row above |

**Both moments land in the same place: the work branch for `done`, so one merge carries everything;
the checkout holding `<base>` for `abandoned`, because there is no merge to carry anything at all.**

<!-- rationale -->
A task writes the binding rule straight into `docs/standards/` while it is built, so concluding catches only the by-products (a decision left in `## Design`, an understanding, a term, a follow-up) that never reached a home; the harvest is usually small. Closing is writing `## Outcome`, on the branch and before any merge, so reverting the merge reverts the spec's whole footprint, distilled docs included; the archive move waits for the merge (conclude step 8).

## The procedure (one confirmation)

<!-- rules -->
Runs **after** `## Outcome` is written, as the command's distillation step:

1. **Harvest candidates.** Read the spec's sections (`## Problem`, `## Proposal`,
   `## Design`, `## Discoveries`, `## Outcome`) and the conversation's own context, and check what
   `/docs/` already received — during execution, and at the emergent moment above. For each
   `## Discoveries` line and each branch-review finding, search the `## Discoveries` and
   `## Outcome` of the archived specs for the same finding code or correction: a second occurrence makes it a
   **recurring finding**, listed as *promover a check* with its owner command. A rule born of an incident follows the order of `components-command-new/doctrine.md` §The destination of a directive: code that refuses first, then an edit of the rule that already exists, then a higher effort, and a new line last; each candidate names which of the four it takes. List each
   **remaining** candidate as *one line*: what it is → proposed home + `type` + path (per the table
   above). Zero candidates is normal: say so and skip to done.
2. **One plan, one OK.** Present the candidate list as a single distillation plan and ask one
   confirmation. The user may strike items. If the OKF bundle is missing (no `/docs/index.md` with
   `okf_version`), offer `/quenching-align knowledge` first — only when `quenching-align` is
   enabled ([tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
   §Routing into another module) — or skip distillation entirely — never scaffold ad hoc.
3. **Mint each approved doc** under the insert procedure
   ([homes.md](.agents/quenching/references/knowledge-add/homes.md)): fill the home's mold, stamp the
   frontmatter (`resource` may cite the spec's locator — it exists, so the link is derived, not
   invented; `source:` names the spec), update the home's `index.md`, enrich the glossary when a
   term warrants it. A follow-up instead goes through `/quenching-specs create` into `specs/plans/`.
4. **Narrate the bridge in the spec's `## Outcome`.** One line per minted doc —
   `distilled: [<title>](/docs/<path>.md) — <what it carries>` — appended to the `## Outcome`
   written in conclude step 4. An empty harvest writes nothing.
5. **Self-check** every touched file against
   [knowledge-align/conformance.md](.agents/quenching/references/knowledge-align/conformance.md).

<!-- rationale -->
The provenance of a distilled doc lives in the spec that produced it: `## Outcome` is mandatory at the archive, so the bridge costs no new artifact, and it is appended after the draft because that is when the minted paths exist.

## Invariants

- Distill the durable unit and cite the archive; copy no artifact into `/docs/`.
- The one write to the spec here is step 4's append to `## Outcome`.
- Mint only after the one confirmation; an empty harvest is a valid outcome.
- A distilled `standard` claims `authority: current` **only** when the spec actually implemented
  and proved it; otherwise stamp `authority: background`.
