The project template's `.gitignore` ignores `.bricksmith/proofs/`, so a generated project keeps its local proof
ledger out of Git as [the proof ladder guidance](docs/how-to/running.md) asks; the template also ignores the whole
`.bricksmith/` directory (local run state), so Genie benchmark history is shared only with `git add -f`.
