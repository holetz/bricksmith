---
type: decision
title: "0039. A unit migration proves jobs and Genie spaces before the first unbind, not catalogs, schemas or volumes"
description: "Amends decision 0037: only a job name and a Genie title are resolved against the workspace before the first unbind; a catalog, schema, volume or declared Genie id is bound as taken, so the CLI refuses a never-deployed one at its own step."
resource: "src/bricksmith/dab/migrate.py"
timestamp: "2026-12-08T12:00:00-03:00"
audience: both
authority: current
---

# 0039. A unit migration proves jobs and Genie spaces before the first unbind, not catalogs, schemas or volumes

## Status

Accepted. It amends decision 0037, whose "Resolve everything first" bullet and the `--from-project` note on a
mismatch overstate what `--apply` proves; the rest of 0037 stands.

## Context

Decision 0037 says `--apply` resolves every identity before the first unbind, so a name that does not resolve leaves
nothing unbound, and that a project-root address the root never deployed fails that resolution. That holds for a job
(by deployed name) and for a Genie space matched by title. A catalog, schema, volume or declared Genie id is known
offline and is taken as-is: nothing asks the workspace whether it was deployed. With a mix, earlier unbinds can run
before the CLI refuses the one that was never deployed.

## Decision

- **Narrow the claim, keep the behavior.** Before the first unbind, `--apply` proves only job names and Genie titles
  (exit 4 when missing or ambiguous). Catalog, schema, volume and declared Genie ids are bound as-is and are not
  proven deployed.
- **A refusal later is reported, not hidden.** A never-deployed address of those kinds is refused by the Databricks
  CLI at its own step, after earlier steps ran; the report shows `failed` and `not run`, and a rerun finishes the rest.
- **Proof for the offline kinds is a separate capability.** It needs workspace ports for catalogs, schemas and volumes
  and a live proof, so it is not part of this decision.

## Consequences

- The how-to and the `migrate.py` docstrings state the narrowed claim; users check the preview against what the
  root deployed before `--apply`.
- A later decision may add workspace proof for the offline kinds and supersede this one.
