`bricksmith quality counterfactual --task X --rev-a A --rev-b B --period P` runs one task at two Git revisions
on identical frozen inputs (Delta inputs pinned by version, others materialized once) and the same reference
date, captures what each writes without touching the workspace and gates the outputs on their declared
`primary_key` (`--key` overrides). `bricksmith.quality.counterfactual.run_counterfactual` is the library form.
See [Comparing data and checking quality](docs/how-to/quality.md).
