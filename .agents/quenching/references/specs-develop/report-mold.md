# The specs report mold — one terminal shape for every command

The literal report blocks of every `/quenching-specs` flow. Load it when a report is emitted.

## The report mold

Build the terminal report from the blocks below: copy a block and substitute. The command body says
which blocks it emits, with which columns, and which next steps apply when.

### The three bands

**Header · body · next step**, in this order. The header and the next-step block are always printed.
Each body block is declared fixed or optional by the command: with nothing in it, a fixed block prints
its title and `—`, and an optional one is omitted whole.

| Glyph | Means |
| --- | --- |
| `→` | the recommended row, or the recommended next-step line |
| `✓` | a stage that passed |
| `!` | blocked, or a section present and empty |
| `·` | a field separator |
| `—` | no value yet |
| `…` | elision (`… N more`) |

### The header line

One line, then the body. Front-wide:

```
## The specs front — 6 specs in plans/
```

One spec:

```
## 41 — Budget tokens per session
executing · 5/9 tasks · quenching:specs/41.md
```

The third field is the `path` the tool returned: `quenching:specs/<id>.md` on the git store, the issue
or work-item URL on a deprecated tracker backend. The card's URL is a separate field.

### The spec table

Quote what the tool prints:
`.agents/quenching/bin/cq specs next --front --table [--columns C,C] [--order rank|priority]`. <!-- cli: flag -->
`--columns` omits columns and keeps their order.

| Column | Source | `—` when |
| --- | --- | --- |
| `Spec` | `next --front .candidates[].slug`, `list[].slug` | never |
| `Summary` | `title:` | never |
| `Stage` | `.stage`, the derived stage | never |
| `Tasks` | `tasks.checked`/`tasks.total`, then `· N blocked` | `total` is 0 |
| `Priority` | `records.priority.level` and `.criticality` | the record is unset |
| `Complexity` | `records.priority.complexity` — how much a human must be in the loop ([spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md) §The scale) | the spec was never ranked |
| `Records` | which of the spec's records are set | none is |
| `Age` | `next --front[].ageDays`, or days since `list[].date`; say which | never |
| `State` | `sp-task-malformed` with the line it names, `sp-spec-blocked`, `sp-spec-complete`, the branch fact, `sp-spec-stale` with the age | nothing to say |

```
| Spec | Summary | Stage | Tasks | Priority | Complexity | Age | State |
| --- | --- | --- | --- | --- | --- | --- | --- |
| → 41 | Sessions never expire, so a stolen token is good forever | executing | 5/9 | 1 · high | medium | 3d | on this branch |
| 58 | Rate limit the public API | ready | 0/12 | 2 · high | low | 9d | — |
| 63 | A failed webhook is dropped and nobody is told | proposed | — | — | — | 21d | — |
```

| Command | Columns |
| --- | --- |
| `/quenching-specs status` | `Spec` `Summary` `Stage` `Tasks` `Records` `Age` `State` |
| `/quenching-specs triage`, the proposal | `Spec` `Summary` `Stage` `Tasks`, `Priority` and `Complexity` with the **current** values, plus `Proposed level` `Proposed criticality` `Proposed complexity` `Reason`, which the session composes |
| `/quenching-specs triage`, the report | `--order priority`, without the four proposal columns, `Priority` and `Complexity` with the approved values |

`specs_read(verb="next")` emits `sp-spec-complete`, `sp-spec-blocked` and `sp-spec-stale` in `state`.
Over a `list` payload the session computes them from `tasks` and `Age`; say so.

### The findings table

One row per finding that carries a code of
[specs-align/conformance.md](.agents/quenching/references/specs-align/conformance.md),
with what closes it. A front-wide finding leaves `Spec` as `—`.

