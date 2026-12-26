---
type: how-to
title: "Desktop tray app"
description: "How to install the bricksmith desktop tray app for Linux and Windows without administrator rights, verify the download, build it locally, cut a release from CI, run it on a project, read the tray and its notifications."
resource: "desktop/**"
timestamp: "2026-12-23T22:30:00-03:00"
audience: both
authority: current
---

# Desktop tray app

The desktop app runs one project's [portal](portal.md) from the system tray. Releases are built by the
`desktop-release` GitHub Actions workflow and attached to a GitHub release named `desktop-v<version>`. Every
install below works for one user and needs no administrator rights.
[Decision 0031](../decisions/0031-desktop-tray-shell.md) explains why the app is a thin shell over the portal.

The app starts `bricksmith portal serve`, so `bricksmith[portal]` must be installed for the same user and found on
`PATH`, or named in `BRICKSMITH_CLI`.

## Install without administrator rights

| Platform | File | How |
| --- | --- | --- |
| Windows | `bricksmith_<version>_x64-setup.exe` | Run it. The installer is per-user (`currentUser`) and installs under your profile. |
| Windows | `bricksmith_<version>_x64-portable.zip` | Unzip anywhere you can write and run `bricksmith-desktop.exe`. Nothing is installed. |
| Linux | `bricksmith_<version>_amd64.AppImage` | `chmod +x` the file and run it. Nothing is installed. |
| Linux | `bricksmith_<version>_amd64.deb` | Needs `dpkg`, which usually means administrator rights. Without them, use the AppImage. |

Builds are unsigned unless the release says otherwise. Windows SmartScreen may warn on the first run of an unsigned
installer or executable: choose **More info**, then **Run anyway**, after you check the file as shown next.

## Verify a download

Every release carries `SHA256SUMS`. Download it beside the files and check them.

```bash
sha256sum --check --ignore-missing SHA256SUMS
```

On Windows PowerShell, compare `(Get-FileHash <file> -Algorithm SHA256).Hash` with the line for that file.

## Build it yourself

You need Rust 1.88 or newer and the Tauri CLI (`cargo install tauri-cli --locked`); on Linux also the WebKitGTK 4.1,
GTK 3 and AppIndicator development packages listed in [`desktop/README.md`](../../desktop/README.md).

```bash
just desktop-build            # bundles for this operating system
just desktop-build --bundles appimage
```

The bundles land in `desktop/src-tauri/target/release/bundle/`.

## Cut a release

Push a tag `desktop-v<version>` whose version equals `version` in `desktop/src-tauri/tauri.conf.json`; the workflow
refuses a mismatch. It builds the AppImage and `.deb` on Linux and the NSIS installer and the portable zip on Windows,
writes `SHA256SUMS` and creates the release. A manual run of the workflow (**Run workflow**) builds only and keeps the
files as workflow artifacts.

An update manifest (`latest.json`) is optional. It is written only when the repository variable `DESKTOP_UPDATER` is
`true` and the secret `TAURI_SIGNING_PRIVATE_KEY` holds a Tauri signing key; the bundles are then signed too. Without
them the release is unsigned and has no manifest. The app does not check for updates yet, so the manifest is for the
release that adds that.

## Start it on a project

```bash
bricksmith-desktop --project <dir>
```

The app serves `<dir>`, saves it in its settings and serves it again at the next login start. Without `--project` it
uses the saved folder, then the working directory. It is a **single-project** app: to watch another project, start it
with that folder.

To prove the app finds the command before opening any window, run it once in check mode (from a source checkout,
`cargo run --manifest-path desktop/src-tauri/Cargo.toml -- --check-service --project .`). It prints what the child
printed and exits 0 with an address, 1 on a refusal and 2 when no launcher was found.

## Read the tray

Every 60 seconds, and on **Refresh now**, the tray reads the portal's overall state:

| Portal state | Tray | Shape |
| --- | --- | --- |
| `ok` | all clear | disc |
| `attention` | needs attention | triangle |
| `critical` | critical, with the waiting count in the tooltip | diamond |
| `running` | running | ring |
| `unknown` | not known, with how many panels could not be read, were read in part or still load | square with a question mark |
| no panel is set up in this project | nothing is set up | outlined square with a dash |
| no answer, starting, failed | offline | crossed ring |

Each state has its own shape and words, so color never carries it alone. What was not read is named in every state, and the
critical count is then a floor: *at least 3 items* in the tooltip, `3+` beside the icon. The count holds only what a
person can act on; with nothing of that kind the tooltip says *critical* and no number. The panel's row in the summary
window, and its own screen, say why. A panel that is not set up in this project does not change the state: the summary
window lists it as *not set up*, with what to set. Runs and Agent sessions need no configuration: they are listed the same
way, with *no run yet* and *no session yet*, until the project has a run or a session.

The menu has **Show summary** (a compact window with one row per panel), **Open portal**, **Go to screen** (one item
per panel), **Refresh now**, **Mute notifications for 1 hour**, **Start at login** and **Quit**. Closing the window
hides it; the app stays in the tray, and a second launch shows the running window.

Desktop notifications follow the portal's `[portal] notifications` setting (Settings, support section): with it off
the tray raises none, on top of the one-hour mute from the menu. The portal reads the setting when it starts, so a
change applies after a restart.

## Notifications

A new critical inbox item, or a panel turning critical with no item of its own, raises one desktop notification, once
for the life of the app. Muting hides new ones for an hour and never replays them. On Linux a click opens the item's
screen; on Windows use **Go to screen**.

## What the app expects from the portal

The app starts `bricksmith portal serve --json --host 127.0.0.1 --project <dir>` with a per-run
`BRICKSMITH_PORTAL_TOKEN`, reads the one-line [handshake](portal.md#the-desktop-handshake) and opens its one-use link.
It reads `/api/summary` and `/api/inbox` with the token as a bearer and restarts the child after a crash, waiting 1 s
and doubling up to 60 s. A project therefore needs nothing special: any panel, including the ones a project adds
through its [own entry points](portal-adoption.md), shows in the tray summary and the window.

## When it does not start

- **A refusal on the start page.** The child printed `{"ok": false, "code": ...}`: `missing-extra` means the `portal`
  extra is not installed, `port-in-use` that another process holds the port, `config` that `bricksmith.toml` is
  invalid.
- **Offline tray, no window.** On Linux without a tray host (GNOME needs the AppIndicator extension) the app opens
  the window at once with that instruction, and closing it quits.
- **Another project.** Start the app again with `--project <other dir>`.
