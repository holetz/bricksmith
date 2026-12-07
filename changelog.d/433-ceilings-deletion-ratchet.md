`bricksmith registry debt --against <ref>` fails when the working ceilings file was deleted while the ref still holds
one: every rule at the ref is reported as raised and the debt is checked against the ref's ceilings, so deleting the
file no longer bypasses the ratchet. See [Registry](docs/how-to/registry.md#ceilings-that-only-decrease).
