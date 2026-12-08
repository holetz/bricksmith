**Elastic worker launcher**: `bricksmith.runner.launcher` decides per worker class how many queue workers to start,
hold and stop under a declared cost-per-hour ceiling. A worker starts only while the uncovered ready work per worker
(alive and starting, plus one) exceeds the class's startup, so quick tasks start no extra worker; the critical path
may bypass that threshold; idle workers are held only for imminent tasks that free capacity does not cover, and the
hold expires when a dependency overruns its estimate. `run_launcher` drives a worker pool (`ThreadWorkerPool` in
process) over a frozen queue and logs every cycle with its reasons. `bricksmith run simulate --elastic --ceiling
PER_HOUR [--max-workers [CLASS=]N]` replays a recorded run with the launcher against the fixed pool.
