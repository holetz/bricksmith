// A multi-select with a search box: the analyst narrows a long list of segments or metrics by typing, ticks the ones to draw.
import { html, useState } from "../lib.js";

export function MultiSelect({ name, title, options, selected, onChange }) {
  const [query, setQuery] = useState("");
  const shown = options.filter((o) => o.text.toLowerCase().includes(query.trim().toLowerCase()));
  const toggle = (value, on) => {
    const next = on ? [...selected, value] : selected.filter((v) => v !== value);
    onChange(next);
  };
  return html`<div class="multi" role="group" aria-label=${title} data-test=${"filter-" + name}>
    <span>${title} <span class="subtle">(${selected.length} of ${options.length})</span></span>
    <input type="search" placeholder="Search" aria-label=${"Search " + title.toLowerCase()} value=${query}
      onInput=${(e) => setQuery(e.target.value)} />
    <div class="options">${shown.length ? shown.map((o) => html`<label><input type="checkbox" checked=${selected.includes(o.value)}
      onChange=${(e) => toggle(o.value, e.target.checked)} />${o.text}</label>`) : html`<span class="subtle">No match.</span>`}</div>
  </div>`;
}
