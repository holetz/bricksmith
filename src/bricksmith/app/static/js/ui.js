// Shared components: status badge, skeleton, resource blocks, sortable tables and the loading hook.
import { html, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo } from "./lib.js";
import { api, pressOf } from "./api.js";
import {
  label, show, isDateTime, isDateOnly, isStatus, isNumber, isLong, isMeasure, tone, words, figure, exact,
} from "./format.js";
import { besides, lightOf, scaleNote } from "./readings.js";

// A status as a word on its own colour: colour is never the only signal. `square` is the tag of a queue row.
export function Badge({ value, square, text }) {
  return html`<span class=${"badge " + tone(value) + (square ? " kind" : "")} data-status=${String(value)}>${text || words(value)}</span>`;
}

// A light beside a name, with its word for a screen reader.
export function Dot({ value }) {
  return html`<span class=${"dot " + tone(value)} title=${words(value)}><span class="sr-only">${words(value)}</span></span>`;
}

// A measured value on the colour of its light; the full number is in the title when the text is shorter.
export function Value({ value, light, beside }) {
  return html`<span class=${"value " + tone(light)} title=${[light && words(light), exact(value, beside)].filter(Boolean).join(" · ") || null}>${figure(value, beside)}</span>`;
}
// The value of a point, told apart from the limits that judge it.
export const Reading = ({ point }) => html`<${Value} value=${point.value} light=${lightOf(point)} beside=${besides(point)} />`;
// The same without the colour, in a sentence or a cell.
export const Figure = ({ point }) => html`<span title=${exact(point.value, besides(point))}>${figure(point.value, besides(point))}</span>`;

const ICONS = {
  catalog: "M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3v12c0 1.7-3.1 3-7 3s-7-1.3-7-3zM5 6c0 1.7 3.1 3 7 3s7-1.3 7-3",
  schema: "M4 4h16v16H4zM4 9h16M10 9v11",
  table: "M3 5h18v14H3zM3 10h18M3 14.5h18M9 5v14",
  column: "M10 4h4v16h-4z",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
};
export function Icon({ name, size = 15 }) {
  return html`<svg class="icon" width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d=${ICONS[name]} /></svg>`;
}

// Where the page is: `items` is [{ text, href?, testid? }], the last one the current page.
export function Crumbs({ items }) {
  return html`<nav class="crumbs" aria-label="Breadcrumb">${items.map((item, i) => html`
    ${i ? html`<span aria-hidden="true">›</span>` : null}
    ${i === items.length - 1 ? html`<strong aria-current="page">${item.text}</strong>`
      : item.href ? html`<a href=${item.href} data-test=${item.testid}>${item.text}</a>` : html`<span>${item.text}</span>`}`)}</nav>`;
}

export function PageHead({ crumbs, title, lead, actions }) {
  return html`<${Crumbs} items=${crumbs} />
    <header class="page-head"><div class="page-title"><h1>${title}</h1>${lead ? html`<p>${lead}</p>` : null}</div>
      ${actions ? html`<div class="page-actions">${actions}</div>` : null}</header>`;
}

export function Kpi({ label: name, value, unit, tone: ink, testid }) {
  return html`<div class="kpi" data-test=${testid}><span class="kpi-label">${name}</span>
    <span class="kpi-line"><span class=${"kpi-value" + (ink ? " ink-" + ink : "")}>${value}</span>
      ${unit ? html`<span class="kpi-unit">${unit}</span>` : null}</span></div>`;
}

// One choice among a few, as joined buttons (`Segmented`) or as pills (`Chips`); `options` is [{ value, text, testid? }].
export function Segmented({ options, value, onChange, label: name, chips, testid }) {
  return html`<div class=${chips ? "chips" : "segmented"} role="group" aria-label=${name} data-test=${testid}>
    ${options.map((o) => html`<button type="button" aria-pressed=${o.value === value} data-test=${o.testid} data-value=${o.value}
      onClick=${() => onChange(o.value)}>${o.text}</button>`)}</div>`;
}

export function Facts({ items, inline }) {
  const shown = items.filter(([, value]) => value !== undefined && value !== null && value !== "");
  return html`<dl class=${"facts" + (inline ? " facts-inline" : "")}>
    ${shown.map(([name, value]) => html`<div><dt>${name}</dt><dd>${value}</dd></div>`)}</dl>`;
}

export function Skeleton() {
  return html`<div class="skeleton" role="status" aria-label="Loading"><i></i><i></i><i></i></div>`;
}

