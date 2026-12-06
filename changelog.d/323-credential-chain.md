Credential chain: `bricksmith.io.chain_resolver(WorkspaceSource(...), KeyringSource(), EnvSource())` resolves a
`secret:<scope>/<key>` reference from the first source that has a value (workspace secrets, the local OS keyring or a
`BRICKSMITH_SECRET_<SCOPE>__<KEY>` variable), registers every value in a redactor and names each source's reason,
never a value, when none answers. `bricksmith credentials set|delete|which` stores a local credential in the keyring
(value read from stdin or a hidden prompt) and names the answering source. The keyring needs the new
`bricksmith[keyring]` extra. See [External I/O](docs/how-to/external-io.md#credential-chain).
