The portal's built-in **Tasks** panel steers the spec store: a board of open specs by stage in rank order (filters by
epic, tag and text; drag or arrow moves behind a confirm, rank only, a stale board refused with 409), a spec view with
its sections as safe markdown, tasks, discoveries, decisions, branch and pull request, the epics with their waves and
`after` edges drawn, and a decide view for approvals and decisions. Capture, note, rank and approve go through the
store's CLI verbs and are hidden under `--read-only`. Panels can now declare writes (`Panel.writes()`, served at
`POST /api/panels/<id>/<name>`).
