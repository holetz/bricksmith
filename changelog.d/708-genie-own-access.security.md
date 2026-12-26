Security: in a portal run as a Databricks App, Genie answers each person with their own token. Since the panel was added
(2026-12-05) it kept the first client it built, so with no `[portal] profile` everyone after the first caller read the
spaces, conversations and answers with that caller's access, and with a profile everyone read with the profile's. A
client built from a caller's token now serves one request and is dropped, and the token goes before the profile. Genie
can also be read in an App whose environment has the app's own credentials, where the client refused to start. The
question, SQL, instruction and note of a triage show only to the person who recorded it; others read its class, decision,
author and time, and why the text is hidden. A portal on your own machine does not change. See
[the portal how-to](docs/how-to/portal.md#triage-genie-answers).
