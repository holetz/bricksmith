// The "help" screen: a searchable guide of every screen with its data source and equivalent command, and the keyboard
// shortcuts. Search is a filter over the one `guide` read; data is text, never markup.
import { html, useResource, ResourceView, useState, useMemo } from "/static/js/kit.js";

function linkStyle() {
  if (document.getElementById("support-screen-css")) return;
  const link = document.createElement("link");
  link.id = "support-screen-css";
  link.rel = "stylesheet";
  link.href = "/static/screens/support.css";
  document.head.appendChild(link);
}

export const SHORTCUTS = [
  ["Ctrl K or Cmd K", "Open the go-to palette; press it again to close"],
  ["/", "Open the go-to palette"],
  ["?", "Open this help"],
  ["Esc", "Close the palette, the assistant or a dialog and return to where you were"],
  ["Arrow Up, Arrow Down, Enter", "Move through and open a result in the palette"],
  ["Tab, Shift Tab", "Move between controls; the first Tab offers “Skip to content”"],
];

function Shortcuts() {
  return html`<table data-test="shortcuts">
    <caption>Keyboard shortcuts</caption>
    <thead><tr><th scope="col">Keys</th><th scope="col">What it does</th></tr></thead>
    <tbody>${SHORTCUTS.map(([keys, what]) => html`<tr><th scope="row"><kbd>${keys}</kbd></th><td>${what}</td></tr>`)}</tbody>
  </table>`;
}

export default function Help({ panel, tick }) {
  linkStyle();
  const guide = useResource(`/api/panels/${encodeURIComponent(panel.id)}/guide`, tick);
  const [query, setQuery] = useState("");
  const filter = (entries) => {
    const q = query.trim().toLowerCase();
    return entries.filter((e) => !q || [e.title, e.id, e.section, e.source, e.cli].some((v) => (v || "").toLowerCase().includes(q)));
  };
  return html`<div class="support" data-test="help">
    <section>
      <label class="search">Search the guide
        <input type="search" value=${query} data-test="search" onInput=${(e) => setQuery(e.target.value)} />
      </label>
      <h2 id="guide-title">Screens and their commands</h2>
      <${ResourceView} resource=${guide} isEmpty=${(d) => !d.entries.length} empty="No screens are registered.">${(data) => {
        const found = filter(data.entries);
        return found.length ? html`<ul class="entries" data-test="entries" aria-labelledby="guide-title">${found.map((e) => html`<li class="entry" data-entry=${e.id}>
          <h3><a href=${e.href}>${e.title}</a></h3>
          <span class="meta">Section: ${e.section} · Source: ${e.source || "not declared"}</span>
          ${e.cli ? html`<span>Command: <code>${e.cli}</code></span>` : null}
        </li>`)}</ul>` : html`<div class="state-view empty" data-test="no-match" role="status">No screen matches “${query}”.</div>`;
      }}<//>
    </section>
    <section><${Shortcuts} /></section>
  </div>`;
}
