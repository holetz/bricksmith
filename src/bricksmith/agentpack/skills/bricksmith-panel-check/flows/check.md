# Panel check: check

## 1. Run every validator

Run every applicable panel validator and print one report.

```bash
bricksmith panel check --strict --json
```

Done when: exit 0.
On exit 4: a validator failed; show its findings.
On exit 3: a check was not verified; show why.
