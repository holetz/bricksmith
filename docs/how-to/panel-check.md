---
type: how-to
title: "Panel check"
description: "How to run every applicable panel validator in one command with bricksmith panel check: consumption boundary, fidelity sheet, numbers contract and report-file validators in one JSON report, with a strict exit that never reads not verified as passed."
resource: "src/bricksmith/panelcheck/**"
timestamp: "2026-12-06T23:00:00-03:00"
audience: both
authority: current
---

# Panel check

`bricksmith panel check` selects the validators that apply to a panel, runs each and prints **one report with one exit
code**. It adds no validator: it composes the consumption boundary, the fidelity sheet, the numbers contract and the
[report-file validators](report-files.md). It only reads, so nothing needs `--apply`.

## Which validators apply

| Validator | Applies when |
| --- | --- |
| `consumption` | `bricksmith.toml` declares a `[consumption]` table |
| `fidelity` | the sheet exists (`--sheet`, default `fidelity.toml`); a missing sheet that was named is `not_verified` |
| `numbers` | `--numbers-contract` is given; it reads a workspace, so it is `not_verified` unless `--live` runs it on the explicit context |
| `report-file references` | for each `--report-file` |
| `report-file schema` / `fields` / `parity` | with `--schema` / `--model` / `--against` |

```bash
bricksmith panel check --project . --report-file report.json --model model.json --strict --json
```

If nothing applies the command exits 3 and says so: an empty run is never a pass.

## The report and the exit code

Each entry is `{validator, subject, verdict, findings, reasons}` with the verdict `passed`, `failed` or `not_verified`.
The report adds `ok`, `strict`, `exit_code` and `counts`.

| Exit | Meaning |
| --- | --- |
| 0 | nothing failed (and, with `--strict`, nothing is `not_verified`) |
| 4 | at least one entry failed |
| 3 | nothing applied, or `--strict` and at least one entry is `not_verified` |

`not_verified` is always listed and counted, and never read as passed. Use `--strict` in CI. A validator that cannot read
its input, for any reason (a missing file, an unreadable contract), becomes `not_verified` with the reason; the other
validators still run. A relative `--numbers-contract` resolves against `--project`. A consumption read the check cannot
resolve fails the `consumption` entry (exit 4), as `consumption check` does.
