---
type: decision
title: "0028. The monitoring page is built on vendored, no-build interface libraries"
description: "Why the monitoring app's page uses Preact with htm and Apache ECharts as pinned files shipped in the wheel, with a refresh script, a design system in CSS and an offline browser harness, and no JavaScript build step."
resource: "src/bricksmith/app/static/, scripts/vendor_app_assets.py, tests/unit/app/browser/"
timestamp: "2026-11-30T12:00:00-03:00"
audience: both
authority: current
---

# 0028. The monitoring page is built on vendored, no-build interface libraries

- Status: accepted
- Date: 2026-11-30
- Extends: [0027](0027-monitoring-app-authorization-and-lakebase-route.md) (the app surface and its guards)

## Context

The page started as one hand-written script and a few lines of CSS: raw field names, ISO stamps, status as coloured text,
every section on one long page, an axis-less chart and reads fetched one after another. Epic 191 fixed that the wheel has
no JavaScript build step (its decision D4), and the app's guards serve `default-src 'self'` with no inline script or
style. The page needs real components, a chart with axes and a design system without breaking either rule.

## Decision

- **Two libraries, vendored as plain files.** Preact with hooks and `htm` (the single-file `htm/preact/standalone`
  module) for components and Apache ECharts (`echarts.min.js`) for charts live under
  `src/bricksmith/app/static/vendor/`, loaded same-origin. There is no build step, no Node in the release, no CDN and no
  import map; the page's own modules are ES modules under `static/js/`.
- **Pinned and checked.** `vendor/manifest.json` records each file's package, version, tarball member and SHA-256;
  `scripts/vendor_app_assets.py` downloads the pinned versions and verifies them (`--check` verifies the files on disk,
  `--bump package=version` re-pins and rewrites the manifest). A unit test fails when a shipped file differs from the
  manifest. The licences (Apache-2.0 for htm and ECharts with its NOTICE, MIT for the Preact bundled in htm's standalone
  module) ship beside the files, and the wheel carries all of it.
- **Refresh rule.** A library changes only through the script, in a commit that names the new versions and passes the
  browser harness; nothing edits a vendored file by hand.
- **Security rules stand.** The CSP is unchanged; the HTML is a shell with no inline script or style attribute; data is
  rendered as text through Preact (escaped), and the page never uses `innerHTML`, `dangerouslySetInnerHTML` or `eval`.
  ECharts writes styles through the CSSOM, which `style-src 'self'` allows; the harness asserts the console stays empty.
- **A design system in CSS.** Custom properties carry colour, spacing, type and radius; light and dark themes follow
  `prefers-color-scheme` with a toggle; status badges carry a symbol and a word, never colour alone; every column has a
  readable label and timestamps show in the browser's locale with the ISO value as the tooltip.
- **An offline browser harness.** The page is driven in Chromium through Playwright (dev dependency) against the app on
  a free local port over in-memory fake operations of both monitors (`tests/unit/app/browser/`); it is skipped, naming
  the reason, when Playwright or its browser is absent.

## Alternatives considered

- **A build step (Vite, React).** Contradicts D4 and puts Node in the release; rejected.
- **A CDN.** Breaks the CSP and offline use; rejected.
- **Keep hand-written DOM code.** It cannot carry rich views without growing into a framework of its own; rejected.

## Consequences

- The wheel grows by about 1 MB (ECharts), acceptable for the `app` extra's assets.
- Page tests run in a real browser where Playwright's Chromium exists; elsewhere the browser tests skip and the static
  checks (assets served, no inline code, no markup sinks, manifest, wheel contents) still run.
- Later interface work (the chart, the alert queue and the settings editor) extends these components and this harness.
