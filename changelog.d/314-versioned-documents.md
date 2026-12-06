Documents can be versioned and traced to code. `bricksmith documents check` validates a Markdown document's TOML front
matter (`version`, `status`, `owner`, `sources`) and every citation `path@sha:lines` it carries, rejecting one whose
file changed after that sha; `documents affected --base REF` lists the documents citing files changed in a diff; and
`documents publish --apply` stores an issued version in a volume with a manifest (sha256, revision), never overwriting
an existing version. A Free Edition run published a synthetic document and had a changed republish refused. See
[Versioned documents](docs/how-to/documents.md).
