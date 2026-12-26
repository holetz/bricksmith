The portal masks the texts Databricks writes before it shows them: the state message of a job run and the error of a
Genie message. Under the portal and the monitoring app, the warnings of the Databricks SDK's logger are masked and carry
the types and frames of an exception, never its text. `redact_text` also hides a key given to a flag
(`--access-keys <value>`), an indexed name (`access_keys[0]=`), names with two spaces, a connection string written on
the next line, a secret value past `;`, `,` and `&`, and a named value after `;` or `#` in an address, so some texts that
showed in part now read `<redacted>`.
