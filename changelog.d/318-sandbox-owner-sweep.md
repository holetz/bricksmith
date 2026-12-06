A project can declare `[sandbox] target = "<target>"` in `bricksmith.toml`: every table and view write of a run on
that target carries an owner tag (`bricksmith.sandbox.owner`, `.change`, `.expires` properties and the same facts in
the commit `userMetadata`), and `bricksmith sandbox sweep` lists the target's expired or stale untagged objects,
dropping them only with `--apply` and never outside the sandbox schemas.
See [Writing tables from tasks](docs/how-to/writes.md#sandbox-owner-tags-and-sweep).
