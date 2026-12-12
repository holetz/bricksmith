# Sustain: platform impact

## 1. Refresh the store

Append the new platform records from the feeds.

```bash
bricksmith platform sync --json
```

Done when: exit 0.

## 2. List the findings

List the untriaged findings on the project's platform surface.

```bash
bricksmith platform impact --json
```

Done when: exit 0.
On exit 4: read each record with platform show, then decide in step 3.

## 3. Record the decision

Record a record's decision (add --decision action if a change is needed).

```bash
bricksmith platform impact --ack <record> --note <reason> --json
```

Done when: exit 0.
