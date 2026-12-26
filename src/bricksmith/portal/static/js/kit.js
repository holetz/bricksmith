// The portal's shared kit: the vendored component base, the API client, the loading hook, the components and the states.
// docs/how-to/portal-screens.md lists every component with its props.
// Screens import from here only ("/static/js/kit.js"), so every screen looks and fails the same way. Data is written
// as text (escaped by Preact), never as markup; a state always carries its word, never colour alone.
import { encoded } from "/static/app/js/address.js";
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo,
} from "/static/vendor/htm-preact-standalone.module.js";

export { html, render, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo };

const sheets = new Map();

// Load one stylesheet once and resolve when it applies, so a screen never draws unstyled. A screen module awaits it at
// its top level: `await stylesheet("/static/screens/<id>.css")`. A sheet that fails to load never blocks the screen.
export function stylesheet(href) {
  if (!sheets.has(href)) {
    sheets.set(href, new Promise((resolve) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = href;
      link.addEventListener("load", resolve);
      link.addEventListener("error", resolve);
      document.head.appendChild(link);
    }));
  }
  return sheets.get(href);
}

export const STATES = ["ok", "unknown", "running", "attention", "critical"];
const SYMBOL = { ok: "✓", unknown: "?", running: "↻", attention: "!", critical: "✕" };

export class ApiError extends Error {
  constructor(message, status, offline = false) {
    super(message);
    this.status = status;
    this.offline = offline;
  }
}

// A read that got no answer at all (the connection was cut, the network changed) is asked once more: nobody would
// repeat it before the next refresh. A write is never sent twice, because the first one may have reached the server.
const RETRY_MS = 200;

async function send(path, init) {
  try {
    return await fetch(path, init);
  } catch (error) {
    if (init.method !== "GET") throw error;
    await new Promise((done) => { setTimeout(done, RETRY_MS); });
    return fetch(path, init);
  }
}

// One press of "Read again". Its id goes with every read the press causes, so the server goes past its cache once for
// each panel however many reads the screen makes; the periodic refresh carries none.
let presses = 0;
export const press = () => `${Date.now().toString(36)}-${++presses}-${Math.random().toString(36).slice(2, 10)}`;

// The refresh a person asked for in the shell: its tick and its press.
const asked = { tick: 0, id: "" };
export function askAgain(tick) { asked.tick = tick; asked.id = press(); }
// The press behind the move to this tick, or undefined when the periodic refresh moved it.
export const pressOf = (tick) => (tick === asked.tick ? asked.id : undefined);
// The tick of that last press: a resource given it reloads when a person asks, and not on the periodic refresh.
export const askedTick = () => asked.tick;
// Whether a person asked for the refresh `tick`; the periodic one is nobody's.
export const isAsked = (tick) => tick === asked.tick;

// Read everything on the screen again, as the button at the foot of the navigation does.
export const READ_AGAIN = "portal-read-again";
export const readAgain = () => { window.dispatchEvent(new Event(READ_AGAIN)); };

