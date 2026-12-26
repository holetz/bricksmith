// The "portfolio" screen: key figures (deliveries and lead time among them) and one table of epics with who owns each
// and its next step (a row opens its waves and members at risk), and the Gantt
// of the work source's schedule. Views: "portfolio" (default) and "gantt". Both are read-only and each draws its head.
// Every figure is counted from the reads; dates are read from the schedule, never invented.
import {
  html, useState, useEffect, useResource, ResourceView, PageHead, Card, CodeBlock, KpiRow, Kpi, FilterBar, SearchField, Select, Chips,
  Segmented,
  SegBar, Tag, Empty, Behind, atLeast, said, plural, route, stylesheet,
} from "/static/js/kit.js";
import { GanttView } from "/static/screens/portfolio/gantt.js";

await stylesheet("/static/screens/portfolio.css");
export const ownsHead = true;

const BASE = "/api/panels/portfolio";
const STATES = [["done", "ok", "done"], ["building", "accent", "in progress"], ["open", "pale", "not started"], ["blocked", "critical", "blocked"]];
const UNMERGED = ["unmerged", "attention", "not merged"];
const UNREAD = ["unread", "neutral", "not read"];
const HEALTH = [["clear", "On track"], ["blocked", "Blocked"], ["slipping", "Slipping"], ["late", "Late"], ["done", "Done"], ["undated", "No dates"],
  ["unread", "Not known"], ["empty", "No specs"], ["unreadable", "Unreadable"]];
// The counts of a bar: [tone, specs, word, label]. A floor counts only what is certain: a spec whose blocked tasks were
// not read may be blocked, so it is not surely in progress or not started.
const partsOf = (counts) => [...STATES, UNMERGED, UNREAD].map(([kind, tone, word]) => {
  const n = counts[kind] || 0;
  let label;
  if (kind === "done") label = said(n, counts.unread, word);
  else if (kind === "blocked") label = n ? said(n, counts.unread || counts.unchecked, word) : undefined;
  else if ((kind === "building" || kind === "open") && n) {
    const unsure = counts.unsure?.[kind] || 0;
    label = said(n - unsure, counts.unread || unsure, word);
  }
  return [tone, n, word, label];
});
// What a count of an epic's specs leaves beside it: those given up and those whose state was not read.
const asideOf = (c) => `${c.unmerged ? ` · ${c.unmerged} not merged` : ""}${c.unread ? ` · ${c.unread} not read` : ""}${c.unchecked ? ` · tasks of ${c.unchecked} not read` : ""}${c.dropped ? ` · ${c.dropped} dropped` : ""}`;
// Done and blocked are floors while a spec that could change them was not read; a floor of none is a dash.
const doneOf = (c) => {
  const done = atLeast(c.done, c.unread);
  return done === null ? `done: not known, of ${c.total}` : `${done}/${c.total} done`;
};
const blockedOf = (c) => atLeast(c.blocked, c.unread || c.unchecked);
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const epicHref = (id) => route("tasks", "epic:" + id);

export const query = (name, params) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
  return `${BASE}/${name}${q ? "?" + q : ""}`;
};

export function Source({ cli }) {
  return html`<div class="stack pf-source"><p class="note" data-test="pf-source">Source: quenching spec store (schedule, epics and archive activity, read-only).</p>
    ${cli ? html`<${CodeBlock} text=${cli} data-test="view-cli" />` : null}</div>`;
}

// Why no verdict here rests on a date: the source of the specs reads none.
function DatesUnread({ reason }) {
  return reason ? html`<div class="notice" role="status" data-test="dates-unread">
    <span>${capital(reason)}. No epic is judged by its dates here.</span></div>` : null;
}

