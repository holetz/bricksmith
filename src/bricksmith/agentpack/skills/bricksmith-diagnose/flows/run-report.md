# Diagnose a failure: run-report

## 1. Read the run report

Render the report with its diagnoses, recovery and usage.

```bash
bricksmith ops report --report-in <report.json> --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.

## 2. Explain one failed task

Explain the failed task the report names.

```bash
bricksmith ops diagnose --report-in <report.json> --task <task> --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.