// GET (or POST with a JSON body) one API path; a refusal throws its message, an unreachable server throws offline.
// `again` is the press that asked for this read.
export async function api(path, { method = "GET", body, again } = {}) {
  let reply;
  try {
    reply = await send(path, {
      method,
      credentials: "same-origin",
      headers: {
        accept: "application/json", ...(body === undefined ? {} : { "content-type": "application/json" }), ...(again ? { "x-read-again": again } : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("The portal server cannot be reached.", 0, true);
  }
  const text = await reply.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!reply.ok) {
    const message = reply.status === 401 ? "The session ended: open the portal again through its link."
      : (data && data.error) || `The server answered ${reply.status}.`;
    throw new ApiError(message, reply.status);
  }
  return data;
}

// One resource: loads when `path` changes, reloads silently when `tick` moves and keeps its data on screen meanwhile.
// `reload` may be answered from the server's cache; `again` is a person's "Read again" and never is.
export function useResource(path, tick) {
  const [state, setState] = useState({ path, data: null, error: null, loading: Boolean(path) });
  const seq = useRef(0);
  const seen = useRef(tick);
  const load = useCallback(async (silent, again) => {
    if (!path) return;
    const mine = ++seq.current;
    if (!silent) setState({ path, data: null, error: null, loading: true });
    try {
      const data = await api(path, { again });
      if (mine === seq.current) setState({ path, data, error: null, loading: false });
    } catch (error) {
      if (mine === seq.current) setState((old) => ({ path, data: silent ? old.data : null, error, loading: false }));
    }
  }, [path]);
  useEffect(() => { load(false); }, [path]);
  useEffect(() => {
    const moved = seen.current !== tick; // a screen opened after the press reads as usual
    seen.current = tick;
    if (tick) load(true, moved ? pressOf(tick) : undefined);
  }, [tick]);
  // an answer belongs to the path it was asked for: until the new one arrives there is none
  const now = state.path === path ? state : { data: null, error: null, loading: Boolean(path) };
  return { ...now, reload: () => load(true), again: () => load(true, press()) };
}

// While the panel list holds a summary the server has not computed yet ("pending"), re-read it silently every
// `seconds`: a cold load fills in as the summaries land instead of waiting for the periodic refresh.
export function usePendingReload(resource, seconds = 2) {
  const waiting = Boolean(resource.data && (resource.data.panels || []).some((p) => p.summary && p.summary.pending));
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = setTimeout(resource.reload, seconds * 1000);
    return () => clearTimeout(timer);
  }, [resource.data, waiting]);
}

// ---- icons -----------------------------------------------------------------------------------------------------

// The icon set, by name: one 24x24 stroke each, drawn for this portal. A panel names one in `Panel.icon`.
export const ICONS = {
  home: "M4 11l8-7 8 7v9h-5v-6H9v6H4z",
  portfolio: "M3 8h18v12H3zM9 8V4h6v4M3 13h18",
  gantt: "M4 3v17h17M8 7h7M10 12h9M8 16h5",
  board: "M4 4h4v16H4zM10 4h4v9h-4zM16 4h4v6h-4z",
  sessions: "M4 5h16v5H4zM4 13h16v5H4zM7 7.5h.01M7 15.5h.01",
  terminal: "M4 5h16v14H4zM7 9l3 3-3 3M12 15h5",
  pulse: "M3 12h4l3-7 4 14 3-7h4",
  bell: "M6 9a6 6 0 0 1 12 0c0 6 2 8 2 8H4s2-2 2-8M10 21h4",
  sliders: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  shield: "M12 3l8 3v5c0 5-3.4 8.4-8 10-4.6-1.6-8-5-8-10V6zM8.5 12l2.5 2.5 4.5-4.5",
  jobs: "M4 4h6v6H4zM14 14h6v6h-6zM7 10v7h7",
  queue: "M4 6h16M4 12h16M4 18h9",
  timeline: "M4 3v18h17M7 6h6M10 11h8M13 16h6",
  money: "M12 3v18M17 7c-1-1.7-2.8-2-5-2-3 0-5 1.3-5 3.5S9 12 12 12s5 1.3 5 3.5S15 19 12 19c-2.2 0-4-.3-5-2",
  chart: "M4 4h16v16H4zM8 16v-4M12 16V8M16 16v-6",
  refresh: "M19 8a8 8 0 1 0 1 5M20 4v5h-5",
  sparkles: "M11 4l2 5 5 2-5 2-2 5-2-5-5-2 5-2zM18 15l1 2.5L21.5 18.5 19 19.5 18 22l-1-2.5-2.5-1L17 17.5z",
  chat: "M4 5h16v11H9l-5 4zM8 9h8M8 12h5",
  cube: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9",
  trend: "M4 20h16M4 13h4l3-7 4 9 2-4h3",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 20a8 8 0 0 1 16 0",
  help: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .8-1 1.7M12 17v.01",
  gear: "M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.2 2.2M16.2 16.2l2.2 2.2M5.6 18.4l2.2-2.2M16.2 7.8l2.2-2.2",
  info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8v.01",
  panel: "M4 5h16v14H4zM4 10h16",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
  sun: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 3v2M12 19v2M3 12h2M19 12h2M6 6l1 1M17 17l1 1M6 18l1-1M17 7l1-1",
  moon: "M20 14A8 8 0 0 1 10 4a8 8 0 1 0 10 10z",
  plus: "M12 5v14M5 12h14",
  close: "M6 6l12 12M18 6L6 18",
  menu: "M4 7h16M4 12h16M4 17h16",
  chevron: "M6 9l6 6 6-6",
  check: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM8 12.5l3 3 5-6",
};

// Decorative (hidden from screen readers): the text beside it, or the control's `aria-label`, carries the meaning.
export function Icon({ name, size = 16, width = 1.8 }) {
  return html`<svg class="icon" width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width=${width} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${ICONS[name] || ICONS.panel} /></svg>`;
}

// ---- words and routes ------------------------------------------------------------------------------------------

export const SECTION_TITLES = {
  overview: "Overview", work: "Tasks", development: "Development", engineering: "Engineering", data: "Data", bi: "BI",
  ai: "AI", mlops: "MLOps", support: "Support",
};

export const route = (panel, view) => "#/" + [panel, view].filter(Boolean).map(encoded).join("/");

// A screen that shows what was picked in its own address, without leaving the screen or adding to the history.
export const PICKED = "portal:picked";
export function pickView(panel, view) {
  history.replaceState(history.state, "", route(panel, view));
  window.dispatchEvent(new Event(PICKED));
}
export const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;

// "40 s ago", "3 min ago", "5 h ago", "2 d ago" from a time in milliseconds or an ISO text; "" when it is neither.
export function ago(when) {
  const at = typeof when === "number" ? when : Date.parse(when || "");
  if (Number.isNaN(at)) return "";
  const s = Math.max(0, Math.round((Date.now() - at) / 1000));
  if (s < 5) return "now";
  if (s < 90) return `${s} s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172_800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86_400)} d ago`;
}

// The navigation entry a route lights up: the view's own link, else the panel's first link that is a screen.
export function activeLink(panel, view) {
  const links = (panel.links || []).filter((l) => !l.create);
  return links.find((l) => l.view === (view || "")) || links[0] || { view: "", title: panel.title, icon: panel.icon };
}

// ---- page ------------------------------------------------------------------------------------------------------

// Where the screen is: `items` is [{text, href?}], the last one being the current page.
export function Breadcrumb({ items }) {
  return html`<nav class="crumbs" aria-label="Breadcrumb">${items.map((item, i) => html`
    ${i ? html`<span class="crumb-sep" aria-hidden="true">›</span>` : null}
    ${i === items.length - 1 ? html`<strong aria-current="page">${item.text}</strong>`
      : item.href ? html`<a href=${item.href}>${item.text}</a>` : html`<span>${item.text}</span>`}`)}</nav>`;
}

// The head of a screen: breadcrumb, badges, the one h1, one line of support text and the actions. With `panel` it
// fills in what is not given: the section, the view's title and the panel's summary. `crumbs` go between the section
// and the title. The shell draws it for every screen whose module does not export `ownsHead = true`.
export function PageHead({ panel, view, title, lead, crumbs = [], badges, actions }) {
  const shown = title || (panel ? activeLink(panel, view).title : "");
  const section = panel && panel.section !== "overview" ? [{ text: SECTION_TITLES[panel.section] || panel.section }] : [];
  const summary = lead === undefined && panel ? panel.summary.text : "";
  return html`<${Breadcrumb} items=${[...section, ...crumbs, { text: shown }]} />
    <header class="page-head">
      <div class="page-title">${badges ? html`<div class="badges">${badges}</div>` : null}
        <h1>${shown}</h1>
        ${lead ? html`<p>${lead}</p>` : summary ? html`<p data-test="summary-text">${summary}</p>` : null}</div>
      ${actions ? html`<div class="page-actions">${actions}</div>` : null}</header>`;
}

// A card: `title` with a quiet `note` beside it and `actions` at the right. `flush` lets a table or a list touch the edges.
export function Card({ title, note, actions, flush, children, ...rest }) {
  return html`<section class=${"card" + (flush ? " card-flush" : "")} ...${rest}>
    ${title ? html`<header class="card-head"><h2>${title}</h2>${note ? html`<span class="note">${note}</span>` : null}
      ${actions ? html`<span class="end">${actions}</span>` : null}</header>` : null}
    ${children}</section>`;
}

// A list at the left and the detail of the chosen row at the right; the detail wraps below on a narrow panel.
export function Split({ children, detail, label = "Detail", ...rest }) {
  return html`<div class="split" ...${rest}><div class="split-main">${children}</div>
    ${detail ? html`<aside class="split-side" aria-label=${label}>${detail}</aside>` : null}</div>`;
}

// ---- figures ---------------------------------------------------------------------------------------------------

// A row of key figures that share the width.
export function KpiRow({ children, ...rest }) {
  return html`<div class="kpi-row" ...${rest}>${children}</div>`;
}

// One key figure: its label, the value, the unit beside it, the line that explains it and where it came from. `tone`
// (ok, attention, critical, accent) colours the value, so say in words what it means. `href` makes the card a link.
export function Kpi({ label, value, unit, text, source, tone, href, children, ...rest }) {
  const body = html`<span class="kpi-label">${label}</span>
    <span class="kpi-line"><span class=${"kpi-value" + (tone ? " ink-" + tone : "")}>${value}</span>${unit ? html` <span class="kpi-unit">${unit}</span>` : null}</span>
    ${children}
    ${text ? html`<span class="kpi-text">${text}</span>` : null}
    ${source ? html`<span class="kpi-text">Source: ${source}</span>` : null}`;
  return href ? html`<a class="kpi" href=${href} ...${rest}>${body}</a>` : html`<div class="kpi" ...${rest}>${body}</div>`;
}

// Progress as a thin bar and "3/7". `tone` is accent, ok, attention or critical; `label` names it for screen readers.
export function Progress({ done, total, tone = "accent", label = "Progress", unit = "" }) {
  const share = total ? Math.min(100, (done / total) * 100) : 0;
  return html`<span class="progress"><svg class="track" role="img" aria-label=${`${label}: ${done} of ${total}`} width="100%" height="4">
    <rect class=${"fill-" + tone} width=${share + "%"} height="4" rx="2" /></svg>
    <span class="num">${done}/${total}${unit ? " " + unit : ""}</span></span>`;
}

// A bar of proportional parts: [[tone, count, word]]. The words and counts are its name, so colour never stands alone.
// A part is [tone, count, word, said]: ``said`` replaces the count and word of the label where the screen says more.
export function SegBar({ parts, height = 8, empty = "nothing yet" }) {
  const shown = parts.filter(([, n]) => n > 0);
  const total = shown.reduce((sum, [, n]) => sum + n, 0);
  let x = 0;
  return html`<svg class="segbar" role="img" width="100%" height=${height}
      aria-label=${parts.map(([tone, n, word, said]) => said ?? (n > 0 ? `${n} ${word || tone}` : "")).filter(Boolean).join(", ") || empty}>
    ${shown.map(([tone, n]) => { const at = x; x += (n / total) * 100; return html`<rect class=${"fill-" + tone} x=${at + "%"} width=${(n / total) * 100 + "%"} height=${height} />`; })}</svg>`;
}

// What each fill of a bar means: [[fill class, word]] after an optional lead-in. It draws with the bars' own classes.
export function Legend({ lead, items, ...rest }) {
  return html`<span class="legend" ...${rest}>${lead}${items.map(([fill, word]) => html`<span key=${word}>
    <svg width="8" height="10" aria-hidden="true"><rect class=${fill} width="6" height="10" rx="1" /></svg> ${word}</span>`)}</span>`;
}

// ---- tags ------------------------------------------------------------------------------------------------------

// A short word: a pill for a state, square corners for a `kind`. Tones: neutral, accent, strong, ok, attention, critical, outline.
export function Tag({ tone = "neutral", kind = false, children, ...rest }) {
  return html`<span class=${`tag tone-${tone}${kind ? " tag-kind" : ""}`} ...${rest}>${children}</span>`;
}

// ---- controls --------------------------------------------------------------------------------------------------

// The row of controls above a list; what sits in `end` goes to the right.
export function FilterBar({ children, end, ...rest }) {
  return html`<div class="filter-bar" ...${rest}>${children}${end ? html`<span class="end">${end}</span>` : null}</div>`;
}

export function SearchField({ label, value, onInput, placeholder, ...rest }) {
  return html`<label class="search-field"><${Icon} name="search" size=${15} width=${2} /><input type="search" aria-label=${label}
    placeholder=${placeholder || label} value=${value} onInput=${(e) => onInput(e.target.value)} ...${rest} /></label>`;
}

// `options` is [[value, text]]; `all` names the empty choice.
export function Select({ label, value, onPick, options, all, ...rest }) {
  return html`<label class="field">${label} <select value=${value} onChange=${(e) => onPick(e.target.value)} ...${rest}>
    ${all === undefined ? null : html`<option value="">${all}</option>`}
    ${options.map(([id, text]) => html`<option value=${id} selected=${id === value}>${text}</option>`)}</select></label>`;
}

// Switch between a few views of the same data: `options` is [[value, text, count?]].
export function Segmented({ label, options, value, onPick, ...rest }) {
  return html`<span class="segmented" role="group" aria-label=${label} ...${rest}>${options.map(([id, text, n]) => html`<button
    type="button" aria-pressed=${value === id} data-value=${id} onClick=${() => onPick(id)}>${text}${n === undefined ? null : html` · ${n}`}</button>`)}</span>`;
}

// Pick one of many short filters, as pills that wrap: `options` is [[value, text, count?]].
export function Chips({ label, options, value, onPick, ...rest }) {
  return html`<div class="chips" role="group" aria-label=${label} ...${rest}>${options.map(([id, text, n]) => html`<button
    type="button" aria-pressed=${value === id} data-value=${id} onClick=${() => onPick(id)}>${text}${n === undefined ? null : html` · ${n}`}</button>`)}</div>`;
}

// `tabs` is [{id, text, count?, href?}]. With `href` they are links to views; without it, buttons that call `onPick`
// (arrow keys move between them) and the caller renders the panel with role="tabpanel".
export function Tabs({ label, tabs, current, onPick, ...rest }) {
  const face = (t) => html`${t.text}${t.count === undefined ? null : html` <span class="tab-count">${t.count}</span>`}`;
  if (tabs.some((t) => t.href)) {
    return html`<nav class="tabs" aria-label=${label} ...${rest}>${tabs.map((t) => html`<a href=${t.href} data-view=${t.id}
      aria-current=${t.id === current ? "page" : undefined}>${face(t)}</a>`)}</nav>`;
  }
  const keys = (event) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const next = (tabs.findIndex((t) => t.id === current) + step + tabs.length) % tabs.length;
    onPick(tabs[next].id);
    event.currentTarget.children[next].focus();
  };
  return html`<div class="tabs" role="tablist" aria-label=${label} onKeyDown=${keys} ...${rest}>${tabs.map((t) => html`<button type="button" role="tab"
    data-view=${t.id} aria-selected=${t.id === current} tabindex=${t.id === current ? 0 : -1} onClick=${() => onPick(t.id)}>${face(t)}</button>`)}</div>`;
}

