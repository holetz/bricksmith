// The "help" screen: a search band, one card per navigation section, the project's glossary, the keyboard shortcuts and a
// command table of every screen with its data source. Search filters the `guide` and `glossary` reads, the cards filter
// the commands; data is text, never markup.
import {
  html, useResource, ResourceView, Behind, useState, Breadcrumb, Card, Icon, SECTION_TITLES, plural, stylesheet,
} from "/static/js/kit.js";
import { inline } from "/static/screens/tasks/markdown.js";

await stylesheet("/static/screens/help.css");

export const ownsHead = true;

export const SHORTCUTS = [
  ["Ctrl K or Cmd K", "Open the go-to palette; press it again to close"],
  ["/", "Open the go-to palette"],
  ["?", "Open this help"],
  ["Esc", "Close the palette, the assistant or a dialog and return to where you were"],
  ["Arrow Up, Arrow Down, Enter", "Move through and open a result in the palette"],
  ["Tab, Shift Tab", "Move between controls; the first Tab offers “Skip to content”"],
];

// Each key in its own cap: "Ctrl K or Cmd K" is four caps and the word "or".
const caps = (keys) => keys.split(/( or |, )/).map((part) => (part === " or " ? " or " : part === ", " ? " "
  : /^(Ctrl|Cmd|Shift) /.test(part) ? part.split(" ").map((key, i) => html`${i ? " " : ""}<kbd>${key}</kbd>`)
    : html`<kbd>${part}</kbd>`));

function Shortcuts() {
  return html`<${Card} title="Keyboard shortcuts">
    <table class="keys" data-test="shortcuts">
      <caption class="sr-only">Keyboard shortcuts</caption>
      <thead class="sr-only"><tr><th scope="col">Keys</th><th scope="col">What it does</th></tr></thead>
      <tbody>${SHORTCUTS.map(([keys, what]) => html`<tr><th scope="row">${caps(keys)}</th><td>${what}</td></tr>`)}</tbody>
    </table><//>`;
}

// One card per section, in the guide's order; choosing one narrows the commands below to it.
function Sections({ entries, chosen, pick }) {
  const sections = [...new Set(entries.map((e) => e.section))];
  return html`<div class="topics" role="group" aria-label="Screens by section">${sections.map((id) => {
    const inside = entries.filter((e) => e.section === id);
    return html`<button type="button" class="topic" data-topic=${id} aria-pressed=${chosen === id} onClick=${() => pick(chosen === id ? "" : id)}>
      <span class="kicker">Screens</span>
      <strong>${SECTION_TITLES[id] || id}</strong>
      <span class="topic-text">${inside.map((e) => e.title).join(", ")}</span>
      <span class="topic-count">${plural(inside.length, "screen")}</span></button>`;
  })}</div>`;
}

// How many terms show before "Show all": a search shows every one that matches.
const SHOWN = 9;
const SHAPE = "a term is a list item such as “**Term** — definition”";

// The terms of docs/glossary.md. With entries left out every count is a floor and "no match" speaks of what was read.
function Glossary({ data, query }) {
  const [all, setAll] = useState(false);
  if (!data.present) {
    return html`<${Card} title="Glossary" class="card glossary"><div class="state-view empty" data-test="no-glossary">
      This project has no docs/glossary.md: add one to see its terms here; ${SHAPE}.</div><//>`;
  }
  const partial = data.skipped > 0;
  const q = query.trim().toLowerCase();
  const found = data.terms.filter((t) => !q || `${t.term} ${t.definition}`.toLowerCase().includes(q));
  const shown = q || all ? found : found.slice(0, SHOWN);
  const count = data.terms.length ? `${partial ? "at least " : ""}${plural(data.terms.length, "term")} · ` : "";
  return html`<${Card} title="Glossary" note=${`${count}docs/glossary.md`} class="card glossary">
    ${partial ? html`<div class="notice" role="status" data-test="skipped"><span>${plural(data.skipped, "entry", "entries")} of
      docs/glossary.md could not be read as a term, so this is not all of it: ${SHAPE}.</span></div>` : null}
    ${shown.length ? html`<ul class="terms" data-test="terms">${shown.map((t, i) => html`<li key=${`${i} ${t.term}`}>
      <p><strong>${inline(t.term)}</strong> · ${inline(t.definition)}</p></li>`)}</ul>`
      : html`<div class="state-view empty" data-test="no-term" role="status">${!data.terms.length
        ? `No term was read from docs/glossary.md${partial ? "." : `: ${SHAPE}.`}`
        : `No term ${partial ? "that was read " : ""}matches “${query.trim()}”.`}</div>`}
    ${!q && found.length > SHOWN ? html`<button type="button" class="btn btn-small" data-test="more-terms" aria-expanded=${all}
      onClick=${() => setAll(!all)}>${all ? "Show fewer terms" : `Show all ${found.length} terms${partial ? " read" : ""}`}</button>` : null}<//>`;
}

function Commands({ entries, query }) {
  return html`<${Card} title="Screens and their commands" class="card commands">
    ${entries.length ? html`<ul class="entries" data-test="entries">${entries.map((e) => html`<li class="entry" key=${e.id} data-entry=${e.id}>
      <span class="entry-screen"><a href=${e.href}>${e.title}</a>
        <span class="meta">${SECTION_TITLES[e.section] || e.section} · Source: ${e.source || "not declared"}</span></span>
      ${e.cli ? html`<code>${e.cli}</code>` : null}
    </li>`)}</ul>` : html`<div class="state-view empty" data-test="no-match" role="status">No screen matches ${query ? `“${query}”` : "this filter"}.</div>`}<//>`;
}

export default function Help({ panel, tick }) {
  const guide = useResource(`/api/panels/${encodeURIComponent(panel.id)}/guide`, tick);
  const glossary = useResource(`/api/panels/${encodeURIComponent(panel.id)}/glossary`, tick);
  const [query, setQuery] = useState("");
  const [section, setSection] = useState("");
  const filter = (entries) => {
    const q = query.trim().toLowerCase();
    return entries.filter((e) => (!section || e.section === section)
      && (!q || [e.title, e.id, e.section, e.source, e.cli].some((v) => (v || "").toLowerCase().includes(q))));
  };
  return html`<${Breadcrumb} items=${[{ text: SECTION_TITLES[panel.section] || panel.section }, { text: panel.title }]} />
    <div class="help" data-test="help">
      <header class="help-band">
        <h1>How can we help?</h1>
        <label class="help-search"><${Icon} name="search" size=${18} width=${2} /><input type="search" aria-label="Search the guide"
          placeholder="Search a screen, a data source, a command or a term" value=${query} data-test="search" onInput=${(e) => setQuery(e.target.value)} /></label>
      </header>
      <${Behind} resources=${[guide, glossary]} />
      <${ResourceView} resource=${guide} isEmpty=${(d) => !d.entries.length} empty="No screens are registered.">${(data) => html`
        <${Sections} entries=${data.entries} chosen=${section} pick=${setSection} />`}<//>
      ${glossary.data ? html`<${Glossary} data=${glossary.data} query=${query} />`
        : html`<${Card} title="Glossary" class="card glossary"><${ResourceView} resource=${glossary} /><//>`}
      ${guide.data && guide.data.entries.length ? html`<div class="help-columns">
        <${Shortcuts} />
        <${Commands} entries=${filter(guide.data.entries)} query=${query} />
      </div>` : null}
    </div>`;
}
