// The overviews. Stability: key figures, one filter card, the catalog down to the column (or a dense list) and the
// detail of the picked item. Model: the metrics of the chosen version, its families and its open alerts.
import { html, useState, useMemo, useEffect, useRef } from "./lib.js";
import {
  Badge, Block, CutNote, Dot, Facts, Figure, Icon, Kpi, NOT_READ, PageHead, Reading, Segmented, Stale, Table, ok, pending, said, useKeepFocus,
  useResource, useSeries,
} from "./ui.js";
import { ago, atLeast, exact, figure, finite, label, plural, tone, words } from "./format.js";
import { at, besides, latestPeriod, judgedOf, lightOf, rank, redRule, ruleOf, sameSeries, scaleOf, streak, worst, worstBy } from "./readings.js";
import { save, toCsv } from "./charts/core.js";
import { stateOf } from "./queue.js";
import { AllAlerts } from "./all-alerts.js";
import { PeriodsBehind, ResponseTime } from "./figures.js";

// One row per dataset and per model version (the latest monitoring period of each).
export function entities(monitors) {
  const rows = (monitors.stability || []).map((r) => ({
    monitor: "stability", name: r.dataset, status: r.status, period: r.latest_period, open_alerts: r.open_alerts,
    red: r.red, yellow: r.yellow, last_run: r.last_run_at, domain: r.domain, criticality: r.criticality, owner: r.owner,
    gate: r.gate, version: r.version, task: r.task_id, physical: r.physical, upstream: r.upstream,
  }));
  const latest = new Map();
  (monitors.model || []).forEach((r) => {
    const key = r.model + "\u0000" + r.model_version;
    const seen = latest.get(key);
    if (!seen || String(r.monitoring_period) > String(seen.monitoring_period)) latest.set(key, r);
  });
  latest.forEach((r) => rows.push({
    monitor: "model", name: r.model, version: r.model_version, status: r.light, period: r.monitoring_period,
    red: r.red, yellow: r.yellow, errors: r.errors,
  }));
  return rows;
}

const byWorst = (a, b) => rank(b.status) - rank(a.status) || (b.open_alerts || 0) - (a.open_alerts || 0) || String(a.name).localeCompare(String(b.name));
const query = (name) => "?name=" + encodeURIComponent(name);
const STATES = [["", "All"], ["red", "Critical"], ["yellow", "Attention"], ["green", "Up to date"]].map(([value, text]) => ({ value, text }));

// ---- the catalog ---------------------------------------------------------------------------------------------------

// The names `catalog.schema.table` as nested groups; a name with fewer parts sits higher up.
export function catalogOf(rows) {
  const root = { key: "", groups: new Map(), rows: [] };
  rows.forEach((row) => {
    const parts = String(row.name).split(".");
    let node = root;
    parts.slice(0, -1).forEach((part, i) => {
      const key = parts.slice(0, i + 1).join(".");
      if (!node.groups.has(part)) node.groups.set(part, { key, name: part, groups: new Map(), rows: [] });
      node = node.groups.get(part);
    });
    node.rows.push({ ...row, base: parts[parts.length - 1] });
  });
  return root;
}
const rowsIn = (node) => [...node.rows, ...[...node.groups.values()].flatMap(rowsIn)];
const groupsIn = (node) => [...node.groups.values()].flatMap((g) => [g, ...groupsIn(g)]);
const worstOf = (rows) => rows.reduce((best, r) => (rank(r.status) > rank(best) ? r.status : best), rows.length ? rows[0].status : "");

const countText = (rows) => {
  const n = (color) => rows.filter((r) => tone(r.status) === color).length;
  return [n("red") ? n("red") + " crit." : "", n("yellow") ? n("yellow") + " att." : "", plural(rows.length, "table")].filter(Boolean).join(" · ");
};

function Node({ depth, on, open, toggle, icon, name, code, group, status, why, full, pick, testid, title }) {
  const kind = tone(status);
  return html`<li><div class=${`node depth-${depth}` + (on ? " on" : "")}>
    ${toggle ? html`<button type="button" class="caret" aria-expanded=${open} aria-label=${(open ? "Close " : "Open ") + title} onClick=${toggle}>
      ${open ? "▾" : "▸"}</button>` : html`<span class="leaf"></span>`}
    <button type="button" class="face" onClick=${pick} aria-pressed=${on} data-test=${testid} data-status=${status} title=${title}>
      <${Icon} name=${icon} />
      <span class=${group ? "name group" : "name"}>${code ? html`<code>${name}</code>` : name}</span><${Dot} value=${status} />
      <span class=${"why " + (kind === "green" || !kind ? "quiet" : kind)} title=${full}>${why}</span></button></div></li>`;
}

