# Sustain: Genie incident

## 1. Run the doctor

Check the agent read-only: deploy, warehouse, grants, benchmark.

```bash
bricksmith bundle genie-doctor <agent> --json
```

Done when: exit 0.
On exit 4: follow the runbook for the failing code in docs/how-to/genie-runbooks.md; the person decides each fix.
