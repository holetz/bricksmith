---
type: decision
title: "0031. The desktop app is a thin tray shell over the portal's command"
description: "Why the optional desktop app is a Tauri 2 shell for one project that starts bricksmith portal serve as a child, colors a tray icon from the portal's summary and keeps all logic in the portal."
resource: "desktop/"
timestamp: "2026-12-05T20:00:00-03:00"
audience: both
authority: current
---

# 0031. The desktop app is a thin tray shell over the portal's command

## Status

Accepted.

## Context

People who own a data project want the portal one click away and a warning when something needs them, without a
browser tab or a hosted app. Building that as a second product would copy the portal's logic and drift from it.

## Decision

- **A shell, not a product.** `desktop/` holds a [Tauri 2](https://v2.tauri.app/) app derived from an MIT-licensed
  project, with its notice kept. It runs `bricksmith portal serve --json` as a child, shows the portal in its window
  and reads `/api/summary` and `/api/inbox` for the tray icon and notifications. No screen, rule or data lives in the
  app.
- **One project.** The app serves one folder at a time, saved for the next start. A second project is a second start.
- **The contract is the handshake.** The app mints a token per run, passes it as `BRICKSMITH_PORTAL_TOKEN`, reads the
  single handshake line of decision 0029 and opens its one-use link. `desktop/contract.json` states what the shell
  expects and a Python test runs the real command with it, so a change on either side fails a test.
- **Words and shapes, not color alone.** Each tray state has its own shape and tooltip words.
- **Rust stays in `desktop/`.** The library, its gate and its dependencies stay Python; the desktop has its own cargo
  checks and is not part of the wheel.

## Consequences

- Any panel, including a project's own, reaches the tray and the window with no desktop change.
- Releases of the app are separate artifacts of the same repository; installers and signing are a release concern, not
  a library one.
- The app needs the `bricksmith` command and the `portal` extra on the user's machine.
