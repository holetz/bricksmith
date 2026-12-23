// The BI screen: the declared AI/BI dashboards with the freshness of their source tables, and the semantic models with
// their refresh history, each as one table with a side detail. Refreshing a model is the only write; an already-running
// refresh is a warning. State is always a word and a glyph, never colour alone.
import {
  html, useState, useResource, ResourceView, api, ago, plural, PageHead, Card, Split, Table, Tabs, FilterBar, SearchField,
  KpiRow, Kpi, Facts, ErrorState, Behind, atLeast, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/bi.css");

export const ownsHead = true;

const STATE = {
  fresh: ["ok", "✓"], completed: ["ok", "✓"], stale: ["attention", "!"], running: ["running", "↻"],
  failed: ["critical", "✕"], unknown: ["unknown", "?"],
};
const BAR = { completed: "fill-ok", failed: "fill-critical", running: "fill-accent" };
const DOT = { fresh: "dot-ok", stale: "dot-attention" };

function Word({ state, ...rest }) {
  const [tone, glyph] = STATE[state] || STATE.unknown;
  return html`<span class=${"state state-" + tone} ...${rest}><span aria-hidden="true">${glyph}</span> ${state}</span>`;
}

function when(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

// The time a finished refresh took, or "—" while the provider gave no start or no end.
function duration(refresh) {
  const s = refresh ? Math.round((Date.parse(refresh.ended) - Date.parse(refresh.started)) / 1000) : NaN;
  if (Number.isNaN(s) || s < 0) return "—";
  if (s < 60) return `${s}s`;
  return s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

const tableNames = (dashboards, keep) => new Set(dashboards.flatMap((d) => d.tables.filter(keep).map((t) => t.name))).size;

// How many of a dashboard's sources were not read: an unreadable table, or a name that is not a table's.
const unreadOf = (d) => d.tables.filter((t) => t.state === "unknown").length + d.unresolved.length;
// A dashboard with a source not read, or none found, may be stale without the screen knowing.
const incomplete = (d) => unreadOf(d) > 0 || !d.tables.length;
const maybeStale = (dashboards) => dashboards.filter((d) => d.state !== "stale" && incomplete(d)).length;

// A key figure, left out when it could only say "at least none".
const figureOf = (label, value, tone) => (value === null ? null
  : html`<${Kpi} label=${label} value=${value} tone=${value ? tone : undefined} />`);

function staleTables(d) {
  const total = d.tables.length + d.unresolved.length;
  if (!total) return "—";
  const stale = d.tables.filter((t) => t.state === "stale").length;
  const unread = unreadOf(d);
  if (!unread) return `${stale} of ${total}`;
  return stale ? `at least ${stale} of ${total}` : `${unread} of ${total} not read`;
}

// ---- dashboards ------------------------------------------------------------------------------------------------

function DashboardDetail({ item, staleHours }) {
  return html`<${Card} data-test="detail" data-detail=${item.id}>
    <div class="detail-head"><span class="note">AI/BI dashboard</span><h2>${item.name}</h2>
      <code class="note">${item.path}</code></div>
    <${Facts} tiles items=${[
      ["Owner", item.owner || "—"],
      ["Last edited", when(item.updated)],
      ["Source tables", item.tables.length ? atLeast(item.tables.length, item.unresolved.length > 0) : "—"],
      staleHours ? ["Stale after", `${staleHours} h`] : null,
    ]} />
    <div><h3>Reads from</h3>
      ${item.tables.length || item.unresolved.length ? html`<ul class="sources" data-test="tables">
        ${item.tables.map((t) => html`<li key=${t.name} data-test="table" data-name=${t.name} data-state=${t.state}>
          <span class=${"dot " + (DOT[t.state] || "")} aria-hidden="true"></span>
          <code>${t.name}</code><${Word} state=${t.state} data-test="table-state" />
          <span class="note">${t.age_hours == null ? t.reason || "no update time" : `updated ${when(t.updated)}, ${t.age_hours} h ago`}</span></li>`)}
        ${item.unresolved.map((name) => html`<li key=${name} data-test="unresolved"><span class="dot" aria-hidden="true"></span>
          <code>${name}</code><span class="note">not a catalog.schema.table name, freshness not read</span></li>`)}
      </ul>` : html`<p class="note">No source table found in its queries.</p>`}</div><//>`;
}

function Dashboards({ found, query }) {
  const [picked, setPicked] = useState("");
  const text = query.trim().toLowerCase();
  const rows = found.dashboards.filter((d) => !text
    || [d.name, d.path, d.owner, ...d.tables.map((t) => t.name)].join(" ").toLowerCase().includes(text));
  const item = rows.find((d) => d.id === picked) || rows.find((d) => d.state === "stale") || rows[0];
  const columns = [
    { key: "name", label: "Dashboard", className: "col-name", render: (d) => d.name },
    { key: "state", label: "Source data", render: (d) => html`<${Word} state=${d.state} data-test="state" />` },
    { key: "stale", label: "Stale tables", className: "num", render: staleTables },
    { key: "owner", label: "Owner", render: (d) => d.owner || "—" },
  ];
  const partial = found.dashboards.some(incomplete);
  return html`
    ${found.missing.length ? html`<p class="note" data-test="missing">Declared but not found in the workspace: ${found.missing.join(", ")}</p>` : null}
    ${found.dashboards.length ? html`<${KpiRow} data-test="figures">
      <${Kpi} label="Dashboards listed" value=${found.dashboards.length} />
      ${figureOf("Dashboards with stale data", atLeast(found.dashboards.filter((d) => d.state === "stale").length, maybeStale(found.dashboards) > 0), "attention")}
      <${Kpi} label="Source tables read" value=${tableNames(found.dashboards, (t) => t.state !== "unknown")} />
      ${figureOf("Stale source tables", atLeast(tableNames(found.dashboards, (t) => t.state === "stale"), partial))}<//>
    ${partial ? html`<p class="notice" role="status" data-test="unread-tables">Not every source table could be read or named:
      stale figures are floors, and a count of none is left out.</p>` : null}
    <${Split} label="Selected dashboard" detail=${item ? html`<${DashboardDetail} item=${item} staleHours=${found.stale_hours} />` : null}>
      <${Card} flush>
        <${Table} data-test="dashboards" caption="Dashboards" columns=${columns} rows=${rows} rowKey=${(d) => d.id}
          selected=${item && item.id} onPick=${setPicked} empty="No dashboard matches this filter."
          rowProps=${(d) => ({ "data-test": "dashboard", "data-id": d.id, "data-state": d.state })}
          foot="A dashboard is as stale as its stalest source table." />
      <//>
    <//>` : null}`;
}

// ---- semantic models -------------------------------------------------------------------------------------------

// The recent refreshes as small bars, oldest at the left; the words are in the label and the colour repeats them.
function Bars({ history }) {
  if (!history.length) return html`<span class="note">none read</span>`;
  const ordered = [...history].reverse();
  return html`<svg class="bars" role="img" width=${ordered.length * 9} height="18"
    aria-label=${`${plural(ordered.length, "recent refresh", "recent refreshes")}, oldest first: ${ordered.map((h) => h.status).join(", ")}`}>
    ${ordered.map((h, i) => html`<rect key=${i} class=${BAR[h.status] || "fill-neutral"} x=${i * 9} y="0" width="6" height="18" rx="1">
      <title>${h.status}, ${when(h.started)}</title></rect>`)}</svg>`;
}

function Legend() {
  return html`<span class="legend" data-test="legend">Oldest first:
    ${[["fill-ok", "completed"], ["fill-critical", "failed"], ["fill-accent", "running"], ["fill-neutral", "other"]].map(([fill, word]) => html`<span key=${word}>
      <svg width="8" height="10" aria-hidden="true"><rect class=${fill} width="6" height="10" rx="1" /></svg> ${word}</span>`)}</span>`;
}

function ModelDetail({ model }) {
  return html`<${Card} data-test="detail" data-detail=${model.id}>
    <div class="detail-head"><span class="note">Semantic model</span><h2>${model.name}</h2>
      <code class="note">${model.id}</code></div>
    ${model.error ? html`<p class="ink-critical" role="alert" data-test="model-error">${model.error}</p>` : null}
    <div><h3>Newest refreshes, up to 10</h3>
      ${model.history.length ? html`<ul class="history" data-test="history">
        ${model.history.map((h, i) => html`<li key=${i} data-test="refresh-row" data-status=${h.status}>
          <${Word} state=${h.status} /><span>${when(h.started)}</span>
          <span class="note">${duration(h)}${h.kind ? ` · ${h.kind}` : ""}</span>
          ${h.error ? html`<span class="note ink-critical">${h.error}</span>` : null}</li>`)}
      </ul>` : html`<p class="note">No refresh read.</p>`}</div><//>`;
}

function Models({ found, refresh, busy }) {
  const [picked, setPicked] = useState("");
  const rows = found.models;
  const model = rows.find((m) => m.id === picked) || rows.find((m) => m.state === "failed") || rows[0];
  const count = (state) => rows.filter((m) => m.state === state).length;
  // A model whose history read failed may have failed or be refreshing: the two counts are floors, or left out.
  const unread = rows.filter((m) => m.error).length;
  const figure = (label, state, tone) => figureOf(label, atLeast(count(state), unread > 0), tone);
  const columns = [
    { key: "name", label: "Semantic model", className: "col-name", render: (m) => html`${m.name}<span class="sub"><code>${m.id}</code></span>` },
    { key: "state", label: "Latest status", render: (m) => html`<${Word} state=${m.latest} data-test="state" />` },
    { key: "started", label: "Started", render: (m) => (m.history[0] ? html`<span title=${when(m.history[0].started)}>${ago(m.history[0].started) || "—"}</span>` : "—") },
    { key: "took", label: "Duration", className: "num", render: (m) => duration(m.history[0]) },
    { key: "bars", label: "Recent", render: (m) => html`<${Bars} history=${m.history} />` },
    refresh ? { key: "action", label: "Action", render: (m) => html`<button type="button" class="btn btn-small" data-test="refresh-model"
      aria-label=${`Refresh ${m.name} now`} disabled=${busy === m.id} onClick=${() => refresh(m.id)}>Refresh</button>` } : null,
  ].filter(Boolean);
  if (!rows.length) return null;
  return html`<${KpiRow} data-test="figures">
      <${Kpi} label="Semantic models" value=${rows.length} />
      ${figure("Latest refresh failed", "failed", "critical")}
      ${figure("Refreshing now", "running")}<//>
    ${unread ? html`<p class="notice" role="status" data-test="unread">${unread} of ${plural(rows.length, "semantic model")} could not be read: ${unread === rows.length
      ? "no failed or running refresh is counted." : "failed and running refreshes are counted over the others, so a count of none is left out."}</p>` : null}
    <${Split} label="Selected semantic model" detail=${model ? html`<${ModelDetail} model=${model} />` : null}>
      <${Card} flush>
        <${Table} data-test="models" caption="Semantic models" columns=${columns} rows=${rows} rowKey=${(m) => m.id}
          selected=${model && model.id} onPick=${setPicked}
          rowProps=${(m) => ({ "data-test": "model", "data-id": m.id, "data-state": m.state })} foot=${html`<${Legend} />`} />
      <//>
    <//>`;
}

// ---- screen ----------------------------------------------------------------------------------------------------

export default function BI({ panel, view, tick }) {
  const tab = view === "models" ? "models" : "dashboards";
  const base = `/api/panels/${encodeURIComponent(panel.id)}`;
  const catalog = useResource(`${base}/catalog`, tick);
  const semantic = useResource(`${base}/semantic`, tick);
  const portal = useResource("/api/panels", 0); // read once: the mode never changes while the portal runs
  const [query, setQuery] = useState("");
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState("");
  const refresh = async (model) => {
    setBusy(model);
    setNotice(null);
    try {
      const done = await api(`${base}/refresh`, { method: "POST", body: { model } });
      const warning = done.warning ? "warning" : "ok";
      setNotice({ kind: warning, text: done.warning ? `Warning: ${done.warning}.` : "Refresh requested." });
      semantic.reload();
    } catch (error) {
      setNotice({ kind: "error", text: `Not done: ${error.message}` });
    }
    setBusy("");
  };
  // A read-only portal refuses the write, so it offers no button; until the answer arrives none is shown either.
  const writes = Boolean(portal.data && !portal.data.read_only && (panel.writes || []).includes("refresh"));
  const count = (resource, key) => (resource.data && !resource.data.reason ? resource.data[key].length : undefined);
  const declared = semantic.data && !semantic.data.reason;
  // The panel's own summary counts what was not read as not stale and not failed: it is shown only over whole reads.
  const unsure = [
    catalog.data && maybeStale(catalog.data.dashboards) ? "source tables" : "",
    declared && semantic.data.models.some((m) => m.error) ? "refresh histories" : "",
  ].filter(Boolean);
  let lead = "";
  if (catalog.data && semantic.data) lead = unsure.length ? `Some ${unsure.join(" and ")} could not be read.` : undefined;
  // Without the portal's mode no button is offered, and the screen says why.
  const refused = !portal.data && portal.error && (panel.writes || []).includes("refresh");
  return html`<div class="bi stack" data-test="bi">
    <${PageHead} panel=${panel} view=${view} lead=${lead} />
    <${Behind} resources=${[catalog, semantic]} />
    ${tab === "dashboards" ? html`<${FilterBar}>
      <${SearchField} label="Filter by dashboard, owner or table" placeholder="Filter dashboards" value=${query} onInput=${setQuery} data-test="search" />
      ${declared ? html`<a class="btn primary" href="#/bi/models">View model refresh</a>` : null}<//>` : null}
    <${Tabs} label="BI views" current=${tab} tabs=${[
      { id: "dashboards", text: "Dashboards", count: count(catalog, "dashboards"), href: "#/bi" },
      { id: "models", text: "Semantic models", count: count(semantic, "models"), href: "#/bi/models" },
    ]} />
    ${notice ? html`<p class=${"notice" + (notice.kind === "warning" ? "" : " notice-" + notice.kind)}
      role=${notice.kind === "error" ? "alert" : "status"} data-test="notice" data-kind=${notice.kind}>${notice.text}</p>` : null}
    ${tab === "models" && refused ? html`<${ErrorState} error=${portal.error} retry=${portal.reload} />` : null}
    ${tab === "dashboards" ? html`<${ResourceView} resource=${catalog}
        isEmpty=${(d) => d.dashboards.length === 0 && d.missing.length === 0 && !d.reason} empty="No dashboards declared.">
      ${(d) => (d.reason ? html`<${Card}><p class="note" data-test="reason">${d.reason}</p><//>`
        : html`<${Dashboards} found=${d} query=${query} />`)}<//>`
      : html`<${ResourceView} resource=${semantic} isEmpty=${(d) => d.models.length === 0 && !d.reason} empty="No semantic models declared.">
      ${(d) => (d.reason ? html`<${Card}><p class="note" data-test="reason">${d.reason}</p><//>`
        : html`<${Models} found=${d} refresh=${writes ? refresh : null} busy=${busy} />`)}<//>`}
  </div>`;
}