// One resource of the page: loads on mount and whenever `path` changes, reloads silently when `tick` moves, and keeps
// the data on screen while it does. `status` carries the HTTP status of a refusal (the settings table answers 404).
export function useResource(path, tick, pick) {
  const [state, setState] = useState({ data: null, error: "", status: 0, loading: Boolean(path) });
  const seq = useRef(0);
  const seen = useRef(tick);
  const load = useCallback(async (silent, again) => {
    if (!path) return;
    const mine = ++seq.current;
    if (!silent) setState({ data: null, error: "", status: 0, loading: true });
    try {
      const reply = await api(path, undefined, again);
      if (mine === seq.current) setState({ data: pick ? pick(reply) : reply, error: "", status: 0, loading: false });
    } catch (error) {
      if (mine === seq.current) {
        setState((old) => ({ data: silent ? old.data : null, error: error.message, status: error.status || 0, loading: false }));
      }
    }
  }, [path]);
  useEffect(() => { load(false); }, [path]);
  useEffect(() => {
    const moved = seen.current !== tick; // a page opened after the press reads as usual
    seen.current = tick;
    if (tick) load(true, moved ? pressOf(tick) : undefined);
  }, [tick]);
  return { ...state, reload: () => load(true) };
}

// A read with a limit: the rows under `field` and, in `cut`, where they start when older ones were left out.
export function useLimited(path, tick, field) {
  const read = useResource(path, tick);
  return { ...read, data: read.data && read.data[field], cut: (read.data && read.data.cut) || null };
}
export const useSeries = (path, tick) => useLimited(path, tick, "series");

// A refresh reorders rows, and a browser drops the focus of an element that moves: give it back to the same element.
export function useKeepFocus() {
  const held = document.activeElement;
  useLayoutEffect(() => {
    if (held && held !== document.body && held.isConnected && document.activeElement === document.body) held.focus({ preventScroll: true });
  });
}

// What a read did not bring is said where its figure would be: "not read" after a failure, also when an earlier answer is
// still on screen, and "…" while it loads. `ok` is the test for good news: only the last read, when it worked, gives it.
export const NOT_READ = "not read";
export const ok = (resource) => Boolean(resource.data && !resource.error);
export const said = (resource, value) => (ok(resource) ? value : resource.error ? NOT_READ : "…");

// The rows on screen are older than the last refresh, which failed.
export function Stale({ resource }) {
  return resource && resource.data && resource.error
    ? html`<div class="block-error" role="status" data-test="stale">Could not be read again: ${resource.error}. This is from an earlier read.</div>` : null;
}

// Where a limited series starts, in words.
export function CutNote({ cut }) {
  if (!cut) return null;
  return html`<p class="hint" data-test="series-cut">${cut.partial
    ? `Period ${cut.since} has more readings than one read brings: only its worst ones are here, and no older period.`
    : `The series starts in ${cut.since}: older periods were left out.`}</p>`;
}

// The scale of what is drawn, in words, when it is not the measured one.
export function ScaleNote({ points }) {
  const text = scaleNote(points);
  return text ? html`<p class="hint" data-test="scale-note">${text}</p>` : null;
}

// Where the marks start when their history is longer than one read, in words: an older one may still be in force.
export function MarksCut({ cut }) {
  if (!cut) return null;
  const since = html`<time datetime=${cut.since} title=${cut.since}>${show("created_at", cut.since)}</time>`;
  return html`<p class="hint" data-test="marks-cut">${cut.partial
    ? html`More marks were written on ${since} than one read brings: only a part of them is here, and no older one.`
    : html`Only the marks written since ${since} were read: an older one may still be in force.`}</p>`;
}

// Where the decisions start when their history is longer than one read, in words.
export function DecisionsCut({ cut }) {
  if (!cut) return null;
  const since = html`<time datetime=${cut.since} title=${cut.since}>${show("created_at", cut.since)}</time>`;
  return html`<p class="hint" data-test="decisions-cut">${cut.partial ? html`More decisions were written on ${since} than one read brings: only a part of them is here, and no older one.`
    : html`Only the decisions written since ${since} were read.`}</p>`;
}

// Where the settings start when their table is longer than one read, in words: an older change may still be in effect.
export function SettingsCut({ cut }) {
  if (!cut) return null;
  const since = html`<time datetime=${cut.since} title=${cut.since}>${show("created_at", cut.since)}</time>`;
  return html`<p class="hint" data-test="settings-cut">${cut.partial
    ? html`More changes were written on ${since} than one read brings: only a part of them is here, and no older one.`
    : html`Only the changes written since ${since} were read: an older one may still be in effect or waiting.`}</p>`;
}