// ---- data ------------------------------------------------------------------------------------------------------

// A dense table. `columns` is [{key, label, num?, className?, render?(row)}]; `rowKey(row)` identifies a row. With
// `onPick` the first cell is a button that chooses the row and `selected` marks it. `rowProps(row)` adds attributes
// (data-test and the like), `foot` is a quiet last line and `wide` scrolls the table instead of squeezing it.
export function Table({ columns, rows, rowKey, selected, onPick, rowProps, caption, foot, empty = "Nothing here yet.", wide, group, ...rest }) {
  const cell = (column, row, first) => {
    const value = column.render ? column.render(row) : row[column.key];
    return first && onPick ? html`<button type="button" class="row-pick" aria-pressed=${selected === rowKey(row)}
      onClick=${() => onPick(rowKey(row))}>${value}</button>` : value;
  };
  const face = (column) => [column.num ? "num" : "", column.className || ""].filter(Boolean).join(" ") || undefined;
  return html`<div class="scroll-x"><table class=${"table" + (wide ? " table-wide" : "")} ...${rest}>
      ${caption ? html`<caption class="sr-only">${caption}</caption>` : null}
      <thead><tr>${columns.map((c) => html`<th scope="col" class=${face(c)}>${c.label}</th>`)}</tr></thead>
      <tbody>${rows.flatMap((row, at) => [
        // a heading row where `group(row)` changes from the row before: the parts of one table, told apart
        group && group(row) && (!at || group(rows[at - 1]) !== group(row))
          ? html`<tr key=${"group " + group(row)} class="group"><th scope="colgroup" colspan=${columns.length}>${group(row)}</th></tr>` : null,
        html`<tr key=${rowKey(row)} class=${selected !== undefined && selected === rowKey(row) ? "selected" : undefined}
        ...${rowProps ? rowProps(row) : {}}>${columns.map((c, i) => html`<td class=${face(c)}>${cell(c, row, i === 0)}</td>`)}</tr>`])}
        ${rows.length ? null : html`<tr><td class="none" colspan=${columns.length}>${empty}</td></tr>`}</tbody>
    </table></div>${foot ? html`<p class="table-foot">${foot}</p>` : null}`;
}

