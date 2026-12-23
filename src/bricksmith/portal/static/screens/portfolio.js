// The "portfolio" screen: key figures and one table of epics (a row opens its waves and members at risk), and the Gantt
// of the work source's schedule. Views: "portfolio" (default) and "gantt". Both are read-only and each draws its head.
// Every figure is counted from the reads; dates are read from the schedule, never invented.
import {
  html, useState, useResource, ResourceView, PageHead, Card, CodeBlock, KpiRow, Kpi, FilterBar, SearchField, Select, Chips,
  SegBar, Tag, Empty, Behind, atLeast, plural, route, stylesheet,
} from "/static/js/kit.js";
import { GanttView } from "/static/screens/portfolio/gantt.js";

await stylesheet("/static/screens/portfolio.css");
export const ownsHead = true;

const BASE = "/api/panels/portfolio";
const STATES = [["done", "ok", "done"], ["building", "accent", "in progress"], ["open", "pale", "not started"], ["blocked", "critical", "blocked"]];
const HEALTH = [["clear", "On track"], ["blocked", "Blocked"], ["slipping", "Slipping"], ["late", "Late"], ["done", "Done"], ["undated", "No dates"],
  ["unread", "Not known"], ["empty", "No specs"], ["unreadable", "Unreadable"]];
const partsOf = (counts) => STATES.map(([kind, tone, word]) => [tone, counts[kind], word]);
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const epicHref = (id) => route("tasks", "epic:" + id);

export const query = (name, params) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
  return `${BASE}/${name}${q ? "?" + q : ""}`;
};

export function Source({ cli }) {
  return html`<div class="stack pf-source"><p class="note" data-test="pf-source">Source: quenching spec store (schedule and epics, read-only).</p>
    ${cli ? html`<${CodeBlock} text=${cli} data-test="view-cli" />` : null}</div>`;
}

// Why no verdict here rests on a date: the source of the specs reads none.
function DatesUnread({ reason }) {
  return reason ? html`<div class="notice" role="status" data-test="dates-unread">
    <span>${capital(reason)}. No epic is judged by its dates here.</span></div>` : null;
}

// A count over the epics that were read, or without the dates, is a floor; a floor of none is a dash.
function Figures({ figures: f, tag, noDates }) {
  const scope = tag ? `with the tag ${tag}` : "in the store";
  const missing = f.unreadable ? `${f.unreadable} could not be read` : "";
  return html`<${KpiRow} data-test="pf-figures">
    <${Kpi} label="Open epics" value=${atLeast(f.epics, tag && missing) ?? "—"} text=${missing || scope} />
    <${Kpi} label="Specs done" value=${missing && !f.total ? "—" : `${f.done} of ${f.total}`}
      text=${missing ? "in the epics that were read" : "specs listed by the open epics"} />
    <${Kpi} label="Specs at risk" value=${atLeast(f.at_risk, missing || noDates) ?? "—"} tone=${f.at_risk ? "attention" : undefined}
      text=${[`${f.blocked} blocked`, noDates ? "slipping is not known" : `${f.slipping} slipping`, missing].filter(Boolean).join(" · ")} /><//>`;
}

function Wave({ wave }) {
  return html`<li class="pf-wave" data-wave=${wave.wave}>
    <span class="pf-wave-title">${wave.wave}. ${wave.title}</span>
    <${SegBar} parts=${partsOf(wave)} height=${6} />
    <span class="num" data-test="wave-numbers">${wave.done}/${wave.total} done${wave.blocked ? ` · ■ ${wave.blocked} blocked` : ""}</span></li>`;
}

function Detail({ row, noDates }) {
  const mix = Object.entries(row.mix);
  return html`<div class="pf-detail">
    ${row.waves.length ? html`<ul class="pf-waves">${row.waves.map((w) => html`<${Wave} wave=${w} />`)}</ul>` : null}
    <p class="pf-mix" data-test="stage-mix"><span class="note">Stages</span>
      ${mix.length ? mix.map(([stage, n]) => html`<span class="chip">${stage} ${n}</span> `) : "No specs."}</p>
    ${row.at_risk.length ? html`<div data-test="at-risk"><strong>■ At risk (${atLeast(row.at_risk.length, noDates)})</strong>
      <ul>${row.at_risk.map((m) => html`<li data-risk=${m.label}>${m.label} ${m.title}: ${m.reason}</li>`)}</ul></div>`
      : html`<p class="note" data-test="at-risk-none">${noDates ? "No spec is blocked. Whether one is slipping is not known." : "No spec at risk."}</p>`}
  </div>`;
}

