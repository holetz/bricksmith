### 3d. Enumerate the surface refinement
Runs only on the ask step 3 identified. Load and follow
[questions.md](.agents/quenching/references/specs-develop/questions.md) §Surface refinement: this
pass plans the surface, and `/quenching-specs execute` writes it.

1. List every opportunity found while forming the objective: a workflow, a skill, a reference, the
   structure that holds them, an automation. Each becomes a task of the group or one
   `## Discoveries` line.
2. Draft `### 1. Process surface` as the first group of `## Tasks`, ahead of the tasks that rely on
   the new behaviour. Every item carries `files:` and `verify:`, and no `[P]` crosses the group.
3. Declare the paths under `## Impact`, in the `Process surface this spec expects to touch` list
   ([artifacts.md](.agents/quenching/references/specs-develop/artifacts.md) §`## Impact` — the parsed sub-heading),
   and name every declared path in a task.
4. Where the plan needs current practice, delegate to the research profile of §Surface refinement and
   keep its table in `## Alternatives Considered` or `## Design`.

Ask the human only what evidence does not answer, under the pass's track.
**Done when:** every declared surface path is named by a task carrying `files:` and `verify:`,
`specs_read(verb="parallel", spec=<id>)` exits 0 in step 7, and nothing outside the
spec was written.
