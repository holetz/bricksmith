# Sustain: weekly pass

## 1. Read the routines

Read each routine's last run, state and overdue flag.

```bash
bricksmith routine status --json
```

Done when: exit 0.

## 2. Run what is due

Run the overdue routines and record them.

```bash
bricksmith routine run --due --json
```

Done when: exit 0.
On exit 4: a routine failed; follow its flow: platform-impact or cost-investigation.