function Epic({ row, open, toggle, noDates }) {
  const c = row.counts;
  return html`<tbody data-epic=${row.id}><tr class="pf-row">
    <td><div class="pf-epic">
      <button type="button" class="pf-caret" aria-expanded=${open} aria-label=${`${open ? "Close" : "Open"} the waves of epic ${row.id}`}
        disabled=${Boolean(row.error)} onClick=${toggle}>${open ? "▾" : "▸"}</button>
      <span class="pf-rank num" title="rank in the store">${row.rank ?? ""}</span>
      <span class="pf-name"><a href=${epicHref(row.id)}>${row.title}</a>
        <span class="pf-meta"><code>#${row.id}</code>${row.tags.map((t) => html`<${Tag} kind>${t}<//>`)}
          ${row.error ? null : html`<span>${plural(row.waves.length, "wave")} · ${plural(c.total, "spec")}</span>`}
          ${row.owner ? html`<span>owner ${row.owner}</span>` : null}</span></span></div></td>
    <td>${row.error ? html`<span class="ink-critical" role="alert">This epic could not be read: ${row.error}</span>` : html`<div class="pf-progress">
      <${SegBar} parts=${partsOf(c)} /><span class="note" data-test="epic-progress">${c.done}/${c.total} done${c.blocked ? ` · ${c.blocked} blocked` : ""}</span></div>`}</td>
    <td class="pf-dates"><span data-test="epic-dates">${row.dates ? html`<span class="num">${row.dates.start}</span> <span class="num">to ${row.dates.end}</span>` : row.error || noDates ? "Not read" : "No dates"}</span>
      ${row.target ? html`<span class="sub">epic target ${row.target}</span>` : null}</td>
    <td data-test="epic-health" data-health=${row.health.key}><${Tag} tone=${row.health.tone}>${row.health.label}<//>
      <span class="sub">${row.health.reason}</span></td></tr>
    ${open && !row.error ? html`<tr class="pf-open"><td colspan="4"><${Detail} row=${row} noDates=${noDates} /></td></tr>` : null}</tbody>`;
}

function Legend() {
  return html`<p class="pf-legend">${STATES.map(([kind, , word]) => html`<span><i class=${"swatch swatch-" + kind} aria-hidden="true"></i>Specs ${word}</span>`)}</p>`;
}

function Epics({ data, tag, setTag }) {
  const [text, setText] = useState("");
  const [health, setHealth] = useState("");
  const [open, setOpen] = useState([]);
  const toggle = (id) => setOpen(open.includes(id) ? open.filter((o) => o !== id) : [...open, id]);
  const count = (key) => data.rows.filter((r) => r.health.key === key).length;
  const chips = [["", "All", data.rows.length], ...HEALTH.map(([key, word]) => [key, word, count(key)]).filter(([, , n]) => n)];
  const needle = text.trim().toLowerCase();
  const shown = data.rows.filter((r) => (!health || r.health.key === health)
    && (!needle || `#${r.id} ${r.title}`.toLowerCase().includes(needle)));
  return html`<${Card} flush data-test="pf-epics">
    <${FilterBar} end=${html`<span class="note" data-test="pf-shown">${shown.length} of ${plural(data.rows.length, "epic")}</span>`}>
      <${SearchField} label="Filter epics by name" value=${text} onInput=${setText} data-test="filter-name" />
      <${Chips} label="Health" options=${chips} value=${health} onPick=${setHealth} data-test="filter-health" />
      ${data.tags.length ? html`<${Select} label="Tag" value=${tag} onPick=${setTag} options=${data.tags.map((t) => [t, t])}
        all="All" data-test="filter-tag" />` : null}<//>
    <table class="table pf-table"><caption class="sr-only">Open epics</caption>
      <colgroup><col /><col class="col-progress" /><col class="col-dates" /><col class="col-health" /></colgroup>
      <thead><tr>${["Epic", "Progress", "Dates", "Health"].map((h) => html`<th scope="col">${h}</th>`)}</tr></thead>
      ${shown.map((row) => html`<${Epic} key=${row.id} row=${row} noDates=${data.dates_unread} open=${open.includes(row.id)} toggle=${() => toggle(row.id)} />`)}
    </table>
    ${shown.length ? null : html`<${Empty} text=${tag && data.figures.unreadable ? "No epic that was read matches these filters." : "No epic matches these filters."} />`}
    <${Legend} /><//>`;
}

function PortfolioView({ panel, view, tick }) {
  const [tag, setTag] = useState("");
  const res = useResource(query("portfolio", { tag }), tick);
  return html`<div class="stack" data-test="portfolio-view">
    <${PageHead} panel=${panel} view=${view} lead="Every open epic with the state of its specs, its dates and what puts it at risk."
      actions=${html`<a class="btn" href=${route("portfolio", "gantt")}>Open the Gantt</a>`} />
    <${Behind} resources=${[res]} />
    <${ResourceView} resource=${res} isEmpty=${(d) => !d.rows.length && !d.filters.tag} empty=${res.error ? "There was no open epic at the last read that answered." : "No open epic in this store."}>${(d) => html`
      <div class="stack"><${DatesUnread} reason=${d.dates_unread} />
        <${Figures} figures=${d.figures} tag=${d.filters.tag} noDates=${d.dates_unread} />
        <${Epics} data=${d} tag=${tag} setTag=${setTag} /><${Source} cli=${d.cli} /></div>`}<//></div>`;
}

export default function PortfolioScreen({ panel, view, tick }) {
  const name = view === "gantt" ? "gantt" : "portfolio";
  return html`<div class="portfolio" data-test="portfolio" data-view=${name}>
    ${name === "gantt" ? html`<${GanttView} panel=${panel} view="gantt" tick=${tick} query=${query} Source=${Source} />`
      : html`<${PortfolioView} panel=${panel} view="" tick=${tick} />`}</div>`;
}