function Tree({ rows, picked, columns, opened, setOpened, pickRow, pickColumn }) {
  const flip = (key) => { const next = new Set(opened); if (next.has(key)) next.delete(key); else next.add(key); setOpened(next); };
  const draw = (node, depth) => [
    ...[...node.groups.values()].sort((a, b) => rank(worstOf(rowsIn(b))) - rank(worstOf(rowsIn(a))) || a.name.localeCompare(b.name)).flatMap((g) => {
      const inside = rowsIn(g);
      const open = opened.has(g.key);
      return [html`<${Node} key=${"g" + g.key} depth=${depth} open=${open} toggle=${() => flip(g.key)} pick=${() => flip(g.key)} icon=${depth ? "schema" : "catalog"}
        name=${g.name} group=${true} status=${worstOf(inside)} why=${countText(inside)} title=${g.key} />`, ...(open ? draw(g, depth + 1) : [])];
    }),
    ...[...node.rows].sort(byWorst).flatMap((row) => {
      const mine = picked.name === row.name;
      const open = mine && opened.has("columns");
      return [html`<${Node} key=${"t" + row.name} depth=${depth} open=${open} icon="table" name=${row.base} title=${row.name} status=${row.status}
          on=${mine && !picked.column} testid="status-card" pick=${() => pickRow(row)}
          toggle=${() => { if (mine) flip("columns"); else pickRow(row); }}
          why=${Number(row.open_alerts) ? plural(row.open_alerts, "alert") : words(row.status || "no_rule")} />`,
        ...(open ? columns.map(({ key, point }) => html`<${Node} key=${"c" + key} depth=${depth + 1} icon="column" name=${key || "(table)"} code=${true}
          title=${row.name + "." + (key || "(table)")} status=${lightOf(point)} on=${picked.column === key && picked.isColumn} testid="column-node"
          why=${`${point.metric} ${figure(point.value, besides(point))}`} full=${exact(point.value, besides(point))} pick=${() => pickColumn(key)} />`) : [])];
    }),
  ];
  return html`<ul class="tree" data-test="catalog">${draw(catalogOf(rows), 0)}</ul>`;
}

// ---- the side detail -----------------------------------------------------------------------------------------------

// The last periods of one series as bars, with the red limit dashed; a period with no value has no bar.
export function MiniBars({ series, count = 6 }) {
  const shown = series.slice(-count);
  const values = shown.map((p) => (finite(p.value) ? Number(p.value) : null));
  const last = shown[shown.length - 1];
  const limit = finite(last.red_limit) ? Number(last.red_limit) : null;
  const top = Math.max(...values.map(Math.abs), Math.abs(limit || 0)) * 1.1 || 1;
  const width = 440 / shown.length;
  return html`<div><svg class="figure" viewBox="0 0 440 64" height="64" preserveAspectRatio="none" role="img"
      aria-label=${shown.map((p, i) => `${p.period ?? p.monitoring_period}: ${values[i] === null ? "no data" : figure(values[i], besides(p))}`).join(", ")}>
    ${shown.map((p, i) => { if (values[i] === null) return null;
      const h = Math.max(3, (Math.abs(values[i]) / top) * 60);
      return html`<rect class=${tone(lightOf(p)) || "none"} x=${i * width + 3} y=${61 - h} width=${width - 6} height=${h} rx="2" />`; })}
    <line class="base" x1="0" x2="440" y1="62" y2="62" />
    ${limit === null ? null : html`<line class="limit" x1="0" x2="440" y1=${61 - (Math.abs(limit) / top) * 60} y2=${61 - (Math.abs(limit) / top) * 60} />`}
    </svg><p class="ends"><span>${shown[0].period ?? shown[0].monitoring_period}</span>
      <span>${limit === null ? "no red limit" : html`<span title=${exact(limit, besides(last))}>dashed: red limit ${figure(limit, besides(last))}</span>`}</span><span>${last.period ?? last.monitoring_period}</span></p></div>`;
}

