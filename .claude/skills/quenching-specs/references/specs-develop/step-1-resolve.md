### 1. Resolve the spec, and announce where it lives
Resolve `cq` and the section reader per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool, §Write the resolved path literally on every invocation; branch on the **exit
code** (0 ok · 1 findings · 2 refusal) and the `--json`.

Take the id from the input or the conversation. With neither, run `specs_read(verb="list")` and ask
on a decision sheet, the most recently modified spec as option A. Two matches for one id exit 2:
report both paths and stop. An archived spec has nothing to develop: say so and stop.

Make the one call this step and step 2 share, `specs_read(verb="status", spec=<id>)`, and announce
its `path` (the card's URL, or the spec's location on the `quenching` branch) and how to override
the choice.
**Done when:** one spec is resolved and its URL or location has been announced.
