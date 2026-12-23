// The "portfolio" screen: every epic as a row with progress per wave, the stage mix and the members at risk, and the
// Gantt of the work source's schedule. Views: "portfolio" (default) and "gantt". Both are read-only.
// Dates are read from the schedule, never invented: a spec without dates is listed apart.
import { html, useState, useResource, ResourceView, stylesheet } from "/static/js/kit.js";
import { Gantt, GanttTable } from "/static/screens/portfolio/gantt.js";

await stylesheet("/static/screens/portfolio.css");

const BASE = "/api/panels/portfolio";
const TABS = [["portfolio", "Portfolio"], ["gantt", "Gantt"]];
const href = (view) => "#/portfolio" + (view === "portfolio" ? "" : "/" + view);
const query = (name, params) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
  return `${BASE}/${name}${q ? "?" + q : ""}`;
};

function Command({ cli }) {
  return cli ? html`<p class="view-cli muted">Same answer from the CLI: <code data-test="view-cli">${cli}</code></p>` : null;
}

function Tabs({ current }) {
  return html`<nav class="tabs" aria-label="Portfolio views">${TABS.map(([view, label]) => html`<a href=${href(view)}
    aria-current=${current === view ? "page" : undefined} data-view=${view}>${label}</a>`)}</nav>`;
}

function Source() {
  return html`<p class="muted" data-test="pf-source">Source: quenching spec store (schedule and epics, read-only).</p>`;
}

function TagFilter({ tags, value, onChange }) {
  return tags.length ? html`<label class="filters">Tag <select value=${value} data-test="filter-tag"
    onChange=${(e) => onChange(e.target.value)}><option value="">All</option>
    ${tags.map((t) => html`<option value=${t}>${t}</option>`)}</select></label>` : null;
}

function WaveBar({ wave }) {
  const pct = wave.total ? Math.round((wave.done / wave.total) * 100) : 0;
  const blocked = wave.total ? Math.round((wave.blocked / wave.total) * 100) : 0;
  return html`<li class="pf-wave" data-wave=${wave.wave}>
    <span class="pf-wave-title">${wave.wave}. ${wave.title}</span>
    <span class="pf-bar" role="progressbar" aria-valuemin="0" aria-valuemax=${wave.total} aria-valuenow=${wave.done}
        aria-label=${`${wave.title}: ${wave.done} of ${wave.total} done`}>
      <span class="pf-done" style=${`width:${pct}%`}></span><span class="pf-blocked" style=${`width:${blocked}%`}></span></span>
    <span data-test="wave-numbers">${wave.done}/${wave.total} done${wave.blocked ? ` · ■ ${wave.blocked} blocked` : ""}</span></li>`;
}

function EpicRow({ row }) {
  if (row.error) {
    return html`<li class="pf-row" data-epic=${row.id}><h3>#${row.id} ${row.title}</h3>
      <p class="notice notice-error" role="alert">This epic could not be read: ${row.error}</p></li>`;
  }
  const mix = Object.entries(row.mix);
  return html`<li class="pf-row" data-epic=${row.id}>
    <h3><a href=${`#/tasks/${encodeURIComponent("epic:" + row.id)}`}>#${row.id} ${row.title}</a>
      ${row.progress ? html`<span class="muted" data-test="epic-progress"> ${row.progress.done}/${row.progress.total} done</span>` : null}</h3>
    <p class="muted" data-test="epic-dates">${row.dates ? `${row.dates.start} to ${row.dates.end}` : "No dates on its specs"}</p>
    <ul class="pf-waves">${row.waves.map((w) => html`<${WaveBar} wave=${w} />`)}</ul>
    <p data-test="stage-mix">${mix.length ? mix.map(([stage, n]) => html`<span class="chip">${stage} ${n}</span> `) : "No members."}</p>
    ${row.at_risk.length ? html`<div data-test="at-risk"><strong>■ At risk (${row.at_risk.length})</strong>
      <ul>${row.at_risk.map((m) => html`<li data-risk=${m.label}>${m.label} ${m.title}: ${m.reason}</li>`)}</ul></div>`
      : html`<p class="muted" data-test="at-risk-none">No member at risk.</p>`}
  </li>`;
}

function PortfolioView({ tick }) {
  const [tag, setTag] = useState("");
  const res = useResource(query("portfolio", { tag }), tick);
  return html`<section data-test="portfolio-view"><${Source} />
    <${ResourceView} resource=${res} isEmpty=${(d) => !d.rows.length} empty="No epic matches.">${(d) => html`
      <div class="board-bar"><${TagFilter} tags=${d.tags} value=${tag} onChange=${setTag} /></div>
      <ul class="pf-rows">${d.rows.map((row) => html`<${EpicRow} row=${row} />`)}</ul>
      <${Command} cli=${d.cli} />`}<//></section>`;
}

function GanttView({ tick }) {
  const [filters, setFilters] = useState({ epic: "", zoom: "week" });
  const res = useResource(query("gantt", filters), tick);
  return html`<section data-test="gantt-view"><${Source} />
    <${ResourceView} resource=${res}>${(d) => html`
      <div class="board-bar"><form class="filters" onSubmit=${(e) => e.preventDefault()}>
        <label>Epic <select value=${filters.epic} data-test="gantt-epic"
          onChange=${(e) => setFilters({ ...filters, epic: e.target.value })}><option value="">All</option>
          ${d.epics.map((e) => html`<option value=${e.id}>#${e.id} ${e.title}</option>`)}</select></label>
        <span role="group" aria-label="Zoom">${["week", "month"].map((z) => html`<button type="button" class="btn btn-small"
          data-zoom=${z} aria-pressed=${filters.zoom === z} onClick=${() => setFilters({ ...filters, zoom: z })}>${z}</button> `)}</span>
      </form></div>
      ${d.bars.length ? html`<${Gantt} data=${d} />
        <p data-test="critical-path">${d.critical_path.length ? `◆ Critical path: ${d.critical_path.map((i) => "#" + i).join(" → ")}` : "No critical path."}</p>
        <${GanttTable} bars=${d.bars} />`
        : html`<p class="empty" data-test="gantt-empty">${d.reason}</p>`}
      <section data-test="undated"><h3>Without dates (${d.undated.length})</h3>
        ${d.undated.length ? html`<ul>${d.undated.map((u) => html`<li data-undated=${u.id}>#${u.id} ${u.title}</li>`)}</ul>`
          : html`<p class="muted">Every spec in this view has a date.</p>`}</section>
      <${Command} cli=${d.cli} />`}<//></section>`;
}

export default function PortfolioScreen({ view, tick }) {
  const name = view === "gantt" ? "gantt" : "portfolio";
  return html`<div class="portfolio" data-test="portfolio" data-view=${name}><${Tabs} current=${name} />
    ${name === "gantt" ? html`<${GanttView} tick=${tick} />` : html`<${PortfolioView} tick=${tick} />`}</div>`;
}
