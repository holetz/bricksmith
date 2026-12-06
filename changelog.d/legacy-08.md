The portal gains a **Support** section: Help (a searchable guide of every screen with its source and CLI command, plus
the keyboard shortcuts), Settings (the profile, warehouse, enabled panels, refresh, notifications and default AI provider
and model of `bricksmith.toml`, previewed as a diff and saved atomically after the same validation the portal and the AI
client apply, keeping comments and other tables; role approver) and a States gallery of the shared states. `[portal]`
gains `notifications`. The shell adds a skip link, focus on the content and a screen-reader announcement on every route
change, a focus-trapping palette that returns focus, and the `/` and `?` shortcuts; an in-repo accessibility check
(names, labels, landmarks, headings, ids, WCAG AA contrast) runs over every built-in screen in both themes. See
[Project portal](docs/how-to/portal.md).
