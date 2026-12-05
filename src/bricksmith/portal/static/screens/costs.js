// The "costs" screen: DBU spend and list-price money of the project's jobs, top consumers, wasted runs and the budget.
// Every state is written as a word with a symbol; colour only repeats it. Money is list price, never an invoice.
import { html, useResource, ResourceView, useState, useRef, useEffect } from "/static/js/kit.js";

const BUDGET = {
  none: ["unknown", "?", "no budget declared"], ok: ["ok", "✓", "within budget"],
  forecast: ["attention", "!", "forecast over budget"], over: ["critical", "✕", "over budget"],
};
const WINDOWS = [[7, "7 days"], [30, "30 days"], [92, "92 days"]];

// The screen's stylesheet, linked once (the portal's content security policy allows no inline style).
function linkStyle() {
  if (document.getElementById("costs-screen-css")) return;
  const link = document.createElement("link");
  link.id = "costs-screen-css";
  link.rel = "stylesheet";
  link.href = "/static/screens/costs.css";
  document.head.appendChild(link);
}

const number = (v, digits = 1) => Number(v || 0).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const money = (v, currency) => (currency ? `${number(v, 2)} ${currency}` : "no list price");
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || undefined;

export function BudgetState({ state }) {
  const [tone, symbol, word] = BUDGET[state] || BUDGET.none;
  return html`<span class=${"state state-" + tone} data-budget-state=${state}><span aria-hidden="true">${symbol}</span> ${word}</span>`;
}

// One ECharts chart over `option(data)`; a missing library leaves the text table, which carries the same numbers.
function Chart({ option, label, test }) {
  const host = useRef(null);
  const chart = useRef(null);
  useEffect(() => {
    if (!host.current || !window.echarts) return undefined;
    chart.current = window.echarts.init(host.current, null, { renderer: "canvas" });
    const observer = new ResizeObserver(() => chart.current && chart.current.resize());
    observer.observe(host.current);
    return () => { observer.disconnect(); chart.current.dispose(); chart.current = null; };
  }, []);
  useEffect(() => { if (chart.current) chart.current.setOption(option, true); }, [option]);
  if (!window.echarts) return html`<p class="note" data-test="no-chart">The chart library did not load; the table has the same numbers.</p>`;
  return html`<div ref=${host} class="chart" data-test=${test} role="img" aria-label=${label}></div>`;
}

function dailyOption(data) {
  const money_ = Boolean(data.currency);
  return {
    animation: false, textStyle: { fontFamily: css("--font") },
    grid: { left: 56, right: 16, top: 24, bottom: 32 },
    tooltip: { trigger: "axis" },
    xAxis: { type: "category", data: data.daily.map((d) => d.day), axisLabel: { color: css("--muted") } },
    yAxis: { type: "value", name: money_ ? data.currency : "DBU", axisLabel: { color: css("--muted") },
      splitLine: { lineStyle: { color: css("--border") } } },
    series: [{ name: money_ ? "List-price cost" : "DBU", type: "bar", itemStyle: { color: css("--muted") },
      data: data.daily.map((d) => (money_ ? d.cost : d.dbus)) }],
  };
}

function burnOption(data, which) {
  const series = data.budget.burn[which];
  const unit = which === "cost" ? data.currency : "DBU";
  return {
    animation: false, textStyle: { fontFamily: css("--font") },
    grid: { left: 64, right: 16, top: 36, bottom: 32 },
    legend: { data: ["Remaining", "Forecast"], top: 4, textStyle: { color: css("--text") } },
    tooltip: { trigger: "axis" },
    xAxis: { type: "category", data: series.map((p) => p.day.slice(8)), name: "day of month", nameLocation: "middle", nameGap: 22 },
    yAxis: { type: "value", name: unit, axisLabel: { color: css("--muted") }, splitLine: { lineStyle: { color: css("--border") } } },
    series: [
      { name: "Remaining", type: "line", data: series.map((p) => p.actual), itemStyle: { color: css("--text") } },
      { name: "Forecast", type: "line", data: series.map((p) => p.projected),
        lineStyle: { type: "dashed" }, itemStyle: { color: css("--muted") } },
    ],
  };
}

