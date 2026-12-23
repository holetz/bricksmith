# The sweep contract — shared by every align

<!-- rules -->

Every local front has an align: `knowledge` (`/docs/`), `design`, `components` (`.agents/` and the
Claude bridge), `ops`, `proof`, `toolchain`, `delivery` and `opensource`, conducted by `/quenching-align`. The specs front is
provider-owned and has no align.
Everything about **how** the operation behaves is identical across them and lives here; only a
front's own deltas (what it inventories, which findings it produces, what its verifier is) stay in
its command body and its own `references/`.

This file is self-contained: an align reads it and needs nothing else. Its conductor-side peer —
authorization across a whole run, convergence to a fixpoint, the anti-spin guards — is
[`convergence.md`](.agents/quenching/references/align/convergence.md), and the cycle-authorized run
is stated here in full at §3.

## 1. Probe before the inventory

<!-- rules -->

**Nothing is inventoried until the front's own verifier has said there is work.** Every align opens
by running the programs in §8's table — the same ones it will close with — and branches on their
exit codes before reading anything else:

| Probe result | What the align does |
| --- | --- |
| exit 0, no findings at all | **STOP.** Report "`<front>` conformant, N items, nothing to align" and end. |
| exit 0, findings are all ones the front only **reports** (§6) | STOP the same way, then list them with the command that closes each. Structure is conformant; the residue is the cycle's. |
| exit 1 or 2 | Run the full inventory and continue. |

The probe and the final verification are the same programs run twice: an align that applied
anything re-runs them afterwards and reports what they say (§8).

**A stage the probe cannot price is offered, never run to find out.** Some content work has no
cheap signal — a whole-bundle glossary sweep is the standing example. Such a stage is gated on a
proxy the align can read for free (a count against a count) and **offered** with what it would
cost, never entered automatically.

<!-- rationale -->

An align that is expensive on a clean repo is an align nobody runs as the repo grows, which is
when drift accumulates. A no-op that costs a couple of tool calls is what lets an align carry its
front's content stages.

## 2. Convergence, not accommodation

Every aligned repo ends with the **same shape**. A variant the repo happens to use —
`docs/arquitetura/`, a change folder named `AddAuth/`, a skill called `helper2` — is a
**non-convergence smell**: a migration candidate, never a local convention to preserve. The
plugin's names win, because the whole value of the aligned fronts is that a human or an agent
landing in any adopting repo finds the same tree.

The counterweight is **evidence-gating**, not tolerance: a front only scaffolds what the repo
gives it grounds to scaffold (a repo with no data gets no `catalog/`), and what cannot be
grounded is a **recorded deferral**, never a silent skip and never an invention.

## 3. Force with ONE confirmation

Present the **complete** plan; a single OK executes the whole batch. Partial adjustments →
re-plan and re-present. A rejected plan applies **nothing** — not the uncontroversial parts,
not "just the safe ones".

**Exception — code-coupled items.** Any rename or edit whose blast radius reaches **product
code** (a path constant, an import, a docstring, a branch name, a CI job, a script) is a
**distinct** confirmation item, with its scope shown, and is **never** folded into the batch OK.

**Exception — cycle-authorized runs.** When a conductor invokes this align as a stage, the human
already gave ONE confirmation at run start that authorizes the whole run. The align's own plan is
then presented as **narration, not a gate**: the narration is not optional — the user watching the
session still sees the full plan table and simply types nothing.

That authorization covers every routine write a stage performs — frontmatter stamps, new concept
docs, index/log/glossary entries, routine renames, variant migrations and the deletions they
require, structural repairs — **as long as it touches no product code**. It covers nothing else.
Two classes still gate individually, exactly as when the align runs standalone, and after the
run-start OK they are the only possible stops, besides the `CLAUDE.md` confirmations of `harness-align`
and the one for its move to `AGENTS.md`
([convergence.md](.agents/quenching/references/align/convergence.md)):

1. **Code-coupled items** — the exception above, unchanged. No authorization from any conductor
   ever absorbs one.
2. **Irreversible cycle actions** — an action that discards or relocates a record of work rather
   than reshaping it (archiving a plan, removing a captured spec). An align never performs one; it
   reports them (§6), and the conductor gates each on its own.

## 4. The blast-radius sweep

Before any rename enters the plan, its blast radius is known.

**Two repo scans total, never two per rename.** Build ONE alternation of every planned old name
and run it twice — `git grep -n -E "(name-a|name-b|name-c)"` for tracked files, and
`grep -rn --no-ignore -E "(name-a|name-b|name-c)"` so gitignored surfaces are never skipped. The
matched text attributes each hit back to its rename. Quote for the shell; escape regex
metacharacters in a slug.