function Inspect({ row, column, isColumn, series, alerts, nav, pickColumn }) {
  const points = series.data || [];
  const period = latestPeriod(points) || row.period;
  const latest = at(points, period);
  const inScope = isColumn ? latest.filter((p) => (p.column || "") === column) : latest;
  const lead = worst(inScope);
  const readings = isColumn ? worstBy(inScope, "metric").sort((a, b) => (b.point === lead) - (a.point === lead)) : [];
  const mine = (alerts.data || []).filter((a) => !isColumn || (a.column || "") === column);
  const name = isColumn ? column || "(table)" : row.name.split(".").pop();
  // Every block has a key: the ones that come with the answers must not rebuild the buttons below them, which would drop
  // the focus or the click a person already has there.
  return html`<aside class="split-side inspect" aria-label="Detail"><section class="card" data-test="inspect">
    <div class="tight" key="head"><div class="tags"><span class="tag kind dark">${isColumn ? "Column" : "Dataset"}</span>
        ${isColumn && !points.length ? null : html`<${Badge} value=${isColumn ? (lead ? lightOf(lead) || "no_rule" : "no_data") : row.status || "no_rule"} />`}</div>
      <h3>${name}</h3><p class="path">${isColumn ? `${row.name}.${name}` : row.name}</p></div>
    ${isColumn ? null : html`<${Facts} key="facts" items=${[["Period", row.period], ["Gate", row.gate && words(row.gate)], ["Domain", row.domain],
      ["Criticality", row.criticality && words(row.criticality)], ["Owner", row.owner], ["Last run", ago(row.last_run)]]} />`}
    <${Stale} key="stale" resource=${series} />
    ${pending(series) || (latest.length ? html`<div key="readings">
      <h4>${isColumn ? "Readings" : "Worst columns"} in period ${period}</h4>
      ${isColumn ? readings.map(({ key, point }) => html`<div class="reading"><code>${key}</code><span><${Reading} point=${point} /></span>
          <span class="subtle" title=${redRule(point, String)}>${redRule(point)}</span></div>`)
        : worstBy(latest, "column").slice(0, 4).map(({ key, point }) => html`<div class="reading"><button type="button" class="btn link" onClick=${() => pickColumn(key)}>
          <code>${key || "(table)"}</code></button><span><${Reading} point=${point} /></span><span class="subtle">${point.metric}</span></div>`)}</div>` : null)}
    ${lead ? html`<div class="tight" key="bars"><h4>${label(lead.metric)}${isColumn || !lead.column ? "" : ` of ${lead.column}`}, last ${Math.min(6, sameSeries(points, lead).length)} periods</h4>
      <${MiniBars} series=${sameSeries(points, lead)} /></div>` : null}
    ${series.cut ? html`<${CutNote} key="cut" cut=${series.cut} />` : null}
    <div class="tight" key="alerts"><h4>Open alerts · ${said(alerts, mine.length)}</h4>${pending(alerts)}<${Stale} resource=${alerts} />
      ${mine.slice(0, 3).map((a) => html`<div class="alert-line"><${Badge} value=${a.severity || "open"} square=${true} /><span>${a.message}</span></div>`)}
      ${mine.length > 3 ? html`<p class="subtle">and ${mine.length - 3} more in the queue</p>` : ok(alerts) && !mine.length ? html`<p class="subtle">None.</p>` : null}</div>
    <div class="foot" key="foot"><a class="btn primary" href=${nav.href(row.name)} data-test="open-detail">Open dataset</a>
      <a class="btn" href=${nav.href(row.name, "alerts")}>Triage alerts</a></div>
  </section></aside>`;
}

// ---- stability -----------------------------------------------------------------------------------------------------

const LIST = ["name", "status", "period", "open_alerts", "red", "yellow", "domain", "criticality", "owner", "last_run"];

