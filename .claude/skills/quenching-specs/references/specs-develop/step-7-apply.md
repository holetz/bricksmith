### 7. Apply, verify, and record what the pass earned
**Ask the epic's authorization first, where it applies.** When a task's `files:` touches the surface
of the verifier's checks 9 and 10 (a hook, settings, a workflow, a grant, the gate) and the spec
belongs to an epic, ask the human once whether the epic's `## Design` authorizes it (a sub-agent
returns `needs-human:`), and write the dated bullet naming the spec id or the path to that
`## Design` before `execute`.

**Only when step 1's `status` carries `objectives`**, read `specs_read(verb="okrs")`: a spec that clearly
targets an active `measure` result gets a `files: (operational)` task, ordered first, that measures the
baseline before the change, and after the sections the link
`specs_write(verb="okr_link", spec=<id>, okr=<objective>, kr=<result>, status="planned", why="<one line>")`.

**Only when the design rests on work no agent does and somebody outside this conversation owes** (a
definition from another area, an access, an acceptance, a meeting's decision), propose a human step,
unless `status.steps` already names it:
`specs_write(verb="step_set", step=<slug>, name="<what has to happen>", add=[<id>], due=<date the person gave>)`.
It is born `proposed`, holds the build like an open one, and only a person confirms, closes or drops
it. A question this conversation answers goes to `## Open Decisions`, another spec to `depends`, and
the text is public: no person, company or meeting content.

Then send the whole application in one turn, in this order.

**1. The sections**, all in one write, which creates or replaces each heading in canonical position:

```text
specs_write(verb="section_write", spec=<id>, sections=[
  {"heading": "<Heading>", "body": "<the drafted section, verbatim>"},
  {"heading": "<Other Heading>", "body": "<the other drafted section, verbatim>"}])
```

A section with nothing in it is `- none — <reason>`
([spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md) §The gates). A repeated
or non-canonical heading refuses (exit 2) and writes none of them.

**2. The parked follow-ups**, one `specs_write(verb="discover", spec=<id>, text="<finding>")` each.

**3. The records the pass earned**
([questions.md](.agents/quenching/references/specs-develop/questions.md) §Recording the pass):

| Record | When | Call |
| --- | --- | --- |
| `refined: {mode, date}` | compose or refine ran; `mode` is the deepest reached | `specs_write(verb="record", spec=<id>, name="refined", fields={"mode": "<compose\|refine>", "date": "<today>"})` |
| `verification` | the human chose a policy | `specs_write(verb="verification", spec=<id>, policy=<per-task\|per-section\|end-of-plan>)` |
| `tags` | the pass changed the scope, or the capture presumed wrong | `specs_write(verb="tags", spec=<id>, value="a,b,c")` — replaces the list, so include the subject's fixed tags |
| `title` | the scope changed and the title no longer describes it | `specs_write(verb="title", spec=<id>, title=<text>)` |
| `humanEffort` | step 4 found an exception | `specs_write(verb="effort", spec=<id>, decide=<n>, review=<n>, act=<n>, why=<reasons, one line, no e-mail>)` — `sp-effort-pinned` means a person's value stands: leave it |
| `complexity` (in `priority`) | the human approved the new level (step 8) | `specs_write(verb="record", spec=<id>, name="priority", fields={"complexity": "<level>", "date": "<today>"})` |

`approved` waits for step 8, because it needs `ready` proved by the read below.

**4. Where the pass landed**: `specs_read(verb="validate", spec=<id>)`,
`specs_read(verb="status", spec=<id>)` and, when `## Tasks` changed,
`specs_read(verb="parallel", spec=<id>)`, which exits 1 naming a `[P]` group whose `files:` overlap.
Fix that group now: execution refuses it.

**5. A PO note, only if actionable, then `specs_external(verb="push")`:**
`components_read(verb="read", path=".agents/quenching/references/specs-develop/notes.md", sections=["§Writing a note"])`.

On the git store these writes stay in the clone until the next sync point
(`git_external(verb="push")`, `git_external(verb="pr_create")`, `specs_external(verb="push")`).
**Done when:** the one edit is written, the records it earned are stamped, and validate, `status`
and, where `## Tasks` changed, `parallel` have run.
