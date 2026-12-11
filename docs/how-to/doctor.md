---
type: how-to
title: "Project doctor"
description: "How to check a machine and project for missing prerequisites, an editable install pointing at another tree, lock drift and unknown environment keys with bricksmith doctor, which diagnoses and never installs."
resource: "src/bricksmith/doctor.py, src/bricksmith/cli/doctor_group.py"
timestamp: "2026-12-06T22:00:00-03:00"
audience: both
authority: current
---

# Project doctor

`bricksmith doctor` checks the prerequisites of a project and prints, for every failure, a stable
code and the instruction that fixes it. It is read-only: it never installs, creates or edits
anything, and it makes no remote call.

```bash
uv run bricksmith doctor                          # the current directory
uv run bricksmith doctor --json --project path/to/project --profile free
```

Exit `0` means no check failed; `3` means at least one failed. A `skipped` check (nothing to
compare) is neither.

## Checks

| Code | Fails when | Instruction |
| --- | --- | --- |
| `DR001` | Python is older than 3.12 | use a newer Python |
| `DR002` | `uv` is not on `PATH` | install uv |
| `DR003` | no virtual environment is active | use `uv run` or activate `.venv` |
| `DR004` | the `databricks` CLI is not on `PATH` | install the Databricks CLI |
| `DR005` | the selected profile is not in the config file, or exported credentials conflict with it | define the profile, unset the variables |
| `DR006` | the editable install points at another tree | `uv sync` from this tree |
| `DR007` | `uv.lock` differs from `pyproject.toml` (`uv lock --check`) | `uv lock` |
| `DR008` | the environment file holds an unknown or retired `BRICKSMITH_` key | rename or remove it |
| `DR009` | an installed integration is outside the range its extra declares | install a version inside the range |

`DR005` is skipped without `--profile`. `DR008` reads `--env-file`, else `.env` in the project; a
retired key names its replacement and other unknown keys get the closest known key as a
suggestion. Keys without the `BRICKSMITH_` prefix are not judged.

`DR009` reads the ranges from the installed `bricksmith` distribution's own metadata, so it needs
no network and no copy of the ranges. It checks only the packages an extra declares and that are
installed (`>=`, `<` and `==` clauses), names the package, the installed version and the range
when one is outside, and is skipped when no extra's dependency is installed.