function StabilityOverview({ rows, nav, tick, tabs }) {
  useKeepFocus();
  const [filter, setFilter] = useState({ status: "", domain: "", criticality: "", owner: "" });
  const [view, setView] = useState("catalog");
  const sorted = useMemo(() => [...rows].sort(byWorst), [rows]);
  const shown = useMemo(() => sorted.filter((r) => (!filter.status || tone(r.status) === filter.status)
    && ["domain", "criticality", "owner"].every((k) => !filter[k] || r[k] === filter[k])), [sorted, filter]);
  const problems = () => new Set(["columns", ...groupsIn(catalogOf(rows)).filter((g) => rank(worstOf(rowsIn(g))) > 1).map((g) => g.key)]);
  const [opened, setOpened] = useState(problems);
  const [picked, setPicked] = useState({ name: "", column: "", isColumn: false });
  // The row on screen stays there when a refresh changes the order, whether a person picked it or it was the first.
  const held = useRef("");
  const row = shown.find((r) => r.name === picked.name) || shown.find((r) => r.name === held.current) || shown[0];
  held.current = row ? row.name : "";
  const name = row ? row.name : "";
  const series = useSeries(name && view === "catalog" ? "/api/stability/series" + query(name) : "", tick);
  const alerts = useResource(name && view === "catalog" ? "/api/stability/alerts" + query(name) : "", tick, (r) => r.alerts);
  const columns = useMemo(() => { const points = series.data || []; return worstBy(at(points, latestPeriod(points)), "column"); }, [series.data]);
  const current = { ...picked, name, ...(picked.name === name ? {} : { column: "", isColumn: false }) };
  const pickRow = (r) => { setPicked({ name: r.name, column: "", isColumn: false }); setOpened(new Set([...opened, "columns"])); };
  const pickColumn = (column) => { setPicked({ name, column, isColumn: true }); setOpened(new Set([...opened, "columns"])); };

  const has = (k) => rows.some((r) => r[k] !== undefined && r[k] !== null && r[k] !== "");
  const list = LIST.filter((k) => ["name", "status", "period"].includes(k) || has(k));
  const count = (color) => rows.filter((r) => tone(r.status) === color).length;
  const open = rows.reduce((n, r) => n + Number(r.open_alerts || 0), 0);
  const uncounted = rows.some((r) => !finite(r.open_alerts));
  const waiting = [...rows].sort((a, b) => (b.open_alerts || 0) - (a.open_alerts || 0))[0];
  const newest = rows.reduce((last, r) => (String(r.last_run || "") > last ? String(r.last_run) : last), "");
  const [copied, setCopied] = useState(false);
  const copy = async () => { try { await navigator.clipboard.writeText(nav.cli); setCopied(true); } catch { setCopied(false); } };
  const pick = (key, all) => (has(key) ? html`<label class="field"><span>${label(key)}</span><select value=${filter[key]} data-test=${"overview-" + key}
    onChange=${(e) => setFilter({ ...filter, [key]: e.target.value })}><option value="">${all}</option>
    ${[...new Set(rows.map((r) => r[key]).filter(Boolean))].sort().map((v) => html`<option value=${v}>${v}</option>`)}</select></label>` : null);

  return html`<${PageHead} crumbs=${nav.crumbs} title=${nav.title}
      lead="Each dataset compared, period by period, with the base it was validated against. Go from the catalog down to the column to find where the problem is."
      actions=${html`<button type="button" class="btn" data-test="overview-csv" onClick=${() => save("stability.csv", "text/csv", toCsv(list, shown))}>Export CSV</button>
        ${nav.cli ? html`<button type="button" class="btn" onClick=${copy}>${copied ? "Copied" : "Copy command"}</button>` : null}
        ${open ? html`<a class="btn primary" href=${nav.href(waiting.name, "alerts")} title=${waiting.name}
          aria-label=${`Triage ${plural(waiting.open_alerts, "alert")} in ${waiting.name}`} data-test="triage-worst"><span>Triage ${plural(waiting.open_alerts, "alert")} in ${String(waiting.name).split(".").pop()}</span></a>` : null}`} />${tabs}
    <div class="kpi-row" data-test="figures">
      <${Kpi} label="Datasets monitored" value=${rows.length} /><${Kpi} label="Critical" value=${count("red")} tone=${count("red") ? "red" : ""} />
      <${Kpi} label="Attention" value=${count("yellow")} tone=${count("yellow") ? "yellow" : ""} /><${Kpi} label="Up to date" value=${count("green")} />
      <${Kpi} label="Open alerts" value=${atLeast(open, uncounted)} />
      <${ResponseTime} kind="stability" tick=${tick} /><${PeriodsBehind} tick=${tick} /><${Kpi} label="Last run" value=${ago(newest) || "—"} /></div>
    <div class="filter-card filters">
      <${Segmented} label="View" value=${view} onChange=${setView} options=${[{ value: "catalog", text: "Catalog", testid: "overview-catalog" }, { value: "list", text: "List", testid: "overview-list" }]} />
      <span class="rule" aria-hidden="true"></span>
      <${Segmented} chips=${true} label="State" value=${filter.status} testid="state-filter" onChange=${(status) => setFilter({ ...filter, status })} options=${STATES} />
      ${has("domain") || has("criticality") || has("owner") ? html`<span class="rule" aria-hidden="true"></span>` : null}
      ${pick("domain", "All")}${pick("criticality", "All")}${pick("owner", "All")}
      <span class="subtle end">${plural(shown.length, "dataset")} of ${rows.length}</span></div>
    ${!rows.length ? html`<div class="card empty" data-test="entities">No dataset is monitored yet.</div>`
      : view === "list" ? html`<section class="card card-flush"><${Table} columns=${list} rows=${shown} sortable=${true} testid="entities"
          cells=${{ name: (r) => html`<a href=${nav.href(r.name)}>${r.name}</a>` }} onPick=${(r) => { location.hash = nav.href(r.name); }}
          empty="No dataset is in this state." /></section>`
      : html`<div class="split"><div class="split-main"><section class="card card-flush">
          <header><h2>Catalog</h2><span class="note">catalog › schema › table › column</span>
            <span class="tags"><button type="button" class="btn small quiet" onClick=${() => setOpened(problems())}>Open only where there is a problem</button>
              <button type="button" class="btn small quiet" onClick=${() => setOpened(new Set())}>Collapse all</button></span></header>
          ${shown.length ? html`<${Tree} rows=${shown} picked=${current} columns=${columns} opened=${opened} setOpened=${setOpened} pickRow=${pickRow} pickColumn=${pickColumn} />`
            : html`<p class="empty">No dataset is in this state.</p>`}
          <div class="card-foot">${["red", "yellow", "green"].map((c) => html`<span class="key"><span class=${"dot " + c}></span>${words(c)}</span>`)}
            <span>A catalog or schema takes the worst light of its tables.</span></div></section></div>
        ${row ? html`<${Inspect} row=${row} column=${current.column} isColumn=${current.isColumn} series=${series} alerts=${alerts} nav=${nav} pickColumn=${pickColumn} />` : null}</div>`}`;
}

