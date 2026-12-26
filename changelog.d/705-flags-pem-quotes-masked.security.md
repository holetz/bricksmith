`redact_text` hides more: the value after a flag with a secret name (`--password <value>`), the block of a private key,
the value of `authKey` and of a cookie, a value in `()` or `{}` or continued with a backslash, and the rest of an unquoted
value past a `"` or a `)`. The portal's screens, the log and the MCP tools show `<redacted>` where these texts showed the
value. See [Operations](docs/how-to/operations.md).
