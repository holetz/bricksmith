# `standards/` — how this project does it

The current standards bricksmith follows (`type: standard`), one concept per file, grouped by subject.
Architecture decisions keep the history behind a rule in [decisions/](../decisions/index.md); direction
lives in [vision/](../vision/index.md).

## Subtopics

* [design/](design/index.md) — the design source (`.design/tokens.json`), the brand narrative and the production gate for generated artifacts
* [naming/](naming/index.md) — column and table naming conventions, description writing and the opt-in `builtin:prefixed` preset

## Current docs

<!-- BEGIN GENERATED: rebuilt from disk by `cq knowledge listing --write` — DO NOT edit by hand. -->
### design/

| Doc | Covers |
| --- | --- |
| [brand.md](design/brand.md) | The visual north star, token roles, component vocabulary, and brand commitments projected into DESIGN.md |
| [production.md](design/production.md) | The gate for producing a branded artifact from one token source across web, Typst, and PDF |

### naming/

| Doc | Covers |
| --- | --- |
| [column-names.md](naming/column-names.md) | Role and type prefixes for column names, and the order of the name's parts |
| [descriptions.md](naming/descriptions.md) | How to write table and column descriptions that people and text-to-SQL tools can use |
| [table-names.md](naming/table-names.md) | Table-type prefixes and version suffixes for table names |
<!-- END GENERATED -->
