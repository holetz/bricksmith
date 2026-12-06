The portal gains the **Agent sessions** panel (work): Claude Code sessions (transcripts and live state under
`~/.claude`) and OpenCode sessions (its local SQLite database, read-only) of the project's checkout and git
worktrees, matched by working directory, with title, branch and spec, state, last activity, subagents, tokens and
cost when known, a link to OpenCode web and a copyable resume command. Unreadable sources are skipped and counted;
`[portal.sessions]` sets `claude_home`, `opencode_db`, `opencode_url` and `active_seconds`.
