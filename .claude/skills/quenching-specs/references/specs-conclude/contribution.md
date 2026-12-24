# /quenching-specs conclude — the contribution to key results

Loaded only when `status` carries `objectives`, from
[step-4-outcome.md](.agents/skills/quenching-specs/references/specs-conclude/step-4-outcome.md).

Read the objectives whose `state` is `active` in `specs_read(verb="okrs")` and set each key result's
`when` against what the spec delivered. It may contribute to none, one or several, **three at most**;
`planned` contributions stamped at develop (`specs_read(verb="artifact_read", spec=<id>, name="okr.json")`)
are settled here, or retired when the work did not deliver them.

| Key result | What you have | Write |
| --- | --- | --- |
| `measure` | a number you measured or were given, or a calculation from one | `value`, `unit`, `basis`, `evidence`, `why` |
| `measure` | no measurement | `status="pending"` and `why`, no number |
| `participation` | the delivery meets `when` | `why` alone |

A call without `status` concludes a `planned` contribution: `linked` on a participation, and on a
measure `valued` with a `value`, else `pending`.

```text
specs_write(verb="okr_link", spec=<id>, okr=<objective>, kr=<result>, value="<number>", unit="<the result's unit>", basis="<measured|estimated>", evidence="<command, report or calculation>", why="<this spec's share, one line>")
```

- **Only a number with evidence.** `measured` is what a command or report showed; `estimated` is a
  calculation, and `evidence` carries it. Measure what the result's `how` asks; measuring an external
  system on your own is out, and a missing measurement never holds the conclude.
- **The unit is the result's**: convert in the open, with the conversion in `evidence`, or leave it
  `pending`. A shared gain of an epic is split, and `why` says this spec's share.
- **A doubtful fit is not recorded**: leave the PO a note,
  `specs_write(verb="note", target=<id>, subject="question", text="<objective>/<result>: <the doubt>")`.
- The values are public text: no name, e-mail or secret.
- A refusal is read and reported; it never stops the conclude. `--outcome abandoned` records nothing
  and retires what was `planned` (`remove=true`).

**Later.** A measurement that comes after the conclude, or a correction, is the same call on the
archived spec; `remove=true` with a `why` retires one.

**Done when:** each contribution is written, or the report says the spec contributes to no key result.
