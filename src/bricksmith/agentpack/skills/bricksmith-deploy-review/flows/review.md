# Deploy review: review

## 1. Validate the resources

Validate the declared resources and jobs offline.

```bash
bricksmith bundle validate --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.

## 2. Plan the deploy

Save what a deploy would create, change, delete or recreate.

```bash
bricksmith bundle plan --save <plan.json> --json
```

Done when: exit 0.
On exit 4: the plan deletes or recreates a resource; show it and stop.

## 3. Preview the apply

Check that the saved plan still matches the remote state; nothing deploys.

```bash
bricksmith bundle apply <plan.json> --json
```

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.
