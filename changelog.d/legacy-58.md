`desktop/` adds an optional Tauri 2 tray app for Linux and Windows, derived from quenching-desktop (MIT, notice kept
in `desktop/NOTICE`). It runs one project's `bricksmith portal serve --json` as a supervised child (launcher from
`BRICKSMITH_CLI` or `PATH`, a per-run `BRICKSMITH_PORTAL_TOKEN`, restart with backoff, the child dies with the app),
shows the portal in its window, and reads `/api/summary` every 60 s to show all clear, attention, critical (with the
waiting count), running or offline in the tray, each with its own shape. A compact summary window, a menu (open
portal, go to screen, refresh, mute notifications for an hour, start at login, about, quit) and one deduplicated
desktop notification per new critical item complete it. `desktop/contract.json` pins the child contract for both the
cargo tests and a Python test over the real command. See [desktop/README.md](desktop/README.md).
