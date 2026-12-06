# `standards/` — how this project does it

The current standards bricksmith follows (`type: standard`), one concept per file, grouped by subject.
Architecture decisions keep the history behind a rule in [decisions/](../decisions/index.md); direction
lives in [vision/](../vision/index.md).

## Subtopics

* [data-modeling/](data-modeling/index.md) — grain and keys, table types, joins and cardinality, collapsing a source to the grain
* [design/](design/index.md) — the design source (`.design/tokens.json`), the brand narrative and the production gate for generated artifacts
* [naming/](naming/index.md) — column and table naming conventions, description writing and the opt-in `builtin:prefixed` preset

## Current docs

<!-- BEGIN GENERATED: rebuilt from disk by `cq knowledge listing --write` — DO NOT edit by hand. -->
### design/

| Doc | Covers |
| --- | --- |
| [brand.md](design/brand.md) | The visual north star, token roles, component vocabulary, and brand commitments projected into DESIGN.md |
| [production.md](design/production.md) | The gate for producing a branded artifact from one token source across web, Typst, and PDF |

### data-modeling/

| Doc | Covers |
| --- | --- |
| [collapse-to-grain.md](data-modeling/collapse-to-grain.md) | How to reduce a many-row source to the target grain with a deterministic rule |
| [grain-and-keys.md](data-modeling/grain-and-keys.md) | How to choose a table's grain, declare its keys and prove the grain holds |
| [joins-and-cardinality.md](data-modeling/joins-and-cardinality.md) | How to state and prove the cardinality of a join so rows are neither lost nor multiplied |
| [table-types.md](data-modeling/table-types.md) | Which table base fits which grain and update pattern |

### naming/

| Doc | Covers |
| --- | --- |
| [column-names.md](naming/column-names.md) | Role and type prefixes for column names, and the order of the name's parts |
| [descriptions.md](naming/descriptions.md) | How to write table and column descriptions that people and text-to-SQL tools can use |
| [table-names.md](naming/table-names.md) | Table-type prefixes and version suffixes for table names |
<!-- END GENERATED -->
