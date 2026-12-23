// A multi-select that reads as a select: the box names what is drawn and opens a searchable list to tick more.
import { html, useState, useEffect, useRef } from "../lib.js";

export function MultiSelect({ name, title, options, selected, onChange }) {
  const [query, setQuery] = useState("");
  const box = useRef(null);
  useEffect(() => {
    const close = (event) => {
      if (box.current && box.current.open && (event.type === "keydown" ? event.key === "Escape" : !box.current.contains(event.target))) box.current.open = false;
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", close);
    return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("keydown", close); };
  }, []);
  const shown = options.filter((o) => o.text.toLowerCase().includes(query.trim().toLowerCase()));
  const toggle = (value, on) => onChange(on ? [...selected, value] : selected.filter((v) => v !== value));
  const drawn = options.filter((o) => selected.includes(o.value)).map((o) => o.text).join(", ");
  return html`<div class="field" role="group" aria-label=${title}><span>${title}</span>
    <details class="pick-many" ref=${box} data-test=${"filter-" + name}>
      <summary aria-label=${`${title}: ${drawn || "none"}`}><span>${drawn || "none"}</span><b class="subtle" aria-hidden="true">▾</b></summary>
      <div class="pick-list"><input type="search" placeholder="Search" aria-label=${"Search " + title.toLowerCase()} value=${query}
          onInput=${(e) => setQuery(e.target.value)} />
        <div class="options">${shown.length ? shown.map((o) => html`<label><input type="checkbox" checked=${selected.includes(o.value)}
          onChange=${(e) => toggle(o.value, e.target.checked)} />${o.text}</label>`) : html`<span class="subtle">No match.</span>`}</div>
        <span class="subtle">${selected.length} of ${options.length} drawn</span></div>
    </details></div>`;
}
