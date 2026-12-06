The monitoring app can cache its reads (`bricksmith app` turns it on; `--no-cache`, `--cache-size`,
`--cache-probe-seconds`, `--cache-stale-seconds`): an in-memory LRU keyed by user, monitor, read and query, versioned
by a cheap probe of the latest finished run and the latest decision (`version()` on both operations), served
stale-while-revalidate, with `ETag` / `304`, `x-cache` and hit-rate counters at `/api/cache`. A decision or a mark
drops exactly the reads it can change; one user never receives another's cached rows.
