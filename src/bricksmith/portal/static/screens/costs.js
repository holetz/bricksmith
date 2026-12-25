// The "costs" screen: DBU spend and list-price money of the project's jobs, top consumers, wasted runs and the budget.
// Every state is written as a word with a symbol; colour only repeats it. Money is list price, never an invoice.
// A figure appears only when a read backs it: without usage, a price or a job, the screen says so instead of a zero.
import {
  html, useState, useRef, useEffect, stylesheet, useResource, ResourceView, PageHead, Card, KpiRow, Kpi, Table, Tag,
  Facts, Segmented, CodeBlock, Empty, Behind, plural,
} from "/static/js/kit.js";

await stylesheet("/static/screens/costs.css");

export const ownsHead = true;

const BUDGET = {
  none: ["unknown", "?", "no budget declared"], ok: ["ok", "✓", "within budget"],
  forecast: ["attention", "!", "forecast over budget"], over: ["critical", "✕", "over budget"],
  partial: ["unknown", "?", "not known"],
};
const WINDOWS = [[7, "7 days"], [30, "30 days"], [92, "92 days"]];

const number = (v, digits = 1) => Number(v || 0).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const money = (v, currency) => (currency ? `${number(v, 2)} ${currency}` : "no list price");
// money as a key figure: the currency is set smaller, so the amount stays on one line in a narrow tile
const amount = (v, currency) => (currency ? html`${number(v, 2)} <small>${currency}</small>` : "no list price");
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || undefined;
const dbuName = (name, currency) => (name === "dbus" ? "DBU" : `Money (${currency || "list price"})`);

// A figure that leaves something out is a floor and says so where it is read.
const floor = (cut, figure) => (cut ? html`<span class="floor">at least</span> ${figure}` : figure);
// usage with no list price, or in another currency, is in no money figure
const moneyCut = (data) => !data.priced || Object.keys(data.other_currencies || {}).length > 0;
// A share is shown only when both of its sides are whole: no cut list of failed runs, no usage left out of the money.
const wholeSides = (data) => !data.wasted_capped && !moneyCut(data) && data.wasted.every((w) => !w.dbus || w.price === "full");
const jobsRead = (data) => `only ${data.cap} jobs are read and the project has more`;

const inline = (cut, figure) => (cut ? `at least ${figure}` : figure); // a floor inside a sentence
// A money cell, by what the server says its usage priced (`price`: full, part or none): the one rule of the screen.
function cell(cost, price, currencies, currency, cut = false, mark = floor) {
  if (price === "none") return currencies.length ? `priced in ${currencies.join(", ")}` : "no list price";
  return mark(cut || price === "part", money(cost, currency));
}

export function BudgetState({ state }) {
  const [tone, symbol, word] = BUDGET[state] || BUDGET.none;
  return html`<span class=${"state state-" + tone} data-budget-state=${state}><span aria-hidden="true">${symbol}</span> ${word}</span>`;
}

// One ECharts chart over `build()`; a missing library leaves the text table, which carries the same numbers. The canvas
// does not follow a stylesheet, so the tokens are read again whenever the theme changes.
function Chart({ build, label, test }) {
  const host = useRef(null);
  const chart = useRef(null);
  const latest = useRef(build);
  latest.current = build;
  useEffect(() => {
    if (!host.current || !window.echarts) return undefined;
    chart.current = window.echarts.init(host.current, null, { renderer: "canvas" });
    const resize = new ResizeObserver(() => chart.current && chart.current.resize());
    resize.observe(host.current);
    const theme = new MutationObserver(() => chart.current && chart.current.setOption(latest.current(), true));
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => { resize.disconnect(); theme.disconnect(); chart.current.dispose(); chart.current = null; };
  }, []);
  useEffect(() => { if (chart.current) chart.current.setOption(build(), true); }, [build]);
  if (!window.echarts) return html`<p class="note" data-test="no-chart">The chart library did not load; the table has the same numbers.</p>`;
  return html`<div ref=${host} class="chart" data-test=${test} role="img" aria-label=${label}></div>`;
}

const axis = (extra) => ({ axisLabel: { color: css("--muted") }, nameTextStyle: { color: css("--muted") }, ...extra });
const valueAxis = (name) => axis({ type: "value", name, splitLine: { lineStyle: { color: css("--line") } } });

// Every day of the window, as the billing table dates them: counted in UTC, so no clock change moves or repeats one.
function windowDays(data) {
  const first = Date.parse(`${data.since}T00:00:00Z`);
  return Array.from({ length: data.days }, (_, i) => new Date(first + i * 86400000).toISOString().slice(0, 10));
}

