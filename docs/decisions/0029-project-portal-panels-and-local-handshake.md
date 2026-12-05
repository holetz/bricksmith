---
type: decision
title: "0029. The project portal is a registry of panels in one shell, with a loopback session and a one-line handshake"
description: "Why the project portal composes plain-Python panels from built-ins and entry points into one no-build shell, serves locally on loopback behind a one-use link or as a Databricks App acting for the caller, and starts under a desktop parent through one JSON line."
resource: "src/bricksmith/portal/, tests/unit/portal/"
timestamp: "2026-12-05T12:00:00-03:00"
audience: both
authority: current
---

# 0029. The project portal is a registry of panels in one shell, with a loopback session and a one-line handshake

- Status: accepted
- Date: 2026-12-05
- Extends: [0027](0027-monitoring-app-authorization-and-lakebase-route.md) (the app guards and the caller's identity)
  and [0028](0028-vendored-no-build-interface-libraries.md) (vendored, no-build interface libraries)

## Context

A project has several fronts (work, engineering, data, AI, support) and each would otherwise grow its own page, server
and sign-in. Work on different fronts runs in parallel, so the place that lists them must not become a file every
change edits. The same portal must run on a developer's machine, inside a desktop app that starts it as a child, and
as a Databricks App in the workspace, without generated YAML, a JavaScript build or an organization-specific default.

## Decision

- **Panels are plain Python.** A panel subclasses `bricksmith.portal.panel.Panel`: identity, section and order, a
  screen module, its data source and the equivalent CLI command; it answers `summary` (one of five states, a count
  waiting for a person, one line), `inbox` and named `reads`. It holds no web framework, so it is tested without one.
  Writes are reserved: a `POST` to a read answers 403 under `--read-only` and 404 otherwise until a later decision
  adds them with roles.
- **A registry, not a list in one file.** Built-ins are one module path each in `BUILTINS`; projects add panels
  through the entry point group `bricksmith.portal.panels`. A panel that fails to load, breaks the contract, repeats
  an id, is unavailable or raises becomes `unknown` with its reason instead of breaking the portal.
- **One shell.** The shell owns navigation by section, the refresh tick, the palette, routes and the states library;
  a screen is an ES module default export served at `/screens/<id>.js` that imports a shared kit. The shell reuses the
  vendored libraries of decision 0028 and keeps its CSP (`default-src 'self'`, no inline script or style).
- **Two modes.** Locally the portal binds loopback only and every request needs the run's session: a token per run
  (or `BRICKSMITH_PORTAL_TOKEN`, at least 32 characters), exchanged once through a one-use nonce link for an
  `HttpOnly`, `SameSite=Strict` cookie, or sent as a bearer. As a Databricks App (`--on-behalf-of`) it acts for the
  forwarded caller with the allowed hosts and the role groups of decision 0027.
- **A one-line handshake.** `portal serve --json` binds its socket first, then prints exactly one line
  (`{"ok": true, "url", "port", "pid"}` or `{"ok": false, "code", "message"}` with a non-zero exit). A desktop parent
  needs no log parsing, no polling and no fixed port.
- **Configuration is explicit.** The `[portal]` table of `bricksmith.toml` names the profile (never `DEFAULT`), the
  warehouse, the panels and the refresh; flags override it and an unknown key is refused.

## Consequences

- Adding a front is a module and its screen; parallel work on different panels does not conflict.
- The local link is single-use and the token never appears in a URL that lasts; a lost link is replaced by a new run
  or by `POST /api/session/nonce` from a token holder.
- `bricksmith portal panels` answers the overview without a server, so every screen has a CLI equivalent.
- Panel writes, approvals and their roles remain open and need their own decision.
