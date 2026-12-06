# Changelog fragments

Every unreleased change is one Markdown file in this directory, so parallel branches never edit the
same lines of `CHANGELOG.md`.

- **Name**: `<spec id>-<handle>.md`, lowercase letters, digits and hyphens (for example `332-changelog-fragments.md`).
  Use `<name>.security.md` for a security fix; security entries render first. The leading number orders entries,
  newest first; entries without one (the `legacy-NN` files) follow by name.
- **Content**: exactly one entry, written as the bullet text without the leading `- `, continuation lines unindented,
  no blank line inside. Security fixes link their advisory.
- **Check**: `python scripts/changelog.py check` (the test suite runs it too).
- **Preview a release**: `python scripts/changelog.py release <version>`; add `--apply` to write the `## <version>`
  section into `CHANGELOG.md` and delete the consumed fragments.

Never add bullets under `## Unreleased` in `CHANGELOG.md`.
