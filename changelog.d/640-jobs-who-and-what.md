**Added**: The Jobs screen says what a job is and what it spends. The list shows each job's number of tasks and its
compute. The detail adds who it runs as, who created it, its parameters with their defaults and its DBU of the last 30
days, taken from the answer the Costs screen already read: opening Jobs starts no billing statement. A parameter whose name
looks like a secret shows its name only.

**Changed**: Events, reports and notifications hide more names. Fields named `pwd`, access, account, encryption or
signing keys, SAS and connection strings are now redacted, and so are assignments to `pwd` and to those keys and the
`sig=` of a shared access URL inside a text. `primary_key`, `key_columns` and `partition_key` stay visible.
