# /quenching-git release — step 2, select

```bash
git fetch <remote>
```
```text
git_read(verb="inventory")
specs_read(verb="status", specs=["<id>", …])   # title, stage and records.integrationDecision of each listed id
specs_read(verb="flow")                        # production.overAge
```
Read each listed spec's `dependsOn` with `cq specs depends <id> --json`. <!-- cli: no tool reads it -->

**What can go.** A `blocked`, `reverted` or `doubtful` row cannot: show its `remedy`; `doubtful`
is an equal patch or a copy in part, and waits for a person (a sub-agent returns `needs-human:`). `integrationDecision`
`include` is pre-selected; `revert`, and `defer` whose `until` has not passed, start left out. Under
`promotion: merge` everything goes, and only the creation below runs.

**One decision sheet** ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md)
§1) lists the specs in entry order with age, over-age mark and decision, then the proposal and the
alternatives. **The set is closed over `dependsOn`**: a dependency still in the inventory enters the
proposal by name, with the spec that brings it. `probableDependencies` left out are warnings.
`specs:` with `autonomous` is the answer, unless it leaves a `dependsOn` out: then ask. A sub-agent
without an answer returns `STATE: blocked`, `NOTE: needs-human:` carrying the sheet.

**One spec** conducts its own release: nothing is created. **Several** → a release spec, a composite:
```text
specs_write(verb="create", name="release-<YYYY-MM-DD>", title="Release <YYYY-MM-DD> — <n>", type="<settings.workItemType>",
  sections=[{"heading": "Problem", "body": <what this release carries>},
            {"heading": "Out of Scope", "body": <each spec that stays on the integration branch, and why>}])
specs_write(verb="link_add", epic=<release>, members=[{"spec": <id>}, …])
```
Omit `type` when undeclared. The title is what marks it as a release; keep its shape.