// The two figures of the deliveries, from their own read: a failure takes nothing from the table.
function Delivered({ res, tag }) {
  const d = res.data;
  const unread = d ? d.unread : res.error ? res.error.message : "";
  const retry = !d && res.error ? html`<button type="button" class="btn btn-small" onClick=${res.again}>Read again</button>` : null;
  let count = "—", countText = "Reading…", days = "—", daysText = "Reading…";
  if (unread) {
    countText = daysText = `Not read: ${unread}`;
  } else if (d) {
    const partial = d.partial.join("; ");
    const since = `since ${d.since}${tag ? ` with the tag ${tag}` : ""}`;
    count = atLeast(d.count, partial) ?? "—";
    countText = partial ? `Not all read: ${partial}` : d.count ? `specs closed as done ${since}` : `no spec closed as done ${since}`;
    if (d.median_days !== null) {
      days = String(d.median_days);
      daysText = [`creation to delivery, over ${plural(d.dated, "delivery", "deliveries")}`,
        d.count > d.dated ? `${d.count - d.dated} without a creation day` : "",
        partial ? "not all deliveries were read" : ""].filter(Boolean).join("; ");
    } else if (!d.count && !partial) {
      daysText = `no delivery ${since}`;
    } else {
      daysText = `${plural(d.dated, "delivery", "deliveries")} ${partial ? "read " : ""}with a creation day; a median needs ${d.floor}`;
    }
  }
  return html`<${Kpi} label=${`Deliveries, last ${d ? d.days : 30} days`} value=${count} text=${countText}
      data-test="pf-delivered">${retry}<//>
    <${Kpi} label="Median lead time" value=${days} unit=${days === "—" ? undefined : "d"} text=${daysText} data-test="pf-lead" />`;
}

// A count over the epics that were read, or without the dates, is a floor; a floor of none is a dash.
function Figures({ figures: f, tag, noDates }) {
  const scope = tag ? `with the tag ${tag}` : "in the store";
  const missing = f.unreadable ? `${f.unreadable} could not be read` : "";
  const slipping = atLeast(f.slipping, missing || f.unread);
  const unmerged = f.unmerged ? `${f.unmerged} not merged` : "";
  const hidden = [f.unread ? `${plural(f.unread, "spec")} not read` : "",
    f.unchecked ? `blocked tasks of ${plural(f.unchecked, "spec")} not read` : ""].filter(Boolean).join(" · ");
  const done = atLeast(f.done, missing || f.unread);
  const blocked = atLeast(f.blocked, missing || f.unread || f.unchecked);
  return html`<${Kpi} label="Open epics" value=${atLeast(f.epics, tag && missing) ?? "—"} text=${missing || scope} />
    <${Kpi} label="Specs done" value=${done === null || (missing && !f.total) ? "—" : `${done} of ${f.total}`}
      text=${[missing ? "in the epics that were read" : "specs listed by the open epics", unmerged, hidden].filter(Boolean).join(" · ")} />
    <${Kpi} label="Specs at risk" value=${atLeast(f.at_risk, missing || noDates || hidden) ?? "—"} tone=${f.at_risk ? "attention" : undefined}
      text=${[blocked === null ? "blocked: not known" : `${blocked} blocked`, noDates || slipping === null ? "slipping is not known" : `${slipping} slipping`, missing, hidden].filter(Boolean).join(" · ")} />`;
}

function Wave({ wave }) {
  return html`<li class="pf-wave" data-wave=${wave.wave}>
    <span class="pf-wave-title">${wave.wave}. ${wave.title}</span>
    <${SegBar} parts=${partsOf(wave)} height=${6} empty="no specs" />
    <span class="num" data-test="wave-numbers">${wave.total ? doneOf(wave) : "no specs"}${wave.blocked ? ` · ■ ${blockedOf(wave)} blocked` : ""}${asideOf(wave)}</span></li>`;
}

function Detail({ row, noDates }) {
  const partial = noDates || row.counts.unread || row.counts.unchecked;
  const mix = Object.entries(row.mix);
  return html`<div class="pf-detail">
    ${row.waves.length ? html`<ul class="pf-waves">${row.waves.map((w) => html`<${Wave} wave=${w} />`)}</ul>` : null}
    <p class="pf-mix" data-test="stage-mix"><span class="note">Stages</span>
      ${mix.length ? mix.map(([stage, n]) => html`<span class="chip">${stage} ${n}</span> `) : "No specs."}</p>
    ${row.at_risk.length ? html`<div data-test="at-risk"><strong>■ At risk (${atLeast(row.at_risk.length, partial)})</strong>
      <ul>${row.at_risk.map((m) => html`<li data-risk=${m.label}>${m.label} ${m.title}: ${m.reason}</li>`)}</ul></div>`
      : html`<p class="note" data-test="at-risk-none">${row.counts.unread || row.counts.unchecked ? "No spec that was read is at risk." : noDates ? "No spec is blocked. Whether one is slipping is not known." : "No spec at risk."}</p>`}
  </div>`;
}