// Names and values: `items` is [[name, value, props?]] (props go on the value). `tiles` draws each pair as a small
// filled block, two per row, the way a side detail shows them; `inline` puts them on one wrapping line.
export function Facts({ items, tiles, inline, ...rest }) {
  return html`<dl class=${"facts" + (tiles ? " facts-tiles" : inline ? " facts-inline" : "")} ...${rest}>
    ${items.filter(Boolean).map(([name, value, props]) => html`<div><dt>${name}</dt><dd ...${props || {}}>${value}</dd></div>`)}</dl>`;
}

// A command or a snippet on graphite; `copy` offers a button that copies the text.
export function CodeBlock({ text, copy, ...rest }) {
  const [done, setDone] = useState(false);
  const take = async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 2000); } catch { setDone(false); }
  };
  return html`<div class="code-block"><pre ...${rest}><code>${text}</code></pre>
    ${copy ? html`<button type="button" class="code-copy" onClick=${take}>${done ? "Copied" : "Copy"}</button>` : null}</div>`;
}

// What waits for a person on this screen, highlighted once: who it waits for, the question, why, and the actions.
export function DecisionStrip({ kicker = "Waiting for you", title, text, actions, ...rest }) {
  return html`<section class="decision" aria-label=${kicker} ...${rest}><div class="decision-text">
      <span class="kicker">${kicker}</span><strong>${title}</strong>${text ? html`<p>${text}</p>` : null}</div>
    ${actions ? html`<div class="page-actions">${actions}</div>` : null}</section>`;
}

