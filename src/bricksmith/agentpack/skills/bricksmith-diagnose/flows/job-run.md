# Diagnose a failure: job-run

## 1. Explain the job run

Read the failed job run from the workspace and explain it.

```bash
bricksmith ops diagnose --run-id <run-id> --json
```

Done when: exit 0.
On exit 3: show the configuration error and stop.
On exit 4: show the findings and stop; the person decides the fix.
