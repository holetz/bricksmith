Redaction now masks plural and two-word secret names (`access_keys=`, `access key:`, `connection string:`) and the token
of a URL such as `https://<token>@host`, and no longer hides a name such as `CONNECTION_STRATEGY`. A connection-string
name in capitals glued to more capitals (`CONNSTRPROD`) is no longer recognised: separate the words (`CONN_STR_PROD`).
See [what is masked](docs/how-to/operations.md).
