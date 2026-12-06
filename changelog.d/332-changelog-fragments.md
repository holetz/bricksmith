Unreleased changelog entries are now one Markdown file per change under `changelog.d/` (`<spec id>-<handle>.md`, or
`.security.md` for a security fix), so parallel branches no longer conflict on the top of `## Unreleased`.
`python scripts/changelog.py check` validates the fragments (the test suite runs it), `render` prints the bullets in a
stable order (security first, then newest spec id) and `release <version>` previews the new `## <version>` section;
`--apply` writes it into `CHANGELOG.md` and deletes the consumed fragments. Existing Unreleased bullets moved into
`changelog.d/` with no text change. See [`changelog.d/README.md`](changelog.d/README.md) and `CONTRIBUTING.md`.
