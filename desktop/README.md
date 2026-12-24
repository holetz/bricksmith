# bricksmith desktop

An optional tray app for Linux and Windows that runs one project's portal and warns from the system
tray. The app is a thin [Tauri 2](https://v2.tauri.app/) shell. It runs
`bricksmith portal serve` as a child process, shows the portal in its window, and reads the portal's
summary to color the tray icon. It is derived from quenching-desktop (MIT); see [NOTICE](NOTICE).

## What it does

- **One project.** The app serves the folder given with `--project <dir>`, else the folder it saved
  from the last `--project`, else the working directory. The folder it was given is saved in
  `settings.json` in the app's config directory, so a login start serves it again.
- **Tray icon states.** Every 60 seconds, and on **Refresh now**, the tray reads `/api/summary`:

  | Portal state | Tray | Icon |
  | --- | --- | --- |
  | `ok` | all clear | teal disc |
  | `attention` | needs attention | amber triangle |
  | `critical` | critical, with the waiting count in the tooltip (and beside the icon where the tray shows text) | red diamond |
  | `running` | running | blue ring |
  | `unknown`, or a word the app does not know | not known, with how many panels could not be read, were read in part or still load | gray square with a question mark |
  | no panel is set up in this project | nothing is set up | gray outlined square with a dash |
  | no answer, starting, failed | offline | gray crossed ring |

  Each state has its own shape and its own words in the tooltip, so color never carries it alone.
  What was not read is named in every state and makes the critical count a floor: *at least 3 items*
  in the tooltip, `3+` beside the icon. A panel that is not set up in this project does not change the
  state: the summary window lists it as *not set up*. So are Runs and Agent sessions until the project
  has a run or a session.
- **Summary window.** A left click (Windows) or **Show summary** (the first menu item: on Linux the
  AppIndicator opens the menu on any click) opens a compact window with the overall state and one
  row per panel. Choosing a row opens that screen in the main window.
- **Menu.** Show summary, Open portal, Go to screen (one item per panel), Refresh now, Mute
  notifications for 1 hour, Start at login, About bricksmith, Quit.
- **Notifications.** A new critical inbox item (or a panel turning critical with no item of its
  own) raises one desktop notification, once for the app's life. Muting hides new ones for an hour
  and does not replay them later. On Linux, clicking a notification opens its screen; on Windows
  the notification only shows, and the tray's Go to screen reaches it.
- **Window.** Created at startup, hidden. Closing it hides it; the app stays in the tray. A second
  launch shows the running instance's window.
- **Start at login**, per user, no admin: `HKCU\…\Run` on Windows, `~/.config/autostart` on Linux.
  It is on by default, and a login start keeps the window hidden. Development builds never register
  a login entry.
- **No-tray mode.** On Linux, when no tray host owns `org.kde.StatusNotifierWatcher` (GNOME without
  the *AppIndicator and KStatusNotifierItem Support* extension), the window opens at once with that
  instruction, and closing it quits the app.

## The child contract

[`contract.json`](contract.json) is the single statement of what the shell expects from the
portal. The Rust crate compiles it in, and `tests/unit/portal/test_portal_desktop_contract.py` runs
the real command with it, so a change on either side fails a test.

- **Launcher.** The app runs `BRICKSMITH_CLI` when set, else the first `bricksmith` on `PATH`
  (`bricksmith.exe`, then `bricksmith.cmd`, on Windows, started without a console). The portal
  needs the `portal` extra: `pip install 'bricksmith[portal]'`.
- **Command.** `bricksmith portal serve --json --host 127.0.0.1 --project <dir>`.
- **Token.** The app mints a 64-character token per run and passes it as
  `BRICKSMITH_PORTAL_TOKEN`. The tray reads `/api/summary` and `/api/inbox` with
  `Authorization: Bearer <token>`. The token never appears in a URL or a log.
- **Handshake.** The child prints one line once it is bound:
  `{"ok": true, "url": "http://127.0.0.1:<port>/auth?nonce=<n>", "port": <port>, "pid": <pid>}`.
  The window opens the one-use nonce link and holds the portal's cookie from then on. A refusal is
  `{"ok": false, "code": "<code>", "message": "<why>"}` and shows on the app's start page.
- **Supervision.** When the child exits, the app starts it again after 1 s, doubling up to 60 s.
  Quitting the app stops the child, and so does SIGTERM, SIGINT or SIGHUP. If the app dies without
  cleaning up, the child still goes: `PR_SET_PDEATHSIG` on Linux, a kill-on-close Job Object on
  Windows. Inside an AppImage, the child gets the environment the `AppRun` saved, not the bundle's.
- **Screens.** The portal routes by hash, so a screen is `http://127.0.0.1:<port>/#/<panel id>`.

## Building

Prerequisites: Rust 1.88 or newer. On Linux, also the WebKitGTK 4.1, GTK 3 and AppIndicator
development packages (Debian/Ubuntu: `libwebkit2gtk-4.1-dev libgtk-3-dev
libayatana-appindicator3-dev librsvg2-dev`). On Windows, WebView2, which ships with Windows 10/11.

```bash
cargo build --manifest-path desktop/src-tauri/Cargo.toml
cargo test --manifest-path desktop/src-tauri/Cargo.toml
cargo clippy --manifest-path desktop/src-tauri/Cargo.toml --all-targets -- -D warnings
cargo fmt --manifest-path desktop/src-tauri/Cargo.toml --check
```

`--check-service` starts the child once, prints what it printed and exits: 0 with an address, 1 on a
refusal, 2 when no launcher was found. It proves the shell finds `bricksmith` and can talk to it,
without opening a window:

```bash
BRICKSMITH_CLI="$PWD/.venv/bin/bricksmith" \
  cargo run --manifest-path desktop/src-tauri/Cargo.toml -- --check-service --project .
```

Run the app on a project with `cargo run --manifest-path desktop/src-tauri/Cargo.toml -- --project <dir>`.

The icons are generated by `src-tauri/icons/make_icons.py`, which uses only the standard library.
`just desktop-build` runs `cargo tauri build` here (it needs the Tauri CLI: `cargo install tauri-cli --locked`). Installers
are built and released by `.github/workflows/desktop-release.yml`; see
[Desktop tray app](../docs/how-to/desktop.md) for installing without administrator rights.

## Scope

Rust is confined to this directory. The library and the repository gate stay Python
(`uv run ruff check && uv run ruff format --check && uv run pyright && uv run pytest`); the cargo
commands above are the desktop's own checks.