function Kpis({ data }) {
  const t = data.totals;
  return html`<dl class="kpis" data-test="kpis">
    <div><dt>DBU</dt><dd data-test="kpi-dbus">${number(t.dbus)}</dd></div>
    <div><dt>Cost at list price</dt><dd data-test="kpi-cost">${money(t.cost, data.currency)}</dd></div>
    <div><dt>Failed runs</dt><dd data-test="kpi-failed">${t.failed_runs}</dd></div>
    <div><dt>Wasted by failed runs</dt><dd data-test="kpi-wasted">${money(t.wasted_cost, data.currency)}</dd>
      <dd class="note">${number(t.wasted_dbus)} DBU · ${number(t.wasted_percent)}% of the cost</dd></div>
  </dl>`;
}

function Notes({ data }) {
  const others = Object.entries(data.other_currencies || {});
  return html`<div>
    ${!data.priced ? html`<p class="note" data-test="unpriced">${number(data.unpriced_dbus)} DBU have no list price and are not in the money figures.</p>` : null}
    ${others.length ? html`<p class="note" data-test="other-currencies">Also priced in ${others.map(([c, v]) => money(v, c)).join(", ")}; never added to ${data.currency}.</p>` : null}
    <p class="note">Money is the list price of each DBU, not an invoice. Billing lags a run by hours, so recent figures can still grow.</p>
  </div>`;
}

function DailyTable({ data }) {
  return html`<details><summary>Daily figures as a table</summary>
    <table data-test="daily-table"><thead><tr><th>Day</th><th class="num">DBU</th><th class="num">Cost</th></tr></thead>
      <tbody>${data.daily.map((d) => html`<tr><td>${d.day}</td><td class="num">${number(d.dbus)}</td><td class="num">${money(d.cost, data.currency)}</td></tr>`)}</tbody></table></details>`;
}

function TopConsumers({ data }) {
  if (!data.by_job.length) return html`<p class="note" data-test="no-jobs">No usage found for the project's jobs in this window.</p>`;
  return html`<table data-test="top-jobs"><thead><tr><th>Job</th><th class="num">DBU</th><th class="num">Cost</th><th class="num">Share</th><th class="num">Wasted</th></tr></thead>
    <tbody>${data.by_job.map((j) => html`<tr data-job=${j.job_id}>
      <td><strong>${j.name}</strong><div class="note">${j.job_id}</div></td>
      <td class="num">${number(j.dbus)}</td><td class="num">${money(j.cost, data.currency)}</td>
      <td class="num">${number(j.share_percent)}%</td><td class="num">${money(j.wasted_cost, data.currency)}</td>
    </tr>`)}</tbody></table>`;
}

function Wasted({ data }) {
  if (!data.wasted.length) return html`<p class="note" data-test="no-wasted">No failed run in this window.</p>`;
  return html`<table data-test="wasted"><thead><tr><th>Job</th><th>Run</th><th>Started</th><th>Result</th><th class="num">DBU</th><th class="num">Cost</th></tr></thead>
    <tbody>${data.wasted.map((w) => html`<tr data-run=${w.run_id}>
      <td>${w.job_name}</td><td>${w.run_id}</td><td>${w.started}</td><td><span class="state state-critical"><span aria-hidden="true">✕</span> ${w.result.toLowerCase()}</span></td>
      <td class="num">${number(w.dbus)}</td><td class="num">${money(w.cost, data.currency)}</td>
    </tr>`)}</tbody></table>`;
}

