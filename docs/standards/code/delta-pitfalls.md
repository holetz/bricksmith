---
type: standard
title: "Delta and Unity Catalog pitfalls"
description: "Table operations whose side effects on history, access policies and schema surprise people, and the safe way to do each"
resource: "src/bricksmith/storage/**"
tags: [code, delta, unity-catalog]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Delta and Unity Catalog pitfalls

Some table operations look interchangeable but differ in what they keep. Know these before you move, protect or
reshape a published table.

## Pitfalls

### Rename keeps history; deep clone starts a new one

`ALTER TABLE ... RENAME TO` changes the name of the same table: its Delta history, time travel and table id
move with it. A deep clone copies the data into a new table whose history starts at the clone, so readers
lose time travel to earlier versions and anything keyed by the old table id. A shallow clone copies no data
and depends on the source's files, so a `VACUUM` on the source can break it.

- **Do:** rename to move a table inside its catalog when its history matters, after finding every reader of
  the old name.
- **Do not:** use a deep clone as a rename and drop the source, unless losing history is intended and recorded.

```sql
-- before: history lost, source dropped
CREATE TABLE sales.orders_v2 DEEP CLONE sales.orders;
DROP TABLE sales.orders;

-- after: same table, history kept
ALTER TABLE sales.orders RENAME TO sales.orders_v2;
```

### Row filters and column masks block time travel and clones

A table protected by a row filter or a column mask cannot be read with time travel, and cloning it is refused,
because either path would bypass the policy. Backups, comparisons against an earlier version and sandbox
copies that rely on those features stop working the day a policy is attached.

- **Do:** take the snapshot or clone you need before attaching the policy, or read through the policy into a new
  table with an explicit `SELECT`.
- **Do:** list the jobs that time travel or clone a table before you protect it.

### Enable column mapping before dropping or renaming a column

Delta drops or renames a column only when column mapping is enabled (`delta.columnMapping.mode = 'name'`).
Enabling it upgrades the table protocol, which older readers and some external engines cannot read, and the
upgrade cannot be undone by setting the property back.

- **Do:** enable column mapping as a planned change, check every reader supports the new protocol, then drop or
  rename the column in a later step.
- **Do not:** enable it in the same unreviewed change that drops a published column; a dropped column is also a
  breaking change for readers and must be declared.

```sql
-- step 1, reviewed on its own
ALTER TABLE sales.orders SET TBLPROPERTIES ('delta.columnMapping.mode' = 'name');
-- step 2, after readers are confirmed
ALTER TABLE sales.orders DROP COLUMN legacy_flag;
```
