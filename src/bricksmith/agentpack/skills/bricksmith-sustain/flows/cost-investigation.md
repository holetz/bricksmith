# Sustain: cost investigation

## 1. Check the FinOps rules

Run the FinOps rules on the cost table.

```bash
bricksmith costs check --table <table> --warehouse <warehouse> --json
```

Done when: exit 0.
On exit 4: show the failures and go on.

## 2. Break the spend down

Read the spend by attribution to find what moved.

```bash
bricksmith costs report --table <table> --warehouse <warehouse> --by attribution --json
```

Done when: exit 0.

## 3. Explain a wasted run

Explain the failed run that wasted spend.

```bash
bricksmith ops diagnose --run-id <run-id> --json
```

Done when: exit 0.
