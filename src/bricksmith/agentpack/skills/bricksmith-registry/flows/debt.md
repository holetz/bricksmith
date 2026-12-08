# Column registry: debt

## 1. Report the debt

Report exemptions by rule, age and expiry.

```bash
bricksmith registry debt --json
```

Done when: exit 0.
On exit 4: a ceiling was exceeded; show the rules over it.
