`bricksmith bundle genie-test --space <key>` is a quality gate for a declared, deployed Genie space: it asks each
sample question through the Conversation API and fails those that never reach a successfully executed SQL statement,
checks in query history that the SQL ran as the asking identity, and with `--benchmark` runs a benchmark evaluation,
stores it under `.bricksmith/genie/<key>/` and exits 4 on any question that went from pass to fail since the previous
run. See [Genie spaces as code](docs/how-to/genie-spaces.md).
