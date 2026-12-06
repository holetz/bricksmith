`bricksmith portal` serves the project portal (`portal` extra): one no-build shell over panels, plain-Python objects
registered as built-ins or through the `bricksmith.portal.panels` entry points, each with a summary state, an inbox
and named reads; a panel that fails becomes `unknown` with its reason. Locally it listens on loopback behind a
one-use link and a strict cookie (or a bearer token); `serve --json` prints one handshake line for a desktop parent;
`--on-behalf-of` runs it as a Databricks App. `portal panels` prints every summary without a server, and the
`[portal]` table of `bricksmith.toml` sets the profile, warehouse, panels and refresh.