// what a job or a day with usage and no money in the shown currency lacks
const noPrice = (data) => (data.currency ? `no price in ${data.currency}` : "no list price");

function dailyOption(data) {
  const priced = Boolean(data.currency);
  const days = windowDays(data);
  const found = new Map(data.daily.map((d) => [d.day, d]));
  // a day with no usage row is an empty place on the axis, never a zero bar
  const value = (d) => (!d ? null : priced ? (d.price === "none" ? null : d.cost) : d.dbus);
  return {
    animation: false, textStyle: { fontFamily: css("--font") },
    grid: { left: 56, right: 16, top: 32, bottom: 28 },
    tooltip: { trigger: "axis" },
    xAxis: axis({ type: "category", data: days.map((d) => d.slice(5)) }),
    yAxis: valueAxis(priced ? data.currency : "DBU"),
    series: [{ name: priced ? "List-price cost" : "DBU", type: "bar", itemStyle: { color: css("--primary") },
      data: days.map((day) => value(found.get(day))) }],
  };
}

function burnOption(data, which) {
  const series = data.budget.burn[which];
  return {
    animation: false, textStyle: { fontFamily: css("--font") },
    grid: { left: 64, right: 16, top: 48, bottom: 40 },
    legend: { data: ["Remaining", "Forecast"], top: 4, textStyle: { color: css("--text") } },
    tooltip: { trigger: "axis" },
    xAxis: axis({ type: "category", data: series.map((p) => p.day.slice(8)), name: "day of month", nameLocation: "middle", nameGap: 24 }),
    yAxis: valueAxis(which === "cost" ? data.currency : "DBU"),
    series: [
      { name: "Remaining", type: "line", data: series.map((p) => p.actual), itemStyle: { color: css("--primary") },
        lineStyle: { color: css("--primary") } },
      { name: "Forecast", type: "line", data: series.map((p) => p.projected), itemStyle: { color: css("--control") },
        lineStyle: { type: "dashed", color: css("--control") } },
    ],
  };
}

// The key figures; DBU and money need billed usage in the window, the money of failed runs needs a price too.
function Figures({ data }) {
  const t = data.totals;
  const billed = data.by_job.length > 0;
  const window_ = `last ${plural(data.days, "day")}`;
  const read = data.capped ? `${window_}; ${data.cap} jobs read` : window_;
  const failedCut = data.capped || data.wasted_capped;
  const unbilled = data.wasted.filter((w) => !w.dbus).length;
  const spentMoney = floor(failedCut || moneyCut(data) || t.wasted_price === "part", amount(t.wasted_cost, data.currency));
  // the list holds no failed run priced in this currency: a sum of zero would be no figure, so its DBU are shown
  const pricedRuns = t.wasted_price !== "none";
  const spentDbu = `${failedCut ? "at least " : ""}${number(t.wasted_dbus)} DBU`;
  return html`<${KpiRow} data-test="kpis">
    ${billed ? html`<${Kpi} label="Usage" value=${html`<span data-test="kpi-dbus">${floor(data.capped, number(t.dbus))}</span>`} unit="DBU" text=${read} />
      <${Kpi} label="Cost at list price" value=${html`<span data-test="kpi-cost">${t.price === "none" ? cell(t.cost, t.price, t.currencies, data.currency) : floor(data.capped || moneyCut(data), amount(t.cost, data.currency))}</span>`} text=${read} />` : null}
    <${Kpi} label="Failed runs" tone=${t.failed_runs ? "critical" : undefined}
      value=${html`<span data-test="kpi-failed">${floor(failedCut, t.failed_runs)}</span>`}
      text=${data.wasted_capped ? `${read}; only the latest ${t.failed_runs} are read` : read} />
    ${t.wasted_dbus ? html`<${Kpi} label="Spent by failed runs"
      value=${html`<span data-test="kpi-wasted">${pricedRuns ? spentMoney : floor(failedCut, html`${number(t.wasted_dbus)} <small>DBU</small>`)}</span>`}
      text=${(pricedRuns ? spentDbu + (wholeSides(data) ? ` · ${number(t.wasted_percent)}% of the cost${data.capped ? " read" : ""}` : "") : cell(t.wasted_cost, t.wasted_price, t.wasted_currencies, data.currency))
        + (unbilled ? ` · ${plural(unbilled, "failed run")} not billed` : "")} />` : null}
  <//>`;
}

