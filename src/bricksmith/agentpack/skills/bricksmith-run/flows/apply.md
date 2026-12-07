# Run tasks: apply

## 1. Dry-run the plan

Validate the saved plan and list its effects; nothing runs.

```bash
bricksmith run apply --plan <plan.json> --dry-run --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.

## 2. Run the plan

Run the reviewed plan and keep its run report.

```bash
bricksmith run apply --plan <plan.json> --report <report.json> --json
```

Done when: exit 0.
On exit 5: a task failed; switch to the bricksmith-diagnose skill with the report.
On exit 4: show the findings and stop; the person decides the fix.
