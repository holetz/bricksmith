### 3c. Run the dependency sweep — once per spec
Skip where `### Mapa de dependências` already sits under `## Design`. Otherwise load the rule of the
sub-agent:

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/questions.md", sections=["§Gathering the evidence"])
```

Dispatch one read-only `Task` sub-agent under the **wider** profile of that section, briefed with
whichever of `## Problem` and `## Proposal` is filled. It returns one table:

- every file the proposal's area touches or is touched by, and what breaks or goes orphaned if it
  changes;
- for each behavior the proposal changes or inverts, the tests whose assertions pin it (a `grep` of
  the tests for the old literal or outcome). Each is also a `files:` entry of the task that changes
  the contract.

Without a `Task` tool, run the sweep inline under the same profile and write
`(varredura inline: executor sem Task)` on the map's date line.

Keep the table for step 7, which writes it, dated, as `### Mapa de dependências` under `## Design`.
**Done when:** the spec already carries a map, or this pass holds the table to write at step 7.
