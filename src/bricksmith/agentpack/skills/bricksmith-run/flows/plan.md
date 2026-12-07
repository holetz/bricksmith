# Run tasks: plan

## 1. Plan the selection

Select the tasks and save the reviewed plan; nothing runs.

```bash
bricksmith run plan --task <task> --out <plan.json> --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.
On exit 3: show the configuration error and stop.
