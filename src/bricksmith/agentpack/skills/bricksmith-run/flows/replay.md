# Run tasks: replay

## 1. Plan the replay

Plan only what the previous run left undone.

```bash
bricksmith run replay --plan <plan.json> --report-in <report.json> --out <replay.json> --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.

## 2. Run the replay

Run the replay plan once the person reviewed it.

```bash
bricksmith run replay --plan <plan.json> --report-in <report.json> --apply --json
```

Done when: exit 0.
On exit 5: a task failed again; switch to the bricksmith-diagnose skill.
On exit 4: show the findings and stop; the person decides the fix.
