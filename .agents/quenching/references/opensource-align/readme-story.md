# README story guide

<!-- rules -->

The opensource front never writes the README; its owner is `knowledge`. This guide is what the
align hands that owner on every `os-readme-*` line (the row's `guide` field), so a reader who only
skims the page still learns what the project does.

## The quick-read contract

The first screen (title, tagline, opening paragraph) answers four questions: what the project is,
who it is for, which problem it removes, and the next step. A reader who looks only at the headings
and the visuals still understands how it works.

## The story, in order

1. **Title and tagline**: the name and one line saying what it does, with no internal vocabulary.
2. **Problem**: the pain the reader has today, in at most two short paragraphs.
3. **What it does**: a glance table (see below).
4. **How it works**: one sentence and one diagram of the main flow.
5. **Quick start**: the shortest path to a first result, as commands.
6. **See it**: a capture of the interface; required when the tree has an interface, and the
   `os-readme-media-missing` row asks for it.
7. **Where to go next**: links to the manual, contributing and support.
8. **Reference**: detailed install, local development, CI, cost, license.

Parts 1 to 5 come before any install matrix. A part with no content is dropped, never padded.

## The visual elements

- **Diagram**: a fenced `mermaid` block renders on GitHub and GitLab and stays text in the diff;
  5 to 9 nodes, with one sentence before it saying what it shows.
- **Glance table**: three columns: what the reader wants, what the project gives, the command or link.
- **Capture**: a screenshot or GIF with synthetic data, stored under `.design/assets/`, with alt text.
- **Badges**: only those a reader can act on, on one line, and never the only visual.

Each visual has a text alternative in the sentence or the alt text next to it. A non-badge image or
a `mermaid` block is what clears `os-readme-visual-missing`; the glance table and the order are
the owner's judgement, which the review below checks.

## What breaks the story

- Opening with an install step, a harness, a module or a flag.
- Internal vocabulary in parts 1 to 3.
- A paragraph over five lines in parts 1 to 5.
- A second copy of the manual inside the README.

## The review the align hands to the owner

The align puts these six questions in its plan and its report, one per part of the story:

1. Does the first screen say what it is, for whom and the next step?
2. Is the problem stated in the reader's words, in two short paragraphs at most?
3. Does a glance table show what the project gives, with the command or link?
4. Does a diagram show the main flow in 5 to 9 nodes?
5. Is there a capture with synthetic data when the project has an interface?
6. Do quick start and where-to-go-next come before the reference material?

<!-- rationale -->

A quick reader decides in seconds. Ordering the page by the reader's question, and giving each
answer a visual that survives as text, makes the decision possible without reading the manual.
The advisory measures only what is mechanical (no non-badge visual); the story itself stays a
judgement of the owner.
