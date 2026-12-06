The project template renders three CI recipes under `.github/workflows/`: a pull-request check (lint, format, types, the
tests a diff affects and an offline plan), a nightly run (whole suite, coverage floor, suite-time budget) and a manual
deploy (schema guard, plan, apply that previews unless asked). The dev group gains `ruff`, `pyright` and `pytest-cov`.
