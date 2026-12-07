Numbers contract: `bricksmith quality numbers --contract numbers.toml` ties each published measure to a check query at
the source with a tolerance and periods. Both sides are pinned to their current Delta table versions before any query
runs; each measure answers passed, failed or not verified (`unavailable`, for a view or a failing query) with a reason.
The versioned, fingerprinted evidence names the table versions compared (`--evidence-dir` stores it) and feeds the
regression gate (exit 0 pass, 4 fail). See [Comparing data and checking quality](docs/how-to/quality.md#numbers-contract).