function Notes({ data }) {
  const others = Object.entries(data.other_currencies || {});
  return html`<div class="notes">
    ${data.capped ? html`<p class="note" data-test="jobs-capped">Only ${data.cap} jobs are read and the project has more: every total, the chart and the budget are at least what they show.</p>` : null}
    ${!data.priced ? html`<p class="note" data-test="unpriced">${data.capped ? "At least " : ""}${number(data.unpriced_dbus)} DBU have no list price and are not in the money figures.</p>` : null}
    ${others.length ? html`<p class="note" data-test="other-currencies">Also priced in ${others.map(([c, v]) => (data.capped ? "at least " : "") + money(v, c)).join(", ")}; never added to ${data.currency}.</p>` : null}
    <p class="note">Money is the list price of each DBU, not an invoice. Billing lags a run by hours, so recent figures can still grow.</p>
  </div>`;
}

function Daily({ data }) {
  if (!data.daily.length) return html`<p class="note" data-test="no-daily">No usage in this window${data.capped ? ` for the ${data.cap} jobs read` : ""}.</p>`;
  const idle = data.days - data.daily.length;
  const unpriced = data.currency ? data.daily.filter((d) => d.price === "none").length : 0;
  const noBar = unpriced ? ` Days with usage and ${noPrice(data)}, drawn without a bar: ${unpriced}.` : "";
  const read = data.capped ? ` for the ${data.cap} jobs read` : "";
  const label = `Spend per day, ${data.since} to ${data.today}; ${plural(idle, "day")} had no usage billed${read}.${noBar}`;
  return html`${data.capped || moneyCut(data) ? html`<p class="note" data-test="chart-floor">Each day is at least what is drawn: ${data.capped ? jobsRead(data) : "some usage is not in the money"}.${noBar}</p>` : null}
    <${Chart} build=${() => dailyOption(data)} test="daily-chart" label=${label} />
    <details><summary>Daily figures as a table</summary>
      <${Table} data-test="daily-table" rows=${data.daily} rowKey=${(d) => d.day} columns=${[
        { key: "day", label: "Day" },
        { key: "dbus", label: "DBU", num: true, render: (d) => number(d.dbus) },
        { key: "cost", label: "Cost", num: true, render: (d) => cell(d.cost, d.price, d.currencies, data.currency) },
      ]} /></details>`;
}

// What a job's failed runs cost. A cut list of failed runs holds only a part of them: the sum is a floor, and a job
// with none in the list is not known to have had none. A dash means no failed run; anything else says why it is no sum.
function failedCost(job, data) {
  const runs = data.wasted.filter((w) => w.job_id === job.job_id);
  const billed = runs.filter((w) => w.dbus);
  if (!billed.length) {
    if (data.wasted_capped) return runs.length ? "none billed among those read" : "not known";
    return runs.length ? "not billed" : "—";
  }
  return cell(job.wasted_cost, job.wasted_price, job.wasted_currencies, data.currency, data.wasted_capped);
}

// The list holds the costliest priced jobs and, apart from them, the unpriced by DBU: each part has its heading and says
// how many jobs it leaves out. A list with no unpriced job is one part, and the card's note says how many it holds.
function parts(data) {
  const unpriced = data.by_job.filter((j) => j.price === "none").length;
  if (!unpriced) return undefined;
  const left = data.unlisted_unpriced;
  const pricedLeft = data.jobs_with_usage - data.by_job.length - left;
  const out = (n) => (n ? ` · ${plural(n, "more job")}${data.capped ? ` of the ${data.cap} read` : ""} not shown` : "");
  const priced = `${data.currency ? `Priced in ${data.currency}` : "Priced"}, costliest first${out(pricedLeft)}`;
  const none = `${data.currency ? `No price in ${data.currency}` : "No list price"}, most DBU first${out(left)}`;
  return (job) => (job.price === "none" ? none : priced);
}

function TopConsumers({ data }) {
  if (!data.by_job.length) return html`<p class="note pad" data-test="no-jobs">No usage found for ${data.capped ? `the ${data.cap} jobs read` : "the project's jobs"} in this window.</p>`;
  return html`
    <${Table} data-test="top-jobs" group=${parts(data)} rows=${data.by_job} rowKey=${(j) => j.job_id} rowProps=${(j) => ({ "data-job": j.job_id })} columns=${[
    { key: "name", label: "Job", render: (j) => html`<strong>${j.name}</strong><span class="sub">${j.job_id}</span>` },
    { key: "dbus", label: "DBU", num: true, render: (j) => number(j.dbus) },
    { key: "cost", label: "Cost", num: true, render: (j) => cell(j.cost, j.price, j.currencies, data.currency) },
    ...(wholeSides(data) ? [{ key: "share", label: data.capped ? "Share of jobs read" : "Share", num: true, render: (j) => number(j.share_percent) + "%" }] : []),
    { key: "wasted", label: "Failed runs' cost", num: true, render: (j) => failedCost(j, data) },
  ]} />`;
}