**Classify each hit yourself.** A hit **inside** the front being aligned is workspace-internal
and rides the batch OK; a hit **outside** it makes that rename code-coupled per §3. This
judgment is never delegated — only the mechanical bucketing of a large hit list may go to one
read-only `Task` sub-agent (`model: haiku`, `effort: low`) returning `rename → [file:line, …]`,
and only **after** the two scans have already run. A sub-agent that re-runs the scanning has
saved nothing.

**A name with no hits is still renamed** — the sweep converges names.

## 5. MERGE, never clobber; never delete on a guess

- **Stamps and frontmatter MERGE.** Fill what is missing; preserve what is filled, including
  third-party keys the plugin does not own (a legacy `status:`, a site generator's field, an
  OKF consumer's extension).
- **Bodies are preserved.** A sweep changes names, placement, listings, and conformance
  metadata. Authored prose is not a sweep's to rewrite.
- **Deletion needs a human's word.** A file the sweep believes is obsolete, superseded, or a
  duplicate is **kept and reported** with the observed reason. The only deletions a sweep
  performs unasked are the ones a *migration it is already applying* requires — moving a file
  leaves no copy behind.
- **Anything unclassifiable is kept and reported.** An unroutable item is a finding, never a
  reason to guess a destination.

## 6. Align conformance; report the cycle

A sweep fixes **structure**. It does not make the decisions that structure exists to serve.

A complete-but-unarchived change, a stale change, an untriaged task, a coverage deferral, a
skill nobody has said is obsolete — these are **cycle actions**, not conformance defects, and
each is reported with the skill that owns it. The sweep never archives, never ranks, never
proposes, never abandons.

This is the plugin's anti-fabrication boundary: a sweep closes what it can close
deterministically from what the repo already contains, and surfaces everything that needs a human
to state something new.

## 7. Citing a command — three forms, one condition each

<!-- rules -->

An align names other commands constantly: it invokes its content stages through the `Skill` tool,
and it reports residue with the command that closes each. Those two jobs need **different
spellings of the same command**, and picking the wrong one produces text that reads correctly and
resolves nowhere.

**The axis is where the command comes from, never who is reading.**

| Form | Shape | Correct when |
| --- | --- | --- |
| Registry name | `<plugin>:<front>:<verb>` | the `Skill` tool resolves it — always, for a plugin command |
| Plugin-prefixed slash | `/<plugin>:<front>:<verb>` | a human types it wherever the plugin is installed **as a plugin** |
| Bare slash | `/<name>` | **only** where that skill lives in the target repo's own `.agents/skills/<name>/SKILL.md` (on a legacy layout not yet migrated, `/<front>:<verb>` where `.agents/skills/` holds the file) |

So an align invokes its stage as `quenching-knowledge import-memory` and tells a human to run
`/quenching-knowledge import-memory`. An align that cannot see the target's `.agents/skills/` (or legacy
`.agents/skills/`) has no grounds to emit the bare form.

**Write the shapes, not instances, whenever the sentence is *about* the forms.**

<!-- rationale -->

A sentence that explains a form and then shows a real command is the one a later mechanical sweep
corrupts, because the sweep cannot tell a use from a mention; a placeholder matches no sweep's
pattern.

## 8. End honest

<!-- rules -->

Every align ends with its front's own verifier, then a report that names what it did **and** what
it deliberately did not close, each with the command that closes it.

| Front | Align | Verifier |
| --- | --- | --- |
| `/docs/` | `/quenching-align knowledge` | `knowledge_read(verb="validate", bundle=<knowledge-dir>)` — exit 0 **and** no `dir-no-index` / `index-broken-link` / `index-orphan` (they are WARN; read the findings) |
| `.agents/` + bridge | `/quenching-align components` | `components_read(verb="lint")` + `components_read(verb="doctor")`, `components_write(verb="migrate")` reporting `conformant: true` (empty plan) and `components_write(verb="bridge", check=true)` exit 0, plus `components_write(verb="registry_reindex")` reporting `changed: false` for the zone |
| every other front | `/quenching-align <front>` | the front's `<front>_read(verb="doctor")`, as its `align.md` step 1 names it |

Every front's verifier reads the same contract — `--json` on every subcommand and exit **0** ok · **1**
findings · **2** refusal — so an align branches on data it did not have to interpret. Warnings are
reported and never set the exit code; an align that ends on exit 0 with warnings names each one by
its code rather than implying the front is clean.

<!-- rationale -->

Residue reported plainly beats a clean-looking run that quietly dropped something, and a verifier
that is a program fails when the rule breaks.