// ---- models --------------------------------------------------------------------------------------------------------

// A metric's value on the scale of its limits, with the measured one under it; the measured one alone when the judged value
// was not stored.
function Judged({ point }) {
  const scale = scaleOf(point);
  const judged = judgedOf(point);
  const raw = html`<span title=${exact(point.value)}>${figure(point.value)}</span>`;
  if (!scale) return html`<td class="num"><${Figure} point=${point} /></td>`;
  if (!judged) return html`<td class="num">${raw}${finite(point.value) ? html`<span class="sub">as measured</span>` : null}</td>`;
  return html`<td class="num"><${Figure} point=${judged} /><span class="sub">${scale} · measured ${raw}</span></td>`;
}

// The limits of a metric; without the value they judged, they name their own scale.
function Rule({ point }) {
  const judged = judgedOf(point);
  return html`<td class="muted" title=${ruleOf(point, String)}>${ruleOf(judged || point)}${judged ? null
    : html`<span class="sub">in ${scaleOf(point)}; the judged value was not stored</span>`}</td>`;
}

function ModelOverview({ rows, nav, tick, tabs }) {
  useKeepFocus();
  const sorted = useMemo(() => [...rows].sort((a, b) => byWorst(a, b) || String(b.version).localeCompare(String(a.version), undefined, { numeric: true })), [rows]);
  const [chosen, setChosen] = useState("");
  const [family, setFamily] = useState("");
  const id = (r) => r.name + "\u0000" + r.version;
  const held = useRef("");
  const row = sorted.find((r) => id(r) === chosen) || sorted.find((r) => id(r) === held.current) || sorted[0];
  held.current = row ? id(row) : "";
  const name = row ? row.name : "";
  const series = useSeries(name ? "/api/model/series" + query(name) : "", tick);
  const alerts = useResource(name ? "/api/model/alerts" + query(name) : "", tick, (r) => r.alerts);
  useEffect(() => { setFamily(""); }, [row && id(row)]);
  if (!row) return html`<${PageHead} crumbs=${nav.crumbs} title=${nav.title} />${tabs}<div class="card empty" data-test="entities">No model is monitored yet.</div>`;
  const points = (series.data || []).filter((p) => String(p.model_version ?? "") === String(row.version));
  const latest = at(points, latestPeriod(points));
  const key = (p) => [p.metric, p.column || "", p.segment || ""].join("\u0000");
  const overall = latest.filter((p) => !p.segment);
  const metrics = (overall.length ? overall : latest).sort((a, b) => rank(lightOf(b)) - rank(lightOf(a)) || key(a).localeCompare(key(b)));
  const families = worstBy(metrics.filter((p) => p.family), "family").sort((a, b) => a.key.localeCompare(b.key));
  const shown = metrics.filter((p) => !family || p.family === family);
  const ofVersion = (a) => String(a.model_version ?? String(a.alert_id || "").split("|")[1] ?? "") === String(row.version);
  const mine = (alerts.data || []).filter(ofVersion);
  const title = `${row.name} v${row.version}`;
  const floor = Boolean(series.cut && series.cut.partial); // a part of the period was read: every count of it is a floor
  const inRow = (p) => { const run = streak(sameSeries(points, p), series.cut); return run.judged ? atLeast(run.n, run.open) : "—"; };
  return html`<${PageHead} crumbs=${nav.crumbs} title=${nav.title}
      lead="Each model version judged against its own references, with control limits, a light per metric and persistence before an alert opens."
      actions=${html`<a class="btn" href=${nav.href(name, "replay")}>Preview a run</a><a class="btn primary" href=${nav.href(name)} data-test="open-detail">Open the model</a>`} />${tabs}
    <div class="chips large" role="group" aria-label="Model version">${sorted.map((r) => html`<button type="button" data-test="status-card" data-status=${r.status}
      aria-pressed=${id(r) === id(row)} onClick=${() => setChosen(id(r))}><${Dot} value=${r.status} />${r.name} v${r.version}</button>`)}</div>
    <div class="kpi-row" data-test="figures">
      <${Kpi} label="Metrics judged" value=${said(series, atLeast(metrics.filter((p) => rank(lightOf(p)) > 0).length, floor))} unit=${"in " + title} /><${Kpi} label="Latest period" value=${row.period || "—"} />
      <${Kpi} label="Open alerts" value=${said(alerts, mine.length)} unit=${title} /><${Kpi} label="Metrics without a rule"
        value=${said(series, atLeast(metrics.filter((p) => ruleOf(p) === "no rule").length, floor))} unit="read only" /><${ResponseTime} kind="model" tick=${tick} /></div>
    ${families.length ? html`<div class="families" data-test="families">${families.map(({ key: f, point }) => html`<button type="button" class="family" aria-pressed=${family === f}
      onClick=${() => setFamily(family === f ? "" : f)}><span>${label(f)}<${Dot} value=${lightOf(point)} /></span>
      <span class="subtle">${floor ? "at least " : ""}${plural(metrics.filter((p) => p.family === f).length, "metric")}</span></button>`)}</div>` : null}
    <div class="split"><div class="split-main"><${Block} flush=${true} title=${"Metrics of " + title} note=${family ? "family " + label(family) : "every metric of the latest period"} resource=${series}>
        ${series.cut ? html`<div class="card-foot"><${CutNote} cut=${series.cut} /></div>` : null}
        <div class="table-wrap"><table data-test="metrics"><thead><tr><th>Metric</th><th>Value</th><th>Light</th><th title="Judged periods in a row that were not green">In a row</th><th>Rule</th></tr></thead>
          <tbody>${shown.map((p) => html`<tr key=${key(p)}><td><code><strong>${p.metric}</strong></code><span class="sub">${[p.family && label(p.family), p.column, p.segment].filter(Boolean).join(" · ") || "whole model"}</span></td>
            <${Judged} point=${p} /><td><${Badge} value=${lightOf(p) || "no_rule"} text=${label(lightOf(p) || "no_rule")} /></td><td class="num">${inRow(p)}</td>
            <${Rule} point=${p} /></tr>`)}</tbody></table></div>
        ${shown.length ? null : html`<p class="empty">${series.cut ? `No reading of this version since ${series.cut.since}, where the series read starts.` : "No metric was read for this version."}</p>`}
        <div class="card-foot">An alert opens after the project's persistence of yellow or red periods, and closes by itself after enough green ones.</div></${Block}></div>
      <aside class="split-side" aria-label="Open alerts"><${Block} title="Open alerts" resource=${alerts} testid="model-alerts"><div class="tight">
        ${mine.map((a) => html`<div class=${"waiting " + tone(a.severity)}><p><strong>${a.metric || String(a.alert_id).split("|")[2]} · ${words(a.severity)}.</strong> ${a.message}</p>
          <div class="tags"><a class="btn small" href=${nav.href(name, "alerts")}>Triage</a><a class="btn small strong" href=${nav.href(name)}>See the series</a>
            ${stateOf(a) && stateOf(a) !== "open" ? html`<span>${words(stateOf(a))}</span>` : null}</div></div>`)}
        ${mine.length || !ok(alerts) ? null : html`<p class="subtle">No open alert in this version.</p>`}
        <p class="subtle">A decision is a signed row. It changes nothing by itself: the next run applies it.</p></div></${Block}></aside></div>`;
}

