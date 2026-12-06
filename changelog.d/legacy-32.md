A `Table` declares `foreign_keys`: a constraint name mapped to `{"columns", "references", "ref_columns"}`, where
`references` names another task's output. The referenced output becomes a read, so its table is produced first; the
plan resolves it to the environment's physical table and `ref_columns` default to its `primary_key`. A referenced
table without that primary key is an `invalid_foreign_key` graph error. A new table is created with its foreign keys,
and schema evolution adds a missing declared foreign key or replaces a changed one (read from `information_schema`);
undeclared live foreign keys are left alone.
