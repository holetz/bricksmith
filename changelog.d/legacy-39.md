Log and error redaction masks a URL password that starts with digits and holds an unencoded `#`, `?` or `/`
(`postgres://app:2024#Winter@db/app`): `scheme://user:digits…@host` is a credential whenever an `@` follows in the
token. A port URL with an address in its path (`http://host:8080/u/bob@x.com`) is now masked too, a deliberate
fail-closed trade-off; `/@handle` paths and `host:port` with no `@` stay unchanged.
