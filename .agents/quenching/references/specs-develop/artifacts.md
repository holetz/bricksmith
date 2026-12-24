# Authoring a spec's sections

How every `/quenching-specs` flow writes into a spec. The layout, the gates and the derived
stages are in [spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md).

Two things in a spec are machine contracts, the `## Tasks` checkboxes and one sub-heading of
`## Impact`. Everything else is prose for a human reviewer.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=[…]` addresses one.

## Writing a section through stdin

Creating and revising are one call, which places each heading in canonical position. Send every
section of the pass together:

```text
specs_write(verb="section_write", spec=<slug>, sections=[
  {"heading": "<Heading>", "body": "<the drafted section, verbatim>"},
  {"heading": "<Other Heading>", "body": "<the other drafted section, verbatim>"}])
```

The call is all or nothing. It refuses with exit 2 and writes none of them on:

- an empty body (`sp-write-empty-body`): a section with nothing in it is `- none — <reason>`;
- a repeated heading, or one outside the canonical thirteen.

With no server, the CLI takes the same set as a stream on stdin, each body opened by its
`## <Heading>` line: `cq specs section "<slug>" "<Heading>,<Other Heading>" --write`, <!-- cli: fallback -->
with the heredoc delimiter quoted (`<<'BODY'`). The headings in the stream must equal the ones on the
command line. `--clear` beside `--write` accepts an empty body and restores the template's guidance.

## The explicit-none rule

A section with nothing in it is answered `- none — <reason>`, which counts as filled: it says that
someone looked and found nothing.

- A heading present and empty is malformed.
- A heading absent before its own gate is a *not-yet*, and legal.
- Write the explicit none only when the human gave it or evidence shows it. Otherwise leave the
  heading absent, so the gap stays visible.

`specs_write(verb="create", name=<id>)` stamps the frontmatter and `## Problem`; every other heading
is created on first write. `validate` flags a top-level heading outside the canonical thirteen.

## The nine definition sections

`## Problem` … `## Risks`, all gated on `ready`. Keep the set short enough to read in one sitting.

- **`## Problem`** — the problem or opportunity and **why now**, in `glossary.md` vocabulary. One or
  two paragraphs.
- **`## Proposal`** — a short list of outcomes: what will be true afterwards that is not true now.
  Each is something a reviewer can check was delivered. How goes in `## Design`.
- **`## Out of Scope`** — what the spec leaves out and why, including what was deferred.
- **`## Impact`** — declared scope for human review, with one parsed list (below).
- **`## Validation`** — the commands that confirm the spec worked and the output each must produce,
  the fixtures, the invariants that must still hold. A task with no `verify:` falls back to it.
  A measured figure goes beside the command and the key that print it; when the two disagree, fix
  this section before conclude.
- **`## Design`** — each decision with the alternatives weighed and why this one, plus the contracts
  it must respect (`docs/standards/`, the existing code shape, external limits). State a decision as
  a durable rule: `/quenching-specs conclude` distils from here.
- **`## Alternatives Considered`** — alternatives that would have changed the spec's shape, each with
  the reason it lost.
- **`## Open Decisions`** — what is still undecided, and the evidence or the moment that settles each.
  A task may be written to close one.
- **`## Risks`** — what could go wrong, with the mitigation. A risk taken knowingly is
  `ACCEPTED — <why>`. Look for silent failures.

## `## Impact` — the parsed sub-heading

Four sub-headings, the first one machine-checked:

```markdown
### Standards this spec will write into docs/standards/

- `docs/standards/auth/session-tokens.md` — how a session token is minted and revoked

### Standards at `authority: background` this spec may resolve

- `docs/standards/auth/rotation.md` — proves out, promote to `current` if it holds

### Product code this spec expects to touch

- `src/auth/session.ts` — the mint/revoke path

### Process surface this spec expects to touch

- `quenching/references/specs-develop/artifacts.md` — declare the process surface scope
- `quenching/skills/quenching-specs/SKILL.md` — route the revised authoring flow
```

`specs_read(verb="validate")` finds the first sub-heading by its exact text and emits
`sp-impact-uncovered` (warn) for any `docs/standards/**.md` path under it that no `## Tasks` item
names. Without the sub-heading, or with an unfilled `<placeholder>`, nothing is checked. A standard
named here and by a task is written during execution; what the work merely reveals is one
`specs_write(verb="discover")` line, written at conclude
([execution-delegation.md](.agents/quenching/references/specs-execute/execution-delegation.md) §Declared
versus emergent `/docs/`).