function Wasted({ data }) {
  if (!data.wasted.length) return html`<p class="note pad" data-test="no-wasted">No failed run in this window${data.capped ? ` among the ${data.cap} jobs read` : ""}.</p>`;
  return html`<${Table} data-test="wasted" rows=${data.wasted} rowKey=${(w) => w.run_id} rowProps=${(w) => ({ "data-run": w.run_id })} columns=${[
    { key: "job_name", label: "Job", render: (w) => html`<strong>${w.job_name}</strong><span class="sub">run ${w.run_id}</span>` },
    { key: "started", label: "Started", render: (w) => w.started.slice(0, 16).replace("T", " ") },
    { key: "result", label: "Result", render: (w) => html`<${Tag} tone="critical"><span aria-hidden="true">✕</span> ${w.result.toLowerCase().replace("_", " ")}<//>` },
    { key: "dbus", label: "DBU", num: true, render: (w) => (w.dbus ? number(w.dbus) : "not billed") },
    { key: "cost", label: "Cost", num: true, render: (w) => (w.dbus ? cell(w.cost, w.price, w.currencies, data.currency) : "not billed") },
  ]} />`;
}

function Budget({ data }) {
  const b = data.budget;
  const limits = Object.entries(b.limits || {});
  // a money limit over unpriced usage would read as zero spent: it is named, never measured
  const measured = (name) => name === "dbus" || data.money_measured;
  const unpriced = data.currency ? `no list price in ${data.currency}` : "no list price";
  const unread = data.month_billed ? unpriced : "no usage billed";
  // a limit already over or forecast to be keeps its state, so the month says for itself what is left out
  const cut = (name) => data.capped || (name === "cost" && data.month_price === "part");
  const atLeast = (row, value) => (measured(row.name) ? floor(cut(row.name), value) : unread);
  const why = data.capped ? jobsRead(data) : "some usage this month is not in the money";
  return html`<div data-test="budget" class="stack">
    ${limits.some(([name]) => cut(name) || (name === "cost" && moneyCut(data))) ? html`<p class="note" data-test="budget-floor">Month to date, forecast and used are at least these figures, and what remains is at most the line drawn: ${why}.</p>` : null}
    ${limits.every(([name]) => measured(name)) ? html`<p><${BudgetState} state=${b.state} /></p>` : null}
    ${b.alerts.map((a) => html`<p class="alert" role="alert" data-test="budget-alert">${a}</p>`)}
    ${!limits.length ? html`<p class="note" data-test="no-budget">Declare max_monthly_dbus or max_monthly_cost under [ops.budgets] in bricksmith.toml to get a burn-down and an alert.</p>` : html`
      <${Table} data-test="budget-table" rows=${limits.map(([name, l]) => ({ name, ...l }))} rowKey=${(l) => l.name} rowProps=${(l) => ({ "data-limit": l.name })} columns=${[
        { key: "name", label: "Limit", render: (l) => dbuName(l.name, data.currency) },
        { key: "limit", label: "Budget", num: true, render: (l) => number(l.limit) },
        { key: "month_to_date", label: "Month to date", num: true, render: (l) => atLeast(l, number(l.month_to_date)) },
        { key: "forecast", label: "Forecast", num: true, render: (l) => atLeast(l, number(l.forecast)) },
        { key: "used", label: "Used", num: true, render: (l) => atLeast(l, number(l.used_percent) + "%") },
        { key: "state", label: "State", render: (l) => (measured(l.name) ? html`<${BudgetState} state=${l.state} />` : html`<${Tag}>not measured<//>`) },
      ]} />
      <p class="note">${b.month}: day ${b.elapsed_days} of ${b.days_in_month}. The forecast is month to date divided by the elapsed days, times the days in the month.</p>
      ${limits.filter(([name]) => measured(name)).map(([name]) => html`<${Chart} key=${name} build=${() => burnOption(data, name)} test=${"burn-" + name}
        label=${`Burn-down of the ${name === "dbus" ? "DBU" : "money"} budget: remaining per day and forecast to month end.`} />`)}`}
  </div>`;
}

