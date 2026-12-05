---
type: how-to
title: "Desktop app"
description: "How to run the optional tray app that serves one project's portal, reads its summary into the tray icon and raises critical notifications, and how it talks to the portal."
resource: "desktop/**"
timestamp: "2026-12-05T20:00:00-03:00"
audience: both
authority: current
---

# Desktop app

The desktop app is an optional tray app for Linux and Windows. It runs [`bricksmith portal serve`](portal.md) for one
project as a child process, shows the portal in its window and colors a tray icon from the portal's summary. The
portal is the product; the app only keeps it one click away and warns when something needs a person.
[Decision 0031](../decisions/0031-desktop-tray-shell.md) explains the choices. The app's own reference, with the
building commands, is [`desktop/README.md`](https://github.com/holetz/bricksmith/blob/main/desktop/README.md).

## Prepare the project

The app needs the `bricksmith` command with the `portal` extra on the path of the user who starts it:

```bash
pip install 'bricksmith[portal]'
```

`BRICKSMITH_CLI` names another launcher (a virtual environment's `bricksmith`, for example) and wins over `PATH`.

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
| `ok`, `unknown` | all clear | disc |
| `attention` | needs attention | triangle |
| `critical` | critical, with the waiting count in the tooltip | diamond |
| `running` | running | ring |
| no answer, starting, failed | offline | crossed ring |

Each state has its own shape and words, so color never carries it alone. `unknown` counts as all clear: a panel that
cannot read explains why on its own screen.

The menu has **Show summary** (a compact window with one row per panel), **Open portal**, **Go to screen** (one item
per panel), **Refresh now**, **Mute notifications for 1 hour**, **Start at login** and **Quit**. Closing the window
hides it; the app stays in the tray, and a second launch shows the running window.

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