The other three are read by the human only. Give every path of the process surface a task: the
reviewer checks that coverage.

## `## Handoff` — small, and refreshed on events

What an executor needs and cannot derive: the state of play, the conventions in force, what was
already tried. Which tasks are done and which commit carried each come from `git log` and
`specs_read(verb="status")`.

It holds a small **global block** plus one block per `### N. <Section>` of `## Tasks`. A task is sent
the global block and the block of its own section.

Rewrite it on four events: the run pauses · a task is written blocked · a discovery is recorded · the
run's last commit lands. Write the part that changed:

- `specs_write(verb="section_write", spec=<id>, heading="Handoff", scope="global", body=<body>)` for
  the global block;
- `scope="current"` for the block of the section with open work, which the tool resolves and creates
  on demand.

## `## Tasks`

Checkboxes `- [ ] <id> <text>` under `### N. <Section>` headings, parsed by
`.agents/quenching/bin/cq specs`. The marker is `-`; any other bullet or a broken box is refused
(`sp-task-malformed`). `specs_write(verb="task", spec=<id>, action="check", task=<id>)` flips a box.

After `approved` the section is append-only: a write that drops an id or changes its text, `verify:`,
`files:` or `cwd:` is refused (`sp-tasks-frozen`); `action="add-files"` adds paths to an open one. Scope leaves by
`action="descope"`, with `replaced_by=<id>` when another task delivers it.

Shape it so `/quenching-specs execute` can walk it top to bottom:

- **Order by dependency**, in coherent sections (setup → core → wiring → tests → standards). Each item
  is one reviewable unit with its own commit.
- **Where dependency leaves a choice, group by file.** A section is the unit execution delegates, so
  tasks over one file in one section cost one read of it. A `[P]` group also lives inside one section.
- **Give each declared standard its own task**, naming the path in the task text:
  `- [ ] 4.1 Write docs/standards/auth/session-tokens.md (authority: current once proved)`.
- **Put verification in the list.** Each section that delivers behavior a user observes has at least
  one `verify:` that exercises it through the real surface: the `cq <verb>` itself, the HTTP call, the
  browser.
- **Leave to conclude what depends on the merge**: a version bump, a changelog entry, a manifest
  re-stamp, the `/docs/` the work revealed. The test is whether the task would exist if this branch
  were never merged.

A concept or a glossary term goes to its OKF home through `/quenching-knowledge learn` or
`/quenching-knowledge define`; a task may name that capture.

## Execution metadata — optional, indented, additive

A checkbox may carry indented metadata lines directly beneath it:

```markdown
- [ ] 3.2 Add rate limiting to the auth middleware
      files: src/middleware/auth.ts, src/config/limits.ts (new)
      pattern: src/middleware/cors.ts
      verify: pnpm test middleware/
      subject: plan/session-tokens: 3.2 Add rate limiting to the auth middleware
```

| Key | What it carries | Use |
| --- | --- | --- |
| `files:` | comma-separated paths this task may touch. `(new)` marks a path about to be created; `(operational)` stands alone and declares a task that writes no repository file. Any other trailing `(…)` is refused (`sp-files-annotation`), and so is an unreadable entry (`sp-files-unreadable`) | bounds the work, and permits handing the task to a sub-agent and marking it `[P]`. Declare it on every delegable task |
| `pattern:` | an existing file to imitate | one path replaces a long description |
| `cwd:` | the directory, relative to the repo root, `verify:` runs from | only when `verify:` cannot resolve from the root |
| `verify:` | the command that proves the task done | runs under the spec's `verification` policy. A pipe without `pipefail` or `PIPESTATUS` hides the exit code: `sp-verify-pipe-masked`; writing the task and `task --check` refuse it. Under `pipefail`, end the pipe in `grep … >/dev/null`: `grep -q`, `grep -m` and `head` close it early and can exit 141 (`sp-verify-pipe-early-close`, warn) |
| `constraint:` | a bound on how the task may be done | read by the executor as it is |
| `subject:` | the subject of the commit that implements the task | written by `task --check --subject` |

`files:` and `verify:` are also read from the checkbox line (`- [ ] 1.1 title — files: a.py — verify: make t`);
an indented line of the same key wins.

### What `files:` must name

The verifier compares the branch's changed paths with the union of the tasks' `files:`, and fails the
branch on a path nobody declared. `## Tasks` is append-only after `approved`, so a path found at build
time costs another task. While writing each task, ask **which tests does this touch?**, and declare
with the source:

| The task | Also declares |
| --- | --- |
| changes code a test covers | that test: every test whose diff the task produces |
| cites a new `cq` verb in a skill, reference or agent body | `quenching/assets/bin/quenching/mcp/catalog.py` |
| adds a verb to a pillar's parser | `quenching/assets/bin/quenching/mcp/coverage.py` and `quenching/tests/test_quenching_mcp_coverage.py` |
| creates, moves, renames or deletes a module under `quenching/tests/fixtures/`, or changes the proof layers or the cost contract | `quenching/README.md`, regenerated in the task with `proof_write(verb="readme", write=true, root="<worktree>")` |
| is the last of a spec in a repository with one changelog fragment per change | the fragment's path (`changelog.d/<id>-*.md`) |
| produces a derived file the deploy does not regenerate (a golden, a hand-written `plugin.json`) | that file |
| adds, removes or renames a flow in a router (a row of the flow table in `quenching/skills/<router>/SKILL.md`) | `quenching/README.md` (the command table row), `docs/project/commands.md` (the derived catalog) and `quenching/tests/test_surface_listings.py` (the per-namespace count) |

**The deploy's mirrors stay out.** What `cq deploy --target . --write` adds or changes under
`.agents/`, `.claude/` and `.opencode/`, and its manifest, is implicit. Declare a mirror in two cases:
the deploy **deletes** it, or `validate` warns `sp-deploy-mirror-undeclared` (the copy is not a key of
`.agents/.quenching-deploy.json`).

### Tasks without a commit

**An operational task declares `files: (operational)`**: a redeploy, a `systemctl is-active`, the
repository gate. The gate task is written like this:

```markdown
- [ ] 4.2 Run the closing gate
      files: (operational)
      verify: <the repository's declared gate>
```

Globs such as `tests/**` there leave a task with no commit that the verifier FAILs
(`sp-gate-task-files` warns before `approved`; `sp-task-no-commit` at the tick). Its `verify:` is its
only proof (`sp-operational-no-verify` warns when absent), and a path beside the marker is refused
(`sp-files-operational`). Readers return `operational: true`, which
is what excuses the commit sha; a task that simply has no `files:` line returns the same empty list
without the flag.

**An abandoned task replaced by another is marked `(dropped → <id>)`** in its line
(`- [x] 1.3 Root por chamada (dropped → 1.6)`), written by `descope` with `replaced_by`. A
replacement may itself be replaced: the chain of markers must end at a live task of this spec
(`sp-dropped-target`). The verifier excuses the missing sha when the task at the end of the chain is
checked and has its own sha, or is checked and `(operational)`. A checked task that
wrote no file is settled the same way: append an operational task and descope the old one to it. A
task descoped with no replacement (`"descoped": true`) owes no sha; its reason goes in `## Outcome`.

**A blocked task** reads `- [!] 2.3 <title> — blocked: <reason>`, written by
`task --block --reason` and skipped by `next`.

### Writing a `verify:`

- **Scope it to what this task could break.**
- **Run it before the fix and see it fail.** Only then does a later exit 0 show that the task did
  something.
- **Over prose**, read the whole file and normalize markup and whitespace before matching.
- **Over a measured figure**, match the figure: `grep '"total": 18552'` fails when it drifts, while
  `grep '"total"'` passes at any value.
- **A Python test** uses `python3 -m unittest discover -s <tests dir> -p test_x.py` from the repo root,
  which puts the tests directory on `sys.path` so sibling helpers import.
  Never `python3 -m unittest <a>.<b>` over a directory with no `__init__.py`: the validator
  refuses it (`sp-verify-unittest-dotted`).

### `[P]` — parallel-eligible

```markdown
- [ ] 3.3 [P] Add the rate-limit config loader
      files: src/config/limits.ts
```

Set it at definition time, right after the id, on tasks whose `files:` are disjoint, that wait
`after:` no sibling and write nothing into `/docs/`. `specs_read(verb="parallel")` checks it. Tasks
without the marker run serially.

### The verification policy is the spec's, not the task's

`per-task` / `per-section` (default) / `end-of-plan`, in frontmatter. It says when the checks run;
`verify:` says what runs.

## `## Discoveries` and `## Outcome`

**`## Discoveries`** takes one line per finding during execution, by `specs_write(verb="discover")`.
Record every finding: `/quenching-specs develop` judges later and resolves each line in place:

```markdown
- the rate limiter double-counts retries -> promoted: fix-retry-accounting
- the config loader is slow on cold start -> dismissed: acceptable, runs once
```

**`## Outcome`** is the archive gate, written at close-out: what shipped, what was left out, what the
next reader needs. For an abandoned spec, the reason it will not be built.
