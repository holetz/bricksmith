**Added**: The Jobs screen says what a job is and what it spends. The list shows each job's number of tasks and its
compute. The detail adds who it runs as, who created it, its parameters with their defaults and its DBU of the last 30
days, taken from the answer the Costs screen already read: opening Jobs starts no billing statement. A parameter whose name
looks like a secret shows its name only.
Events, reports and notifications now hide more names too: fields named `pwd`, access, account, encryption or
signing keys, SAS and connection strings are now redacted. Inside a text, the values assigned to `pwd`, to those keys
(dotted storage keys included), to a SAS or to a connection string (to the end of its quotes or line) and the `sig=` of
a shared access URL are masked. `primary_key`, `key_columns` and `partition_key` stay visible.