// Wide enough for a column each for team, owner, quarter and next step; narrower, they fold into the other cells.
const WIDE = matchMedia("(min-width: 1360px)");
function useWide() {
  const [wide, setWide] = useState(WIDE.matches);
  useEffect(() => {
    const change = () => setWide(WIDE.matches);
    change();
    WIDE.addEventListener("change", change);
    return () => WIDE.removeEventListener("change", change);
  }, []);
  return wide;
}

// The epic's next step: its first open spec that waits for nothing. A finished epic, or one without specs, has none.
function NextStep({ row }) {
  if (row.error || row.next_unread) return html`<span class="note">Not read</span>`;
  if (!row.next) return row.all_waiting ? html`<span class="note">Every open spec waits</span>` : null;
  const text = `${row.next.label} ${row.next.title}`;
  return row.next.spec ? html`<a href=${route("tasks", "spec:" + row.next.spec)}>${text}</a>` : html`<span>${text}</span>`;
}

function Epic({ row, open, toggle, noDates, has, span, wide }) {
  const c = row.counts;
  return html`<tbody data-epic=${row.id}><tr class="pf-row">
    <td><div class="pf-epic">
      <button type="button" class="pf-caret" aria-expanded=${open} aria-label=${`${open ? "Close" : "Open"} the waves of epic ${row.id}`}
        disabled=${Boolean(row.error)} onClick=${toggle}>${open ? "▾" : "▸"}</button>
      <span class="pf-rank num" title="rank in the store">${row.rank ?? ""}</span>
      <span class="pf-name"><a href=${epicHref(row.id)}>${row.title}</a>
        <span class="pf-meta"><code>#${row.id}</code>${row.tags.map((t) => html`<${Tag} kind>${t}<//>`)}
          ${row.error ? null : html`<span>${plural(row.waves.length, "wave")} · ${plural(c.total, "spec")}</span>`}
          ${!wide && row.team ? html`<span data-test="epic-team">team ${row.team}</span>` : null}
          ${!wide && row.owner ? html`<span data-test="epic-owner">owner ${row.owner}</span>` : null}</span></span></div></td>
    ${wide && has.team ? html`<td class="pf-word" data-test="epic-team">${row.team}</td>` : null}
    ${wide && has.owner ? html`<td class="pf-word" data-test="epic-owner">${row.owner}</td>` : null}
    <td>${row.error ? html`<span class="ink-critical" role="alert">This epic could not be read: ${row.error}</span>` : html`<div class="pf-progress">
      <${SegBar} parts=${partsOf(c)} /><span class="note" data-test="epic-progress">${doneOf(c)}${c.blocked ? ` · ${blockedOf(c)} blocked` : ""}${asideOf(c)}</span></div>`}</td>
    <td class="pf-dates"><span data-test="epic-dates">${row.dates ? html`<span class="num">${row.dates.start}</span> <span class="num">to ${row.dates.end}</span>` : row.error || noDates ? "Not read" : "No dates"}</span>
      ${row.target ? html`<span class="sub">epic target ${row.target}</span>` : null}
      ${!wide && row.quarter ? html`<span class="sub" data-test="epic-quarter">${row.quarter}</span>` : null}</td>
    ${wide && has.quarter ? html`<td class="num" data-test="epic-quarter">${row.quarter}</td>` : null}
    <td data-health=${row.health.key} data-test="epic-health"><${Tag} tone=${row.health.tone}>${row.health.label}<//>
      <span class="sub">${row.health.reason}</span></td>
    ${wide ? html`<td class="pf-word" data-test="epic-next"><${NextStep} row=${row} /></td>` : null}</tr>
    ${!wide && (row.error || row.next || row.all_waiting || row.next_unread) ? html`<tr class="pf-then"><td colspan=${span} class="pf-word" data-test="epic-next">
      <span class="note">Next step</span> <${NextStep} row=${row} /></td></tr>` : null}
    ${open && !row.error ? html`<tr class="pf-open"><td colspan=${span}><${Detail} row=${row} noDates=${noDates} /></td></tr>` : null}</tbody>`;
}

function Legend({ rows }) {
  // "not merged" and "not read" only when a bar has them
  const kinds = [...STATES, ...[UNMERGED, UNREAD].filter(([kind]) => rows.some((r) => r.counts?.[kind]))];
  return html`<p class="pf-legend">${kinds.map(([kind, , word]) => html`<span><i class=${"swatch swatch-" + kind} aria-hidden="true"></i>Specs ${word}</span>`)}</p>`;
}

const valuesOf = (rows, field) => [...new Set(rows.map((r) => r[field]).filter(Boolean))].sort();

// The epics under their target quarter, earliest first; those without a target date last.
function byQuarter(rows) {
  const order = (q) => q ? q.split(" ").reverse().join(" ") : "~";
  return valuesOf(rows, "quarter").concat(rows.some((r) => !r.quarter) ? [null] : [])
    .sort((a, b) => order(a).localeCompare(order(b)))
    .map((q) => [q ?? "No target date", rows.filter((r) => (r.quarter ?? null) === q)]);
}

function Epics({ data, tag, setTag }) {
  const [text, setText] = useState("");
  const [health, setHealth] = useState("");
  const [team, setTeam] = useState("");
  const [owner, setOwner] = useState("");
  const [group, setGroup] = useState("");
  const [open, setOpen] = useState([]);
  const wide = useWide();
  const toggle = (id) => setOpen(open.includes(id) ? open.filter((o) => o !== id) : [...open, id]);
  const count = (key) => data.rows.filter((r) => r.health.key === key).length;
  const chips = [["", "All", data.rows.length], ...HEALTH.map(([key, word]) => [key, word, count(key)]).filter(([, , n]) => n)];
  const teams = valuesOf(data.rows, "team"), owners = valuesOf(data.rows, "owner");
  const has = { team: teams.length > 0, owner: owners.length > 0, quarter: data.rows.some((r) => r.quarter) };
  // a choice whose control is gone, or whose value left the rows, filters nothing
  const byTeam = teams.length > 1 && teams.includes(team) ? team : "";
  const byOwner = owners.length > 1 && owners.includes(owner) ? owner : "";
  const grouped = has.quarter && group === "quarter";
  const extra = Object.values(has).filter(Boolean).length;
  const span = wide ? 5 + extra : 4;
  const needle = text.trim().toLowerCase();
  const shown = data.rows.filter((r) => (!health || r.health.key === health) && (!byTeam || r.team === byTeam)
    && (!byOwner || r.owner === byOwner) && (!needle || `#${r.id} ${r.title}`.toLowerCase().includes(needle)));
  const epic = (row) => html`<${Epic} key=${row.id} row=${row} noDates=${data.dates_unread} has=${has} span=${span} wide=${wide}
    open=${open.includes(row.id)} toggle=${() => toggle(row.id)} />`;
  const heads = ["Epic", wide && has.team && "Team", wide && has.owner && "Owner", "Progress", "Dates", wide && has.quarter && "Quarter",
    "Health", wide && "Next step"];
  return html`<${Card} flush data-test="pf-epics">
    <${FilterBar} end=${html`<span class="note" data-test="pf-shown">${shown.length} of ${plural(data.rows.length, "epic")}</span>`}>
      <${SearchField} label="Filter epics by name" value=${text} onInput=${setText} data-test="filter-name" />
      <${Chips} label="Health" options=${chips} value=${health} onPick=${setHealth} data-test="filter-health" />
      ${teams.length > 1 ? html`<${Select} label="Team" value=${byTeam} onPick=${setTeam} options=${teams.map((t) => [t, t])}
        all="All" data-test="filter-team" />` : null}
      ${owners.length > 1 ? html`<${Select} label="Owner" value=${byOwner} onPick=${setOwner} options=${owners.map((o) => [o, o])}
        all="All" data-test="filter-owner" />` : null}
      ${data.tags.length ? html`<${Select} label="Tag" value=${tag} onPick=${setTag} options=${data.tags.map((t) => [t, t])}
        all="All" data-test="filter-tag" />` : null}
      ${has.quarter ? html`<${Segmented} label="Group by" options=${[["", "By rank"], ["quarter", "By quarter"]]} value=${group}
        onPick=${setGroup} data-test="group-by" />` : null}<//>
    ${data.people_unread ? html`<p class="note pf-note" data-test="people-unread">${data.people_unread}</p>` : null}
    ${(byTeam || byOwner) && data.figures.unreadable ? html`<p class="note pf-note" data-test="filter-unreadable">
      An epic that could not be read may be missing from this filter.</p>` : null}
    <table class=${"table pf-table" + (wide ? " pf-wide" : "")}><caption class="sr-only">Open epics</caption>
      <colgroup><col />${wide && has.team ? html`<col class="col-team" />` : null}${wide && has.owner ? html`<col class="col-owner" />` : null}
        <col class="col-progress" /><col class="col-dates" />${wide && has.quarter ? html`<col class="col-quarter" />` : null}
        <col class="col-health" />${wide ? html`<col class="col-next" />` : null}</colgroup>
      <thead><tr>${heads.filter(Boolean).map((h) => html`<th key=${h} scope="col">${h}</th>`)}</tr></thead>
      ${grouped ? byQuarter(shown).map(([name, rows]) => [
        html`<tbody key=${name} data-quarter=${name}><tr class="pf-group"><th scope="colgroup" colspan=${span}>${name} · ${plural(rows.length, "epic")}</th></tr></tbody>`,
        ...rows.map(epic)]) : shown.map(epic)}
    </table>
    ${shown.length ? null : html`<${Empty} text=${tag && data.figures.unreadable ? "No epic that was read matches these filters." : "No epic matches these filters."} />`}
    <${Legend} rows=${data.rows} /><//>`;
}