// ---- dialog and notice -----------------------------------------------------------------------------------------

// One line saying what happened: `notice` is {kind: "ok" | "error", text, href?, test?}; null draws nothing.
export function Notice({ notice, onClose }) {
  if (!notice) return null;
  return html`<div class=${"notice notice-" + notice.kind} role=${notice.kind === "error" ? "alert" : "status"}
      data-test=${notice.test || "notice"}>
    <strong>${notice.kind === "error" ? "Not done" : "Done"}</strong> ${notice.text}
    ${notice.href ? html` <a href=${notice.href}>Open</a>` : null}
    <button type="button" class="btn btn-small" onClick=${onClose} aria-label="Dismiss">×</button></div>`;
}

// A modal; it focuses its first field (or the primary button) and Escape or a click outside closes it.
export function Dialog({ title, children, onClose, test = "dialog" }) {
  const box = useRef(null);
  useEffect(() => {
    const first = box.current && box.current.querySelector("input, textarea, button.primary");
    if (first) first.focus();
    const keys = (event) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);
  return html`<div class="dialog-backdrop" onClick=${(e) => { if (e.target === e.currentTarget) onClose(); }}>
    <div class="dialog" role="dialog" aria-modal="true" aria-label=${title} data-test=${test} ref=${box}>
      <h2>${title}</h2>${children}</div></div>`;
}

// ---- states ----------------------------------------------------------------------------------------------------

export function StateBadge({ state }) {
  const word = STATES.includes(state) ? state : "unknown";
  return html`<span class=${"state state-" + word} data-state=${word}>
    <span aria-hidden="true">${SYMBOL[word]}</span> ${word}</span>`;
}

// The shape of a screen while it loads: a title, `cards` blocks and `rows` lines.
export function Skeleton({ cards = 3, rows = 2 }) {
  return html`<span class="skeleton" aria-hidden="true"><span class="bone bone-title"></span>
    <span class="bone-row">${Array.from({ length: cards }, () => html`<span class="bone"></span>`)}</span>
    ${Array.from({ length: rows }, () => html`<span class="bone bone-line"></span>`)}</span>`;
}

export function Loading({ text = "Loading…", cards, rows }) {
  return html`<div class="loading" role="status" data-test="loading"><span class="sr-only">${text}</span><${Skeleton} cards=${cards} rows=${rows} /></div>`;
}

// Every state that replaces data: a quiet kicker, what happened, the detail, the remedy and the way out.
export function StateView({ kicker, title, text, remedy, actions, strip, icon, tone = "", ...rest }) {
  return html`<div class=${"state-view" + (tone ? " " + tone : "")} ...${rest}>
    ${kicker ? html`<span class="kicker">${kicker}</span>` : null}
    ${strip ? html`<span class="state-strip"><span class="dot" aria-hidden="true"></span>${strip}</span>` : null}
    ${icon ? html`<${Icon} name=${icon} size=${48} width=${1.6} />` : null}
    ${title ? html`<strong class="state-title">${title}</strong>` : null}
    ${text ? html`<span>${text}</span>` : null}
    ${remedy ? html`<span class="state-remedy">${remedy}</span>` : null}
    ${actions ? html`<span class="page-actions">${actions}</span>` : null}</div>`;
}

// Nothing to show. `done` says the emptiness is good news (a queue cleared) and `title` names it.
export function Empty({ text = "Nothing here yet.", title, done, actions }) {
  return html`<${StateView} tone="empty" data-test="empty" icon=${done ? "check" : undefined} title=${title} text=${text} actions=${actions} />`;
}

// What each refusal means and what the person can do about it.
const REFUSALS = {
  401: ["Session ended · 401", "Sign in again", "Open the portal through the link its terminal printed."],
  403: ["Not allowed · 403", "This needs a role you do not have", "Ask an approver, or open the portal without --read-only."],
  404: ["Not found · 404", "There is nothing at this address", "Check the address, or choose a screen from the navigation."],
  409: ["Conflict · 409", "Someone changed this first", "Nothing was written. Review the current version and decide again."],
  503: ["Unavailable · 503", "The source did not answer", "Try again; if it stays, read the portal's log."],
};

export function ErrorState({ error, retry }) {
  const text = typeof error === "string" ? error : (error && error.message) || "Something went wrong.";
  const [kicker, title, remedy] = REFUSALS[error && error.status] || ["Error", "This could not be shown", retry ? "Try again; if it stays, read the portal's log." : ""];
  return html`<${StateView} tone="error" role="alert" data-test="error" kicker=${kicker} title=${title} text=${text} remedy=${remedy}
    actions=${retry ? html`<button type="button" class="btn" onClick=${retry}>Retry</button>` : null} />`;
}

export function Offline({ retry }) {
  return html`<${StateView} tone="offline" role="alert" data-test="offline" kicker="Offline" strip="The portal server cannot be reached"
    text="What is shown is the last read and may be out of date. Nothing is sent halfway: a write waits until you try again."
    remedy="Check that the portal is still running in its terminal."
    actions=${retry ? html`<button type="button" class="btn" onClick=${retry}>Retry</button>` : null} />`;
}

// Pick the state of a resource: loading, offline, error, empty, or the children (a function of the data).
export function ResourceView({ resource, isEmpty, empty, children }) {
  if (resource.loading && !resource.data) return html`<${Loading} />`;
  if (resource.error && !resource.data) {
    return resource.error.offline ? html`<${Offline} retry=${resource.again} />`
      : html`<${ErrorState} error=${resource.error} retry=${resource.again} />`;
  }
  if (resource.data === null || (isEmpty && isEmpty(resource.data))) return html`<${Empty} text=${empty} />`;
  return typeof children === "function" ? children(resource.data) : children;
}

// A later read that failed leaves the earlier answer on screen: say so, with a way to read again.
export function Behind({ resources }) {
  const failed = resources.filter((r) => r.data && r.error);
  if (!failed.length) return null;
  return html`<div class="notice" role="alert" data-test="behind">
    <span>The last read failed, so what is shown may be out of date. ${failed[0].error.message}</span>
    <button type="button" class="btn btn-small" onClick=${() => failed.forEach((r) => r.again())}>Read again</button></div>`;
}

// The sources that did not answer while others did: `items` is [{title, reason, href?}] and `what` their noun. What was
// read stays on screen below it; nothing beside it may say "none".
export function Unread({ items, what = "source", retry }) {
  if (!items.length) return null;
  return html`<div class="notice" role="status" data-test="unread">
    <div class="notice-text"><strong>${plural(items.length, what)} could not be read. What is missing is not known.</strong>
      <ul>${items.map((i) => html`<li key=${i.title}>${i.href ? html`<a href=${i.href}>${i.title}</a>` : html`<b>${i.title}</b>`}: ${i.reason}</li>`)}</ul></div>
    ${retry ? html`<button type="button" class="btn btn-small" onClick=${retry}>Read again</button>` : null}</div>`;
}

// A figure over part of the data is a floor; a floor of none says nothing, so it is null.
export function atLeast(n, partial) {
  if (!partial) return n;
  return n ? `at least ${n}` : null;
}

// The words of a count in a bar's label: a floor says so, and a floor of none is not known.
export function said(n, partial, word) {
  if (!partial) return undefined;
  return n ? `at least ${n} ${word}` : `${word}: not known`;
}

const LATE = "the last read failed";

// An inbox item that says something was not read: nobody can act on it, so it is listed and never counted.
export const isNotice = (item) => item.kind === "unread";

// Whether how many items wait in a panel is not wholly known: it was read in part, or asked and not read at all.
export const notKnown = (summary) => Boolean(summary.partial || (summary.unread && !summary.pending));

// The heaviest of the states, in the order of STATES, the portal's own.
export const heaviest = (states) => states.reduce((top, s) => (STATES.indexOf(s) > STATES.indexOf(top) ? s : top), STATES[0]);

// What waits for a person, in one answer: the bell, its badge, its menu and Home's line, queue and footer take their words
// from here, so they name the same panels and the same count. `panels` carry their summaries, `inbox` is the resource of
// `/api/inbox` (null while nobody reads it) and `trouble` says why the summaries are not the current ones. It returns the
// count `waiting`, whether it is a floor (`partial`), the panels that could not be read (`unread`) or were read in part
// (`cut`), the sentence `words` and the badge's `count`.
export function whatWaits(panels, inbox, trouble = "") {
  const list = inbox && inbox.data;
  const unread = list ? [...list.unread] : [];
  const named = (id) => unread.some((u) => u.panel === id);
  for (const { id, title, summary } of panels) {
    if (summary.unread && !summary.pending && !named(id)) unread.push({ panel: id, title, reason: summary.reason });
  }
  const halves = new Set(list ? list.items.filter(isNotice).map((i) => i.panel) : []);
  const cut = panels.filter((p) => (p.summary.partial || halves.has(p.id)) && !named(p.id)).map((p) => ({ panel: p.id, title: p.title }));
  // the list itself answers for a summary that is still on its way
  const loading = list ? 0 : panels.filter((p) => p.summary.unread && p.summary.pending).length;
  const troubles = [...new Set([trouble, inbox && inbox.error ? LATE : ""])].filter(Boolean);
  const waiting = list ? list.items.filter((i) => !isNotice(i)).length : panels.reduce((n, p) => n + p.summary.waiting, 0);
  const gaps = Boolean(unread.length || cut.length || (troubles.length && panels.length));
  const partial = Boolean(gaps || loading || troubles.length);
  const words = [
    waiting ? `${atLeast(plural(waiting, "item"), partial)} waiting` : gaps ? "how many wait is not known" : "",
    unread.length ? `${plural(unread.length, "panel")} could not be read` : "",
    cut.length ? `${plural(cut.length, "panel")} read in part` : "",
    loading ? `${plural(loading, "panel")} still loading` : "",
    ...troubles,
  ].filter(Boolean).join(", ") || (list ? "nothing waits" : "nothing waits in the panels' summaries");
  const count = waiting ? `${waiting > 99 ? 99 : waiting}${partial || waiting > 99 ? "+" : ""}` : gaps ? "?" : "";
  return { waiting, partial, unread, cut, words, count };
}

// The panels of `whatWaits` that were read in part: why a count beside it is a floor.
export const readInPart = (cut) => `Read in part, so more may wait: ${cut.map((c) => c.title).join(", ")}.`;

// The panel's state, where its data comes from and the command that answers the same; the shell adds it to every screen.
export function ScreenFooter({ panel }) {
  return html`<footer class="screen-footer" data-test="screen-footer">
    <span>State: <${StateBadge} state=${panel.summary.state} /></span>
    <span>Source: <strong data-test="source">${panel.source || "not declared"}</strong></span>
    ${panel.cli ? html`<span>CLI: <code data-test="cli">${panel.cli}</code></span>` : null}
  </footer>`;
}