function Budget({ data }) {
  const b = data.budget;
  const limits = Object.entries(b.limits || {});
  return html`<div data-test="budget">
    <p><${BudgetState} state=${b.state} /></p>
    ${b.alerts.map((a) => html`<p class="alert" role="alert" data-test="budget-alert">${a}</p>`)}
    ${!limits.length ? html`<p class="note" data-test="no-budget">Declare max_monthly_dbus or max_monthly_cost under [ops.budgets] in bricksmith.toml to get a burn-down and an alert.</p>` : html`
      <table data-test="budget-table"><thead><tr><th>Limit</th><th class="num">Budget</th><th class="num">Month to date</th><th class="num">Forecast</th><th class="num">Used</th><th>State</th></tr></thead>
        <tbody>${limits.map(([name, l]) => html`<tr data-limit=${name}>
          <td>${name === "dbus" ? "DBU" : `Money (${data.currency || "list price"})`}</td>
          <td class="num">${number(l.limit)}</td><td class="num">${number(l.month_to_date)}</td>
          <td class="num">${number(l.forecast)}</td><td class="num">${number(l.used_percent)}%</td>
          <td><${BudgetState} state=${l.state} /></td></tr>`)}</tbody></table>
      <p class="note">${b.month}: day ${b.elapsed_days} of ${b.days_in_month}. The forecast is month to date divided by the elapsed days, times the days in the month.</p>
      ${limits.map(([name]) => html`<${Chart} key=${name} option=${burnOption(data, name)} test=${"burn-" + name}
        label=${`Burn-down of the ${name === "dbus" ? "DBU" : "money"} budget: remaining per day and forecast to month end.`} />`)}`}
  </div>`;
}

function Reads({ data }) {
  const r = data.portal_reads;
  return html`<div data-test="reads">
    <p>This portal issued <strong data-test="statements">${r.statements}</strong> statements on warehouse <code>${r.warehouse}</code> so far.
      The warehouse itself spent <strong data-test="warehouse-dbus">${number(r.warehouse_dbus)} DBU</strong>
      (${money(r.warehouse_cost, r.warehouse_currency)}) in this window.</p>
    <p class="note">${r.note}</p>
    <details><summary>The SQL this screen runs (values travel as named parameters)</summary>
      ${data.statements.map((s) => html`<h3>${s.name}</h3><pre><code>${s.sql}</code></pre>`)}</details>
  </div>`;
}

export function CostsView({ data }) {
  return html`<div class="costs" data-test="costs">
    <section class="card">
      <dl class="facts">
        <dt>Profile</dt><dd data-test="profile">${data.profile}</dd>
        <dt>Jobs</dt><dd data-test="scope">${data.bundle ? `bundle ${data.bundle}` : "every job the profile sees"} · ${data.jobs} jobs${data.capped ? ` (first ${data.cap})` : ""}</dd>
        <dt>Window</dt><dd>${data.since} to ${data.today}</dd>
      </dl>
      <${Kpis} data=${data} />
      <${Notes} data=${data} />
    </section>
    <section class="card"><h2>Spend per day</h2>
      ${data.daily.length ? html`<${Chart} option=${dailyOption(data)} test="daily-chart"
        label=${`Spend per day over ${data.daily.length} days.`} /><${DailyTable} data=${data} />` : html`<p class="note" data-test="no-daily">No usage in this window.</p>`}
    </section>
    <section class="card"><h2>Top consumers</h2><${TopConsumers} data=${data} /></section>
    <section class="card"><h2>Wasted runs</h2><${Wasted} data=${data} /></section>
    <section class="card"><h2>Budget</h2><${Budget} data=${data} /></section>
    <section class="card"><h2>Cost of these reads</h2><${Reads} data=${data} /></section>
  </div>`;
}

export default function CostsScreen({ panel, tick }) {
  linkStyle();
  const [days, setDays] = useState(30);
  const [fresh, setFresh] = useState(0);
  const base = `/api/panels/${encodeURIComponent(panel.id)}/overview?days=${days}`;
  const overview = useResource(fresh ? `${base}&fresh=1&n=${fresh}` : base, tick);
  const data = overview.data;
  return html`<div>
    <div class="toolbar costs">
      <label>Window <select data-test="window" value=${days} onChange=${(e) => setDays(Number(e.target.value))}>
        ${WINDOWS.map(([n, text]) => html`<option value=${n}>${text}</option>`)}</select></label>
      <button type="button" class="btn" data-test="read-again" onClick=${() => setFresh(fresh + 1)}>Read again</button>
      ${data ? html`<span class="note" data-test="cache">${data.cached ? `Cached ${data.cache_age_seconds} s ago (kept ${data.cache_seconds} s)` : "Read just now"}; each read costs warehouse time.</span>` : null}
    </div>
    <${ResourceView} resource=${overview}>${(found) => html`<${CostsView} data=${found} />`}<//>
  </div>`;
}
