`bricksmith.monitor.genie` and `bricksmith monitor genie` measure Genie agent answer quality and drift from the usage and
benchmark rows: pass rate and its drop, new BAD questions, generated-SQL shape changes, and failure, negative-rating and
unanswered rates. Declared alert rules (with defaults) fire `genie_quality` alerts naming agent, revision and target
through `AlertNotifier`, and `--changed-table` (or `bricksmith.affected.spaces_reading`) lists the agents to
re-benchmark after a source change. See [Monitor answer quality and drift](docs/how-to/genie-spaces.md#monitor-answer-quality-and-drift).
