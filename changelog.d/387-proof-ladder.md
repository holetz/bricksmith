A paid load now needs a proof ladder: `run apply` and `run submit --apply` on any environment other than `free`
refuse until a plan proof (`run apply --dry-run`) and a small-slice proof (a real `run apply --slice` narrower than
`all`) are recorded for the same clean code revision in `.bricksmith/proofs/ledger.json`. `--waive-proof REASON`
runs without them and records the reason, shown in the summary, `--json` and the `--report` file. See
[Planning, running and replaying tasks](docs/how-to/running.md).