function PortfolioView({ panel, view, tick }) {
  const [tag, setTag] = useState("");
  const res = useResource(query("portfolio", { tag }), tick);
  const delivered = useResource(query("deliveries", { tag }), tick);
  const data = res.data;
  return html`<div class="stack" data-test="portfolio-view">
    <${PageHead} panel=${panel} view=${view} lead="Every open epic with the state of its specs, its dates and what puts it at risk, and what was delivered lately."
      actions=${html`<a class="btn" href=${route("portfolio", "gantt")}>Open the Gantt</a>`} />
    <${Behind} resources=${[res, delivered]} />
    <${KpiRow} data-test="pf-figures"><${Delivered} res=${delivered} tag=${tag} />
      ${data && (data.rows.length || data.filters.tag) ? html`<${Figures} figures=${data.figures} tag=${data.filters.tag} noDates=${data.dates_unread} />` : null}<//>
    <${ResourceView} resource=${res} isEmpty=${(d) => !d.rows.length && !d.filters.tag} empty=${res.error ? "There was no open epic at the last read that answered." : "No open epic in this store."}>${(d) => html`
      <div class="stack"><${DatesUnread} reason=${d.dates_unread} />
        <${Epics} data=${d} tag=${tag} setTag=${setTag} /><${Source} cli=${d.cli} /></div>`}<//></div>`;
}

export default function PortfolioScreen({ panel, view, tick }) {
  const name = view === "gantt" ? "gantt" : "portfolio";
  return html`<div class="portfolio" data-test="portfolio" data-view=${name}>
    ${name === "gantt" ? html`<${GanttView} panel=${panel} view="gantt" tick=${tick} query=${query} Source=${Source} />`
      : html`<${PortfolioView} panel=${panel} view="" tick=${tick} />`}</div>`;
}