function Reads({ data }) {
  const r = data.portal_reads;
  const billed = r.warehouse_dbus > 0;
  const others = Object.entries(r.warehouse_other || {});
  return html`<div data-test="reads" class="stack">
    <p>This portal issued <strong data-test="statements">${r.statements}</strong> statements on warehouse <code>${r.warehouse}</code> so far.
      ${billed ? html` The warehouse itself spent <strong data-test="warehouse-dbus">${number(r.warehouse_dbus)} DBU</strong>
        ${" ("}${cell(r.warehouse_cost, r.warehouse_price, [], r.warehouse_currency, false, inline)}${others.length ? `; also ${others.map(([c, v]) => money(v, c)).join(", ")}, never added` : ""}${")"} in this window.
        ${r.warehouse_unpriced_dbus ? ` ${number(r.warehouse_unpriced_dbus)} DBU have no list price and are not in the money.` : ""}` : data.jobs ? " No usage of the warehouse is billed in this window yet." : null}</p>
    ${data.statements.length ? html`<p class="note">${r.note}</p>
      <details><summary>The SQL this screen runs (values travel as named parameters)</summary>
        ${data.statements.map((s) => html`<h3>${s.name}</h3><${CodeBlock} text=${s.sql} />`)}</details>` : null}
  </div>`;
}

// How many of the jobs with usage the table holds, and of how many jobs.
function consumers(data) {
  const shown = data.by_job.length;
  const count = data.jobs_with_usage > shown ? `${shown} of ${data.jobs_with_usage} jobs with usage` : `${plural(shown, "job")} with usage`;
  const unpriced = data.by_job.filter((j) => j.price === "none").length;
  let order = "costliest first";
  if (unpriced) order = unpriced === shown ? "most DBU first" : "costliest first, then those with no price";
  return `${count}${data.capped ? ` among the ${data.cap} read` : ""}, ${order}${moneyCut(data) ? "; money is at least what it shows" : ""}`;
}

export function CostsView({ data }) {
  return html`<div class="stack" data-test="costs">
    <${Facts} inline items=${[
      ["Profile", data.profile, { "data-test": "profile" }],
      ["Jobs", `${data.bundle ? `bundle ${data.bundle}` : "every job the profile sees"} · ${data.capped ? `more than ${data.jobs} jobs, ${data.jobs} read` : plural(data.jobs, "job")}`, { "data-test": "scope" }],
      ["Window", `${data.since} to ${data.today}`],
    ]} />
    ${data.jobs === 0 ? html`<${Card}><${Empty} title="No job to measure" text="No job of this project was found, so no spend or budget was read." /><//>` : html`
      <${Figures} data=${data} />
      <${Notes} data=${data} />
      <${Card} title="Spend per day" note=${data.currency ? `list price in ${data.currency}` : "DBU"}><${Daily} data=${data} /><//>
      <${Card} flush title="Top consumers" note=${consumers(data)}><${TopConsumers} data=${data} /><//>
      <${Card} flush title="Failed runs" note=${(data.wasted_capped ? `the latest ${data.wasted.length} failed runs` : "failed runs and what they burned") + (data.capped ? ` · of the ${data.cap} jobs read` : "")}><${Wasted} data=${data} /><//>
      <${Card} title="Budget" note="current month"><${Budget} data=${data} /><//>`}
    <${Card} title="Cost of these reads"><${Reads} data=${data} /><//>
  </div>`;
}

export default function CostsScreen({ panel, view, tick }) {
  const [days, setDays] = useState(30);
  const overview = useResource(`/api/panels/${encodeURIComponent(panel.id)}/overview?days=${days}`, tick);
  const data = overview.data;
  return html`<div class="stack costs">
    <${PageHead} panel=${panel} view=${view} lead="DBU spend and list-price cost of the project's jobs, from the billing system tables."
      actions=${html`<${Segmented} label="Window" options=${WINDOWS} value=${days} onPick=${setDays} data-test="window" />
        <button type="button" class="btn" data-test="read-again" onClick=${overview.again}>Read again</button>`} />
    <${Behind} resources=${[overview]} />
    ${data && !overview.error ? html`<p class="note" data-test="cache">${data.cached ? `Cached ${data.cache_age_seconds} s ago (kept ${data.cache_seconds} s)` : "Read just now"}; each read costs warehouse time.</p>` : null}
    <${ResourceView} resource=${overview}>${(found) => html`<${CostsView} data=${found} />`}<//>
  </div>`;
}
