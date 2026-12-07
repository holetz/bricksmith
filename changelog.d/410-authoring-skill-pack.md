The library ships a first pack of five router skills for coding agents (`bricksmith-run`, `bricksmith-deploy-review`,
`bricksmith-diagnose`, `bricksmith-registry`, `bricksmith-panel-check`) and `bricksmith agents lint`, which checks that
every step of a skill is one registered command with `--json`, that done is an exit code, that `--apply` follows a
preview and that each file stays within its size budget. See [Agent skills](docs/how-to/agent-skills.md).