```
| Spec | Code | What it is | Closed by |
| --- | --- | --- | --- |
| 58 | `sp-empty-section` | `## Risks` present and empty | nobody — a human writes it |
| 41 | `sp-spec-complete` | every box ticked | `/quenching-specs conclude 41` |
| — | `sp-stray-file` | `plans/notes.txt` | nobody — a human removes it |
```

### The observations table

Optional. What a sweep noticed that has no `sp-` code: a near-duplicate pair, overlapping scope, a
sequencing between specs, a finding another spec already fixed.

```
| Observation | Specs | Recommended action |
| --- | --- | --- |
| one root cause, three specs | fix-load-config-root-argument, corrigir-load-config-resolvendo-repo-pelo-cwd | `/quenching-specs conclude corrigir-load-config-resolvendo-repo-pelo-cwd` |
| overlapping scope | reduce-execute-conclude-cost, cut-conclude-run-cost | `/quenching-specs develop cut-conclude-run-cost` |
| the original defect is already fixed | isolate-functional-checks-probes | nobody — a human decides whether it still has a subject |
```

- `Observation` names the kind of thing noticed, in one phrase.
- `Specs` lists every spec it spans; a front-wide one reads `—`.
- `Recommended action` is runnable as printed, with the real argument, or
  `nobody — <what a human must decide>`.

### The session-size line

Printed by `/quenching-specs develop`, `execute` and `conclude`, as the last line of the body. Read it
once per report:

```text
components_read(verb="session_context", transcript=<session id>)
```

`<session id>` is `$OPENCODE_SESSION_ID`, else `$CLAUDE_CODE_SESSION_ID`, read from the shell. With
neither set, print `Session: unmeasured — no session id`.

```
Session: 212480 / 200000 (main) — 12480 over budget
```

| Exit | The line | The next-step block |
| --- | --- | --- |
| `0` | `<peak> / <budget> (<role>) — <remaining> left` | unchanged |
| `1` | `<peak> / <budget> (<role>) — <over> over budget` | the `→` line recommends the next stage **in a new session**, with the exact command — `→ /quenching-specs execute 41   — in a new session: this one is over its budget`; a question the command already asks carries it as option A, marked "(Recommended)" |
| `2` | `Session: unmeasured — <code>` | unchanged |

The number sets the tone of the next step and stops nothing. `se-no-live-session` (exit 2) over MCP
means the call went without the id: run the payload's `cli` once in the shell, and let its exit decide
the line. An `autonomous` run prints no line.

### The next-step block

Always last.

```
Next step
→ /quenching-specs execute 41   — 5/9 tasks, 3.2 is open
  /quenching-specs develop 41   — 2 open discoveries
  /quenching-specs triage        — 4 specs carry no priority
```

- Each line is runnable as printed, with the real spec ID, in the plugin-prefixed slash spelling
  ([align/sweep-doctrine.md](.agents/quenching/references/align/sweep-doctrine.md) §7).
- Exactly one `→` line. The `— reason` tail appears when there is more than one line.
- **A next step that waits on the human is also asked**, after the report, as one question with the
  `→` line first, per
  [questions.md](.agents/quenching/references/specs-develop/questions.md)
  §The four shared mechanics §1. `/quenching-specs status` and an `autonomous` run ask nothing.
- With §The residual sheet in the report, the `→` line is its D1 option A.

### Quoting a tool's own output

Verbatim means a fenced block, unrewritten, with the exit code. It covers
`.agents/quenching/bin/cq specs`, `git`, and any check a body runs.

Name an inconclusive result as inconclusive: a check that cannot tell *this failed* from *this could
not be measured* has returned no verdict.

### What is translated and what is not

The report follows the target repo's declared language
([/docs/standards/agents/communication.md](/docs/standards/agents/communication.md) §What it governs).

- **Translated:** band titles, column labels, reasons, state text, `Next step`.
- **Canonical:** the slug · `stage` values · record names · `sp-*` codes · the thirteen `##` headings ·
  command names.

In a repo declaring `pt-BR`:

```
| Spec | Título | Estágio | Tarefas | Prioridade | Idade | Estado |
```

## The residual sheet

The last block of the body of every end-of-flow report: `/quenching-specs execute`,
`/quenching-specs conclude`, `orchestrate`, `autopilot` and the router's §Declared autonomy. What
counts as a residual, and who cannot ask, are in
[questions.md](.agents/quenching/references/specs-develop/questions.md) §The residual sheet; how it is
asked is in its §The four shared mechanics §1, loaded before asking. With no residual, omit the block.

In the prose fallback, in the conversation language (pt-BR below):

```
Pendências para você — responda `D1 A · D2 A …`; correções livres podem vir depois.

### D1 — PR #851 aguardando merge
O gate passou e o CI está verde; nada mais muda o branch.
- **A (recomendada):** mergear agora — impacto: a spec arquiva depois do merge. próximo: `/quenching-git merge 2345`
- **B:** revisar o diff antes — impacto: o merge espera a sua leitura. próximo: `git diff origin/develop...plan/2345-end-of-spec-decision-sheet`

### D2 — tension: o lint aceita a seção vazia
…
```

- One `### D<n>` per residual: its context, `A (recomendada)` first with the reasoning, one line of
  impact per option, and a `próximo:` with the exact command of each. An option no command closes
  reads `próximo: nenhum — <what the human decides>`.
- An item whose question depends on another's answer is named as waiting for it.
- The `→` line of the next-step block is D1's option A command.
- With a question tool, the body prints each `### D<n>` with its context, and the options are asked
  after the report, one question per `Dn`, in order.
- In the prose fallback the sheet ends the turn. Under `autonomous` it is printed in the final report
  and stops nothing; a sub-agent returns the items as `NOTE: needs-human: D1 …` lines, which the
  conductor prints here.
