**Fixed**: the portal says when something could not be read instead of showing it as empty. Home and the bell name the
panels whose inbox failed (`/api/inbox` lists them in `unread`), Home puts an `unknown` panel before every `ok` one and
counts the panels beyond the five figures, Agent sessions names a source that did not answer, and the assistant is told
when it receives only part of a screen. **Read again** now reads the source once per press instead of a cached answer.
See [Read outcomes](docs/standards/design/read-outcomes.md).
