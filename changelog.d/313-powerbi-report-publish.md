Power BI delivery for any project. `bricksmith powerbi publish <file>` uploads a report file with a service principal,
a dry run by default and a publish only with `--apply`, and polls the import to success. With `--artifacts DIR` each
published file is kept as an immutable version (`v1`, `v2`, ...) with a `manifest.json` carrying its sha256 and a
`LATEST` pointer file; versions are never overwritten and identical bytes reuse the newest one.
`bricksmith.powerbi.refresh.wait_for_refresh` triggers a semantic model refresh from a job task and polls it to a final
state: an already running refresh (HTTP 409) is a warning, a failed one fails the task. The live proof is unproven
without a Power BI tenant. See [Power BI publish](docs/how-to/powerbi-publish.md).
