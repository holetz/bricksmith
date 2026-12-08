# Deploy review: apply

## 1. Preview the apply

Check that the saved plan still matches the remote state.

```bash
bricksmith bundle apply <plan.json> --json
```

Done when: exit 0.
On exit 4: the remote state changed; run the review flow again.

## 2. Deploy the plan

Deploy the reviewed plan.

```bash
bricksmith bundle apply <plan.json> --apply --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.