// ---- the tabs ------------------------------------------------------------------------------------------------------

// The overview and the queue are two pages of one address each. The tab a person pressed keeps the focus when its page
// replaces the other one.
let pressed = false;
function Tabs({ tab, nav, count }) {
  const current = useRef(null);
  useEffect(() => { if (pressed && current.current) current.current.focus({ preventScroll: true }); pressed = false; }, []);
  const go = (next) => { pressed = next !== tab; location.hash = nav.href("", next); };
  return html`<div class="tabs" role="tablist">${[["", "Overview"], ["alerts", "Alerts" + count]].map(([id, text]) => html`<button type="button" role="tab" class="tab"
    id=${"tab-" + (id || "overview")} ref=${id === tab ? current : null} aria-selected=${id === tab} onClick=${() => go(id)}>${text}</button>`)}</div>`;
}

export function Overview({ kind, resource, nav, tick, tab, theme, policy, policyError, onError }) {
  const queued = tab === "alerts";
  const rows = useMemo(() => (resource.data ? entities(resource.data.monitors).filter((r) => r.monitor === kind) : []), [resource.data, kind]);
  const queue = useResource(queued ? `/api/${kind}/alerts` : "", tick, (r) => r.alerts);
  // The queue counts itself while it is open; before that the status rows do, on the monitor whose rows have the count.
  const open = rows.reduce((n, r) => n + Number(r.open_alerts || 0), 0);
  const counted = queued ? said(queue, (queue.data || []).length) : kind === "model" || pending(resource) && !resource.error ? ""
    : resource.error ? NOT_READ : atLeast(open, rows.some((r) => !finite(r.open_alerts)));
  const tabs = html`<${Tabs} tab=${queued ? "alerts" : ""} nav=${nav} count=${counted === "" || counted === "…" ? "" : ` (${counted})`} />`;
  if (queued) {
    return html`<div class="stack" data-test="overview" key="alerts"><${PageHead} crumbs=${nav.crumbs} title=${nav.title}
        lead=${`The open alerts of every ${kind === "model" ? "model" : "dataset"} in one queue. A decision on several of them writes one signed row per alert.`} />${tabs}
      <${AllAlerts} kind=${kind} queue=${queue} nav=${nav} tick=${tick} theme=${theme} policy=${policy} policyError=${policyError} onError=${onError}
        onDecided=${resource.reload} /></div>`;
  }
  // No tabs while the overview loads: its content would replace them under a person's hand. A failed one keeps the way to the queue.
  const wait = pending(resource);
  const View = kind === "model" ? ModelOverview : StabilityOverview;
  return html`<div class="stack" data-test="overview" key="overview">${wait ? html`<${PageHead} crumbs=${nav.crumbs} title=${nav.title} />${resource.error ? tabs : null}<div class="card">${wait}</div>`
    : html`<${Stale} resource=${resource} /><${View} rows=${rows} nav=${nav} tick=${tick} tabs=${tabs} />`}</div>`;
}
