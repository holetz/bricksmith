---
type: how-to
title: "Portal screens: frame, page and shared components"
description: "How to build a portal screen with the shared kit: the frame around it, navigation links and icons, the page layout, every component with its props, the states, the tokens and the one stylesheet per screen."
resource: "src/bricksmith/portal/static/**"
timestamp: "2026-12-23T21:15:00-03:00"
audience: both
authority: current
---

# Portal screens: frame, page and shared components

A screen is one JavaScript module that a [portal panel](portal.md#add-a-panel) names in `screen`. The shell draws the
frame around it, and the kit at `/static/js/kit.js` gives it the page, the components and the states. A screen adds its
own stylesheet only for what the kit does not have.

## What the frame does

The top bar (48 px) and the side navigation (212 px) are graphite in both themes. The content panel changes with the
theme and is the **only part that scrolls**: a screen never sets a page height, never uses `100vh` and never reads
`window.scrollY`. A wide table or board scrolls inside its own box (`.scroll-x`), so the page never grows sideways.

- The navigation draws one group per section, in the order of `SECTIONS`. A person folds a group and the browser
  remembers it; the group of the open screen always stays open. A folded group shows the sum of what waits in it, or `?`
  when that sum is zero and one of its panels was not wholly read.
- `Summary.waiting` is the number beside the panel's first link: accented when the state is `attention` or `critical`.
  With `Summary.partial` it is a floor and ends with `+`. A panel read in part, or not read, with nothing counted shows `?`.
- The bell counts what waits in every panel and lists the first items of the inbox. While a panel could not be read,
  was read in part or still loads, its count ends with `+` (or is `?` when one was not read in full and nothing else waits), and its menu names the panel. Its words
  come from `whatWaits` in the kit, the same that Home shows. An inbox item of kind `unread` is a notice: the menu and
  Home's queue list it, marked *not read*, and no count includes it.
- The foot shows the CLI profile, the warehouse and the age of the last read; pressing it reads the sources again, past the cache.
  It stays at the bottom of the window: in a short window only the groups above it scroll.

## Place a panel in the navigation

```python
from bricksmith.portal.panel import Link, Panel


class Reviews(Panel):
    id, title, section, order, icon = "reviews", "Reviews", "engineering", 40, "shield"
    links = (
        Link("new", "New review", "plus", create=True),  # the outlined button, hidden when read-only
        Link("", "Reviews", "shield"),  # "" is the default view, #/reviews
        Link("plan", "Plan", "gantt"),  # #/reviews/plan
    )
```

`icon` is a name of the kit's `ICONS`; an unknown name draws a plain panel. Without `links` the panel has one entry with
its own title and icon. A view without a link of its own lights the panel's first entry. The sections are `overview`,
`work` (shown as *Tasks*), `development`, `engineering`, `data`, `bi`, `ai`, `mlops` and `support`.

## Write the screen

```js
import {
  html, useState, useResource, ResourceView, PageHead, KpiRow, Kpi, Split, Card, Table, Facts, Tag, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/reviews.css"); // only when the screen has rules of its own
export const ownsHead = true;

export default function Reviews({ panel, view, tick }) {
  const rows = useResource(`/api/panels/${panel.id}/rows`, tick);
  const [picked, setPicked] = useState(null);
  return html`<${PageHead} panel=${panel} view=${view} lead="Every review of the last month." />
    <${ResourceView} resource=${rows} isEmpty=${(d) => !d.rows.length} empty="No reviews.">${(d) => {
      const row = d.rows.find((r) => r.id === picked) || d.rows[0];
      return html`<${KpiRow}><${Kpi} label="Open" value=${d.open} tone="attention" /><//>
        <${Split} label="Review" detail=${html`<${Card} title=${row.name}><${Facts} tiles items=${[["Owner", row.owner]]} /><//>`}>
          <${Card} flush><${Table} rows=${d.rows} rowKey=${(r) => r.id} selected=${row.id} onPick=${setPicked}
            columns=${[{ key: "name", label: "Review" }, { key: "state", label: "State", render: (r) => html`<${Tag}>${r.state}<//>` }]} /><//>
        <//>`;
    }}<//>`;
}
```

- `ownsHead = true` says the screen draws its own `PageHead`. Without it the shell draws one from the panel's section,
  the view's link title and the summary text, so a simple screen starts at its first block.
- The blocks a screen returns are spaced 16 px apart by the page. Wrap nested blocks in `<div class="stack">` for the
  same rhythm.
- The shell adds the footer (state, source and CLI command) and the assistant button to every screen. The state is the
  panel's own, except on Home: see [Start from Home](portal.md#start-from-home).

## Components

Every component accepts extra attributes (`data-test`, `id`) and passes them to its element, except where noted.

| Component | Props | Use |
| --- | --- | --- |
| `PageHead` | `panel`, `view`, `title`, `lead`, `crumbs`, `badges`, `actions` | Breadcrumb, the one `h1`, a support line and the actions. `crumbs` is `[{text, href}]` between the section and the title. No extra attributes |
| `Breadcrumb` | `items: [{text, href?}]` | The trail alone; the last item is the current page |
| `Card` | `title`, `note`, `actions`, `flush` | A block. `flush` lets a table or list touch the edges |
| `Split` | children, `detail`, `label` | The list at the left, the chosen row's detail at the right; it wraps on a narrow window |
| `KpiRow`, `Kpi` | `label`, `value`, `unit`, `text`, `source`, `tone`, `href`, children | Key figures that share the row. `href` makes the figure a link |
| `Table` | `columns`, `rows`, `rowKey`, `selected`, `onPick`, `rowProps`, `caption`, `foot`, `empty`, `wide` | A dense table. A column is `{key, label, num?, className?, render?}`; `onPick` makes the first cell the button that chooses the row; `wide` scrolls instead of squeezing |
| `Facts` | `items: [[name, value, props?]]`, `tiles`, `inline` | Names and values: two columns, filled tiles or one line |
| `Tag` | `tone`, `kind` | A short word. `kind` has square corners and names a type; without it the pill names a state |
| `StateBadge` | `state` | One of the five portal states with its symbol. No extra attributes |
| `Progress` | `done`, `total`, `tone`, `label`, `unit` | A thin bar with `3/7`. No extra attributes |
| `SegBar` | `parts: [[tone, count, word]]`, `height` | One bar split by proportion. No extra attributes |
| `Legend` | `lead`, `items: [[fill, word]]` | What each colour of a bar means, drawn with the bars' own classes: `fill-` and a bar's tone, or `fill-outline` |
| `FilterBar` | children, `end` | The row of controls above a list; `end` goes to the right |
| `SearchField` | `label`, `value`, `onInput(text)`, `placeholder` | A search box |
| `Select` | `label`, `value`, `options: [[value, text]]`, `all`, `onPick(value)` | A labelled choice; `all` names the empty one |
| `Segmented` | `label`, `options: [[value, text, count?]]`, `value`, `onPick(value)` | Two to four views of the same data |
| `Chips` | the same as `Segmented` | Many short filters that wrap |
| `Tabs` | `label`, `tabs: [{id, text, count?, href?}]`, `current`, `onPick(id)` | Links between views when the tabs have `href`; otherwise buttons with arrow keys, and the caller renders `role="tabpanel"` |
| `DecisionStrip` | `kicker`, `title`, `text`, `actions` | What waits for a person, highlighted once per screen |
| `CodeBlock` | `text`, `copy` | A command on graphite, with a copy button |
| `Dialog` | `title`, `onClose`, `test`, children | A modal; Escape and a click outside close it. No extra attributes |
| `Notice` | `notice: {kind, text, href?, test?}`, `onClose` | What a write answered. No extra attributes |
| `Icon` | `name`, `size`, `width` | A decorative icon; the text beside it carries the meaning. No extra attributes |

Tones: `Tag` takes `neutral`, `accent`, `strong`, `ok`, `attention`, `critical` and `outline`; a `Kpi` takes `ok`,
`attention`, `critical` and `accent`; bars take `accent`, `pale`, `ok`, `attention`, `critical` and `neutral`. Colour
never says something alone: the word beside it does.

Buttons are plain elements: `class="btn"`, with `primary` for the one main action of the screen, `strong` for the main
action of a side detail, `btn-small` inside rows and `wide` for the full width.

Helpers: `route(panel, view)` builds a `#/` address, `ago(time)` says *3 min ago*, `plural(n, "run")` counts, and
`SECTION_TITLES` and `ICONS` hold the names. `useResource` and `api` load data ([Project portal](portal.md#add-a-panel)). A read
(`GET`) that gets no answer at all is asked once more after 200 ms; a write is sent once. A resource has two ways to load
again: `reload()` may be answered from the server's cache, and `again()` reads the source; give `again` to a button a
person presses. `readAgain()` reads the whole screen again, as the foot of the navigation does.
`isAsked(tick)` tells such a refresh from the periodic one, for a read that only a person may start.

## States

`ResourceView` picks the state of a loaded resource, so most screens need nothing else. To draw one yourself:

| Component | Props | Says |
| --- | --- | --- |
| `Loading` | `text`, `cards`, `rows` | The skeleton of what comes; `text` is for screen readers |
| `Empty` | `text`, `title`, `done`, `actions` | Nothing to show. `done` adds the check mark: the emptiness is good news |
| `ErrorState` | `error`, `retry` | What failed and the remedy. An error with `status` 401, 403, 404, 409 or 503 gets its own title |
| `Offline` | `retry` | The portal server cannot be reached |
| `Unread` | `items`, `what`, `retry` | Some sources did not answer: names each (`title`, `reason`, `href`) above what was read. `what` is their noun |
| `Behind` | `resources` | A later read failed and the earlier answer is still shown, with a button that reads again. |
| `atLeast` | `n`, `partial` | A figure over part of the data: `at least n`, or `null` (leave it out) when `n` is none. |
| `StateView` | `kicker`, `title`, `text`, `remedy`, `actions`, `strip`, `icon`, `tone` | The base of the others, for a state of the screen's own |

`Empty` is for a read that answered in full; what each outcome may say is in
[Read outcomes](../standards/design/read-outcomes.md).

Every state names the problem **and** the remedy. The States screen (`#/states`) shows them all.

## One stylesheet per screen

The shared rules live in `portal.css` and the values in `tokens.css`. A screen's own rules go in
`static/screens/<id>.css`, each one prefixed with a class of the screen (`.reviews .lane`), and the module awaits
`stylesheet("/static/screens/<id>.css")` at its top level, so nothing is drawn unstyled. A stylesheet that fails to load
does not block the screen. This keeps two screens from editing the same file: add a rule to `portal.css` only when
several screens need it.

The content security policy refuses inline style: no `style=` attribute and no `<style>` element. A proportional width is
an SVG attribute, as `Progress` and `SegBar` do.

## Tokens

Use the names of `portal.css`, never a literal colour, so both themes work:

- Surfaces and text: `--bg`, `--surface`, `--surface-2`, `--sunken`, `--border`, `--line`, `--control`, `--text`, `--muted`
- Accent: `--primary` with `--on-primary` (a filled action), `--accent-ink` (text), `--accent-soft` with
  `--on-accent-soft` (a selection). It marks the main action and what waits for a person, nothing else.
- States: `--ok-bg` with `--ok-fg` (and `attention`, `critical`), and `--fill-ok`, `--fill-attention`,
  `--fill-critical` for bars and dots
- Spacing and shape: `--space-xs`, `--space-sm`, `--space-md`, `--space-lg`, `--space-xl`, `--radius-sm`, `--radius-md`, `--radius-lg`, `--radius-full`

The values come from `.design/tokens.json` ([brand](../standards/design/brand.md)). To change one, edit that file, run
`cq design build` and copy `.design/build/tokens.css` to `src/bricksmith/portal/static/tokens.css`;
`tests/unit/portal/test_portal_tokens.py` fails while the two differ.

## Check a screen

Browser tests use the `page` fixture with `violations(page.page) == []` in both themes. To compare a screen with its
design, set `BRICKSMITH_SHOTS`: `page.shot("reviews")` then saves the whole screen in both themes at 980 px and 1440 px.

```bash
BRICKSMITH_SHOTS=/tmp/shots uv run pytest tests/unit/portal/browser/test_frame.py -q
```
