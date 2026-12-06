The portal gains a **Genie** panel (AI section): the workspace's Genie spaces with their description and sources, recent
conversations and messages with user feedback and failures, and a triage that puts a wrong or unanswered message in one
of nine classes (source-field, grain-measure, filter-value, join, business-logic, ground-truth,
conflicting-instructions, missing-data, out-of-scope) with a `fix`, `backlog` or `discard` decision. Triage rows are
appended to a local log and never rewritten; `fix` captures a spec through the work source, and "suggest class" asks a
`bricksmith.ai` provider only when clicked. `[portal.genie]` sets the log path, provider and conversation limit.
