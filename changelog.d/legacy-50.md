The monitoring app writes decisions back: *ignore* is a time-boxed `risk_accepted` (default 7 days, at most 90, set
per project with `--ignore-days` and `--ignore-max-days`), *snooze* a short one (up to 3 days) labelled in its
reason, *close* keeps the typed resolutions; several alerts take one decision at once; a repeated write is one row
and a write over a decision the user did not see is refused `409` with the newer row; the alert queue shows
decisions no run has folded yet as pending; model monitoring gains a replay preview and a rerun of the project job.
