# `standards/` — how this project does it

The current standards bricksmith follows (`type: standard`), one concept per file, grouped by subject.
Architecture decisions keep the history behind a rule in [decisions/](../decisions/index.md); direction
lives in [vision/](../vision/index.md).

## Subtopics

* [code/](code/index.md) — Spark performance, code conventions, AI coding guidelines, validation and Delta/Unity Catalog pitfalls
* [data-modeling/](data-modeling/index.md) — grain and keys, table types, joins and cardinality, collapsing a source to the grain
* [design/](design/index.md) — the design source (`.design/tokens.json`), the brand narrative and the production gate for generated artifacts
* [modeling/](modeling/index.md) — decision guides for statistical models: samples and event, model family, binning and WoE, calibration, rejects and low-default portfolios
* [naming/](naming/index.md) — column and table naming conventions, description writing and the opt-in `builtin:prefixed` preset

## Current docs

<!-- BEGIN GENERATED: rebuilt from disk by `cq knowledge listing --write` — DO NOT edit by hand. -->
### design/

| Doc | Covers |
| --- | --- |
| [brand.md](design/brand.md) | The visual north star, token roles, the frame, density and single-accent rules of the screens, and the brand commitments projected into DESIGN.md |
| [production.md](design/production.md) | The gate for producing a branded artifact from one token source across web, Typst, and PDF |
| [read-outcomes.md](design/read-outcomes.md) | The four outcomes of a read (read, empty, partial, failed), what a screen may say for each, and where the words come from |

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

### code/

| Doc | Covers |
| --- | --- |
| [ai-coding.md](code/ai-coding.md) | How to use an AI coding assistant on a bricksmith project so its changes stay small, proven and reviewable |
| [conventions.md](code/conventions.md) | How project code is laid out, named, typed and kept importable in a bricksmith project |
| [delta-pitfalls.md](code/delta-pitfalls.md) | Table operations whose side effects on history, access policies and schema surprise people, and the safe way to do each |
| [spark-performance.md](code/spark-performance.md) | Five rules that keep Spark jobs from moving, recomputing or scanning more data than they need |
| [validation.md](code/validation.md) | How a change to project code is proven before it merges: local gate, synthetic tests and live proofs |

### modeling/

| Doc | Covers |
| --- | --- |
| [binning-and-woe.md](modeling/binning-and-woe.md) | How to decide when to encode variables with weight of evidence, and which bins to accept |
| [imbalance-and-calibration.md](modeling/imbalance-and-calibration.md) | How to handle rare events without distorting the predicted probabilities, and how to calibrate and check them |
| [model-family.md](modeling/model-family.md) | How to choose between logistic regression and tree ensembles from constraints and a measured gain |
| [rejects-and-low-default.md](modeling/rejects-and-low-default.md) | How to proceed when outcomes are missing for rejected cases or when a portfolio has almost no events |
| [sample-and-event.md](modeling/sample-and-event.md) | How to define the event, its horizon and the development samples, and what to check for leakage and sample size |
<!-- END GENERATED -->
