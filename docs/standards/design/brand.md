---
type: standard
title: Brand
description: The visual north star, token roles, the frame, density and single-accent rules of the screens, and the brand commitments projected into DESIGN.md
resource: .design/**
tags: [design, brand, tokens]
generated: { by: quenching/6.13.0, at: 2026-08-28T00:00:00Z }
audience: both
authority: current
source: the project portal and the monitoring workspace, held by tests/unit/portal/browser/test_fidelity.py
maintainer: project
---

# Brand

## Overview

**Creative North Star: "Quiet evidence, unmistakable action."** The system keeps information calm
and legible, then spends one accent on the decision that matters. It should feel deliberate rather
than decorated.

- **Restrained:** hierarchy comes from scale and space before ornament.
- **Evidence-led:** supporting material sits beside the claim it proves.
- **Decisive:** one accent thread identifies action and structure.

## Colors

Use the primary token for action and the editorial thread. Neutral surfaces carry the reading
experience; paired `on-*` tokens govern foreground contrast.

**The One Accent Rule.** The product has one accent. On a screen it marks the main action, the place you are in and what
waits for a person, and nothing else. State colours are not accents: they stay in their own `ok`, `attention` and
`critical` roles, always beside a word. A neutral filled action takes `pressed`, so two actions side by side never both
wear the accent. A project may replace the accent; the ink on it is computed to read at 4.5:1.

**The Frame Rule.** In an application the frame (top bar and navigation, the `frame` group) is graphite in both themes,
and only the content panel changes (`content` and `content-dark`).

**The Source Rule.** Every colour of a screen comes from `.design/tokens.json`. A sheet, a page or a module that writes a
colour itself fails `tests/unit/portal/test_portal_tokens.py`. The series of a chart are the one other palette
(`chart` and `chart-dark`), chosen to stay apart for colour-blind readers.

**The Legend Rule.** A bar, a segment or a dot has the colour its legend shows, in both themes, and its state is also a
word: in the row, in the tooltip or in the accessible name.

## Typography

Montserrat supplies a direct display voice and a highly legible working voice. Display, body, and
label roles are fixed in the token source and remain consistent between web, Typst, and PDF.

## Layout

Use the spacing scale to create a clear reading rhythm. Long-form text stays within a readable
measure while frames may widen for evidence, diagrams, and comparisons.

**The frame's measures.** The top bar is 48 px high and the navigation 212 px wide; the content panel sits 8 px from the
window's edges with a 10 px corner. The frame never grows: a long name is cut with an ellipsis. The window itself does not
scroll; the content panel does, from its top on every new screen, and so do the navigation's groups when they do not fit.

**Density.** Screens are for work, not for reading at a distance: body text is 13 px, support text 12 px, a tag 11 px, a
card's title 16 px, a figure 26 px and the one title of a screen 28 px. Blocks are 16 px apart, figures 12 px, and
neighbouring buttons 8 px; only the parts of one control (a segmented choice, chips, tabs) sit closer.

**Width.** The blocks of a screen reach both edges of the content panel, from 980 px of window up. Only a line of prose
keeps a shorter measure. A long name wraps or is cut; it never widens the page or pushes a state out of its table.

## Elevation & Depth

Depth separates functional layers. It never simulates glow or spectacle.

## Shapes

Small radii keep controls precise, the medium radius holds application controls, the large one groups
cards, and the full radius is reserved for short pills or circular affordances.

## Components

Button, input, navigation, chip, and card are the interoperable base vocabulary. Eyebrow, rule, and
frame extend that vocabulary for editorial artifacts.

The starter lockup lives at `/.design/assets/lockup.svg`. Replace it with the product's binding
lockup when one exists and keep that replacement cited here; the starter is intentionally generic.