// What a resource shows in place of its content: a skeleton while it loads, the server's message when it failed, or null.
export function pending(resource) {
  if (!resource || resource.data) return null;
  if (resource.loading) return html`<${Skeleton} />`;
  return resource.error ? html`<div class="block-error" role="alert">Could not be read: ${resource.error}</div>` : null;
}

// A titled card whose body waits behind a skeleton and shows its own error. `flush` lets a table touch the edges;
// `note` is quiet text beside the title and `actions` sit at the right.
export function Block({ title, note, resource, children, testid, actions, flush, kind }) {
  return html`<section class=${"card" + (flush ? " card-flush" : "") + (kind ? " " + kind : "")} data-test=${testid}>
    ${title ? html`<header><h2>${title}</h2>${note ? html`<span class="note">${note}</span>` : null}
      ${actions ? html`<span class="end tags">${actions}</span>` : null}</header>` : null}
    ${pending(resource) || html`<${Stale} resource=${resource} />${children}`}
  </section>`;
}

export function Cell({ column, value }) {
  if (value === null || value === undefined || value === "") return html`<td>${isNumber(column) || isMeasure(column) ? "—" : null}</td>`;
  if (isStatus(column)) return html`<td><${Badge} value=${value} square=${true} /></td>`;
  if (isDateTime(column) || isDateOnly(column)) {
    return html`<td><time datetime=${String(value)} title=${String(value)}>${show(column, value)}</time></td>`;
  }
  const cls = isNumber(column) ? "num" : isLong(column) ? "long" : "";
  return html`<td class=${cls}>${String(value)}</td>`;
}

const order = (a, b) => {
  const x = a === null || a === undefined ? "" : a;
  const y = b === null || b === undefined ? "" : b;
  if (x !== "" && y !== "" && Number.isFinite(Number(x)) && Number.isFinite(Number(y))) return Number(x) - Number(y);
  return String(x).localeCompare(String(y));
};

// A table with labelled, optionally sortable headers; `cells` draws a column its own way, `heads` names one its own way and `trail` adds a last cell.
export function Table({ columns, rows, onPick, sortable, cells = {}, heads = {}, trail, testid, empty }) {
  const [sort, setSort] = useState({ column: "", dir: 1 });
  const sorted = useMemo(() => {
    if (!sort.column) return rows;
    return [...rows].sort((a, b) => sort.dir * order(a[sort.column], b[sort.column]));
  }, [rows, sort]);
  const flip = (column) => setSort((old) => ({ column, dir: old.column === column ? -old.dir : 1 }));
  const mark = (column) => (sort.column === column ? (sort.dir > 0 ? " ▲" : " ▼") : "");
  if (!rows.length) return html`<div class="empty" data-test=${testid}>${empty || "Nothing to show."}</div>`;
  return html`<div class="table-wrap"><table data-test=${testid}>
    <thead><tr>
      ${columns.map((column) => html`<th aria-sort=${sort.column === column ? (sort.dir > 0 ? "ascending" : "descending") : "none"}>
        ${sortable ? html`<button type="button" onClick=${() => flip(column)}>${heads[column] || label(column)}${mark(column)}</button>`
          : heads[column] || label(column)}</th>`)}
      ${trail ? html`<td></td>` : null}
    </tr></thead>
    <tbody>${sorted.map((row, index) => html`<tr key=${index} class=${onPick ? "pick" : ""} onClick=${onPick ? () => onPick(row) : null}>
      ${columns.map((column) => (cells[column] ? html`<td>${cells[column](row)}</td>` : html`<${Cell} column=${column} value=${row[column]} />`))}
      ${trail ? trail(row) : null}
    </tr>`)}</tbody>
  </table></div>`;
}

// A form that posts through `send`, resets itself when it succeeds and reports a refusal; `reload` runs after either.
export function useSubmit({ send, onError, after }) {
  const [version, setVersion] = useState(0);
  const submit = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const body = Object.fromEntries([...new FormData(form, event.submitter)].filter(([, v]) => v));
    try {
      onError("");
      await send(body);
      setVersion((n) => n + 1);
    } catch (error) {
      onError(error.message);
      if (error.status === 409 && after) await after();
      return;
    }
    if (after) await after();
  };
  return [submit, version];
}
