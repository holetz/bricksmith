### 3. Derive the pass, and name it
Load what decides the pass:

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/questions.md", sections=["§The pass", "§Who answers"])
components_read(verb="read", path=".agents/quenching/references/specs-develop/spec-driven.md", sections=["§Derived stages"])
```

List the decisions the execution needs, calculate the track (questions.md §Who answers), and pick the stages,
always in this order:

| Stage | Runs when |
| --- | --- |
| discoveries | `## Discoveries` holds a line nobody resolved |
| compose | the spec is not yet `ready` |
| refine | a refine signal fired (questions.md §Refine), the input asked for it, or the spec was already `ready` when this command was invoked; `autonomous` skips it |
| approval | always |

Step 3d runs only when the human asked, in words or with `--with-surface`, to refine the process
surface too. It plans that surface as the first task group and changes none of the stages above.

Then name in one narration, before the first question: the stages in order, the track, whether the
human will be asked anything and in which rounds, and each stage's stop condition.
**Done when:** the pass's stages are named in order, with the track and each stop condition.

The sub-steps run after this one, each from its own file:

Run it from [step 3b](.agents/skills/quenching-specs/references/specs-develop/step-3b-load.md), read whole.

Run it from [step 3c](.agents/skills/quenching-specs/references/specs-develop/step-3c-sweep.md), read whole.

Run it from [step 3d](.agents/skills/quenching-specs/references/specs-develop/step-3d-surface.md), read whole.
