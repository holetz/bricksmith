The portal no longer waits for its slowest panel: summaries are computed concurrently, cached per user (fresh for 30 s,
then served while a new one is computed) and warmed when `bricksmith portal serve` starts. `/api/panels` waits at most
0.25 s and `/api/summary` 1.5 s for a summary they do not hold; a panel still computing shows `unknown` with *the
summary is still loading* (`"pending": true`) and the shell re-reads the list until it lands. On Free Edition the cold
home screen went from 16.9 s to 1.4 s and warm reads answer in milliseconds. `ReadCache` keeps serving a stale entry
to every read while its one refresh runs, and gains `peek`. See [Project portal](docs/how-to/portal.md).
