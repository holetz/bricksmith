---
type: how-to
title: "Report-file validators"
description: "How to validate a finished JSON report file with bricksmith report-file: schema, unique references, fields that exist in a model and parity between two files, each answering passed, failed or not verified with the reason."
resource: "src/bricksmith/reportfiles/**"
timestamp: "2026-12-06T22:00:00-03:00"
audience: both
authority: current
---

# Report-file validators

`bricksmith report-file` checks a **finished** report file. It never generates one: generation is tied to a house
style and stays out of the library. Every validator only reads, so nothing needs `--apply`.

## The three answers

| Verdict | Meaning | Exit |
| --- | --- | --- |
| `passed` | the file was checked and holds | 0 |
| `failed` | the file has a defect (invalid JSON included); each finding names a rule | 4 |
| `not_verified` | the validator could not run here, or had nothing to check; the reason says why | 3 |

`not_verified` is never read as passed: it exits non-zero. A validator that finds nothing to check (no object carries
the key it looks for) answers `not_verified`, never a vacuous `passed`.

## The validators

```bash
bricksmith report-file schema report.json --schema report.schema.json
bricksmith report-file references report.json --key id
bricksmith report-file fields report.json --model model.json --entity-key entity --field-key field
bricksmith report-file parity report.json --against other.json --ignore generated_at
```

- `schema` validates the file against a JSON Schema. It needs the optional extra
  (`pip install "bricksmith[report-files]"`, which adds `jsonschema`); without it the answer is `not_verified` and says
  so. Findings are `report_file.schema`, each with a JSON pointer.
- `references` requires the values of `--key` (default `id`) to be unique across every object in the document:
  `report_file.duplicate_reference`.
- `fields` reads a model file, one JSON object mapping each entity to the list of its field names, and requires every
  object carrying both keys to name an existing entity and field: `report_file.unknown_entity` and
  `report_file.unknown_field`.
- `parity` compares the file with another after dropping the `--ignore` keys at any depth; each difference is a JSON
  pointer (`report_file.parity`), the first twenty are listed.

A missing or unreadable auxiliary file (schema, model, counterpart) is `not_verified`; an invalid report file is
`failed`. Only JSON is read: convert other formats first.

## From Python

```python
from pathlib import Path

from bricksmith.reportfiles import validate_references

verdict = validate_references(Path("report.json"))
assert verdict.ok  # False for failed and for not_verified
```

The root import stays light: `jsonschema` is imported only when `validate_schema` runs.
