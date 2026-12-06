---
type: how-to
title: "Repository hygiene check"
description: "How to check a project repository for oversized files, notebooks with saved outputs, awkward paths, force-added ignored files and undeclared top-level folders with bricksmith hygiene check."
resource: "src/bricksmith/hygiene/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# Repository hygiene check

`bricksmith hygiene check` reads the files the git index of a project tracks and fails when one
breaks a hygiene rule. It runs offline, needs only `git`, and looks at tracked files only:
untracked and ignored files on disk are not the repository's content.

```bash
uv run bricksmith hygiene check                 # the current directory, the root of a git work tree
uv run bricksmith hygiene check --json --project path/to/project
```

Exit `0` means clean, `4` means at least one violation, `3` means the directory is not the root of
a git work tree (or `git` is missing, or `[hygiene]` is invalid).

## Rules

| Rule | Fails when |
| --- | --- |
| `file_too_large` | a tracked file is larger than `max_file_bytes` (default 1000000) |
| `notebook_outputs` | a tracked `.ipynb` has a cell with saved outputs |
| `notebook_unreadable` | a tracked `.ipynb` is not valid notebook JSON |
| `path_characters` | a tracked path holds whitespace or a non-ASCII character |
| `ignored_tracked` | a tracked file matches the ignore rules (it was force-added) |
| `undeclared_folder` | a top-level folder holding tracked files is not declared in `folders` |

Dot-folders such as `.github` count as top-level folders and are declared like any other. With no
`folders` declared, every top-level folder is reported: the layout is always explicit.

## Configure

In `bricksmith.toml` at the project root:

```toml
[hygiene]
folders = ["catalogs", "registry", "tests"]
max_file_bytes = 1000000
```

`--max-file-bytes N` and a repeatable `--folder NAME` override the table for one run.

## Fix a violation

- Clear notebook outputs before committing (`jupyter nbconvert --clear-output --inplace <file>` or
  the editor's clear-all).
- Rename paths to ASCII without spaces (`git mv "old name.py" old_name.py`).
- Remove a force-added file from the index with `git rm --cached <file>`, or narrow the ignore rule
  if the file belongs in the repository.
- Keep large data out of git; put it in a volume or an artifact store.
- Declare a new top-level folder in `[hygiene] folders` before committing into it.

## In the template

Projects rendered from the [template](template.md) declare `[hygiene]` and run the check from
`tests/unit/test_project.py`, so their `pytest` gate enforces it once the project is a git
repository; before the first commit the test is skipped.

## From Python

```python
from bricksmith.hygiene import check_repository

report = check_repository("path/to/project")
for finding in report.findings:
    print(finding.rule, finding.path, finding.message)
```
