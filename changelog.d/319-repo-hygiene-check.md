`bricksmith hygiene check` fails a project repository on tracked files over a size cap, notebooks with saved
outputs, paths with whitespace or non-ASCII characters, force-added ignored files and top-level folders not
declared in `[hygiene]` of `bricksmith.toml`. The project template declares its folders and runs the check from
its starter test, so a rendered project's `pytest` enforces it once the project is a git repository.
