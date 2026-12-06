Large files move through volumes as streams. `ArtifactStore.upload_file` and `download_file` copy in 1 MiB chunks, never
load the file whole and return the byte count and SHA-256 (a download appears only once complete); `mkdir`,
`list(recursive=True)` and `delete(recursive=True)` work on both volume clients, and a custom byte-only client keeps
working for the byte calls. `ModelVolumePaths` gives a model its `tables`, `tracking` and `artifacts` subpaths and creates
them only for development environments. A Free Edition run moved a 100 MiB file with matching checksums. See
[External I/O](docs/how-to/external-io.md).
