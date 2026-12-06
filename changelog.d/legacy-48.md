The deployed monitoring app is proven on Free Edition. Runs inside a Databricks runtime with no profile or host now use
the ambient Spark session and authentication; the text run summary prints a failed task's error; the app starts the
reprocess run with its own identity (the platform has no `jobs` user scope) and logs the traceback of an unexpected
error. The how-to documents the `uv` install route (`pyproject.toml` + `uv.lock`, Python 3.12) and the allowed hosts.
