The monitoring app answers with fewer warehouse round trips, with the same payloads. `monitoring_app(serving=True)`
and `app_command(serving=True)` pass `--serving` without a Lakebase instance, so `status` and `alerts` read the small
serving tables; the alerts overlay reads each entity's latest finished run with one grouped statement
(`latest_finished` on both monitors' operations) instead of up to 1,000 runs; each monitor's data-version probe is
one statement instead of two or three; and the read cache coalesces concurrent probes and misses of the same key
(single flight), so the page's parallel reads of one entity pay one probe and one computation each.
