A versioned, engine-neutral project description (`bricksmith.description`): `bricksmith project export` writes a
project's tasks, logical and physical outputs, edges with their origin, jobs, declared columns and optional durations
as JSON (format `bricksmith.project-description`, version 1); `bricksmith project check` loads one strictly and refuses
an unknown version with the supported list; `bricksmith project schema` prints the JSON Schema published in
`docs/how-to/project-description.md`.
