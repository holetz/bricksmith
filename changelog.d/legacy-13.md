The portal gains the **Stability** and **Model monitoring** panels: the monitoring app's own pages (overview, series,
alerts, runs, marks, parameters and replay) over its routes, now mountable as `register_routes` and served by the
portal at `/api/monitoring` with the same roles, append-only writes and `--read-only` refusal. Each summary counts
critical and attention entities and its inbox lists critical alerts and limit proposals awaiting approval;
`[portal.monitoring]` in `bricksmith.toml` names the scope, prefixes, settings table and job. A panel may now mount an
ASGI application (`Panel.mount`) and keep a `[portal.<name>]` table.
