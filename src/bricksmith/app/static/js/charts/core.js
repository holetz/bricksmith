// The chart base: design-system tokens read from the page, and one ECharts instance per chart that is created on
// mount, resized with its container and disposed on unmount.
import { html, useEffect, useRef, useState } from "../lib.js";
import { Table } from "../ui.js";
import { label } from "../format.js";

// The tokens come from the element that carries them: the page itself, or the root the portal scopes the app's CSS to.
const css = (name) => getComputedStyle(document.querySelector("[data-monitoring-root]") || document.documentElement)
  .getPropertyValue(name).trim();

// The current theme's colours: read on every draw, so a theme switch redraws with the right ones.
export function tokens() {
  return {
    text: css("--text"), muted: css("--muted"), border: css("--border"), surface: css("--surface"),
    surface2: css("--surface-2"), accent: css("--accent"), accentText: css("--accent-text"), band: css("--band"),
    red: css("--red"), yellow: css("--yellow"), green: css("--green"), onLight: css("--on-light"), onRed: css("--on-red"),
    series: [1, 2, 3, 4, 5, 6].map((n) => css("--series-" + n)),
  };
}

export const LIGHTS = { red: "▲ Red", yellow: "◆ Yellow", green: "● Green" };

// A chart on its own canvas. `build(tokens)` returns the option; `onPick(params)` receives a click on a drawn item.
export function Chart({ build, onPick, summary, theme, testid, tall, instance }) {
  const host = useRef(null);
  const chart = useRef(null);
  const pick = useRef(onPick);
  pick.current = onPick;
  useEffect(() => {
    const echarts = window.echarts;
    if (!host.current || !echarts) return undefined;
    const created = echarts.init(host.current, null, { renderer: "canvas" });
    chart.current = created;
    if (instance) instance.current = created;
    created.on("click", (params) => { if (pick.current) pick.current(params); });
    const observer = new ResizeObserver(() => created.resize());
    observer.observe(host.current);
    return () => { observer.disconnect(); created.dispose(); chart.current = null; if (instance) instance.current = null; };
  }, []);
  useEffect(() => {
    // A microtask: the page applies the theme attribute in a parent effect that runs after this one in the same flush.
    let live = true;
    Promise.resolve().then(() => { if (live && chart.current) chart.current.setOption(build(tokens()), true); });
    return () => { live = false; };
  }, [build, theme]);
  return html`<div ref=${host} class=${tall ? "chart tall" : "chart"} data-test=${testid || "chart"} role="img"
    aria-label=${summary}></div>`;
}

export const download = (name, blob) => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

// A spreadsheet reads a cell that starts with = + - or @ as a formula: text like that gets a leading quote.
const cell = (value) => {
  const text = value === null || value === undefined ? "" : String(value);
  const safe = typeof value === "string" && /^[=+\-@\t\r]/.test(text) ? "'" + text : text;
  return /[",\n\r]/.test(safe) ? '"' + safe.replace(/"/g, '""') + '"' : safe;
};
export const toCsv = (columns, rows) =>
  [columns.map((c) => cell(label(c))), ...rows.map((row) => columns.map((c) => cell(row[c])))].map((r) => r.join(",")).join("\r\n") + "\r\n";

export const save = (name, type, text) => download(name, new Blob([text], { type }));

const toBlob = (dataUrl) => {
  const bytes = atob(dataUrl.split(",")[1]);
  return new Blob([Uint8Array.from(bytes, (c) => c.charCodeAt(0))], { type: "image/png" });
};

// A chart with its tools below it: export the picture as PNG, its data as CSV and view the same data as a table. A page
// with its own switch for the table passes `asTable`; otherwise the tools carry one.
export function ChartFrame({ columns, rows, filename, asTable: held, ...chart }) {
  const instance = useRef(null);
  const [own, setOwn] = useState(false);
  const asTable = held === undefined ? own : held;
  const png = () => {
    if (instance.current) download(filename + ".png", toBlob(instance.current.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: css("--surface") })));
  };
  const csv = () => save(filename + ".csv", "text/csv", toCsv(columns, rows));
  return html`<div hidden=${asTable}><${Chart} ...${chart} instance=${instance} /></div>
    ${asTable ? html`<${Table} columns=${columns} rows=${rows} testid="chart-table" empty="No data." />` : null}
    <div class="chart-tools">
      ${held === undefined ? html`<button type="button" class="btn small quiet" aria-pressed=${asTable} onClick=${() => setOwn(!own)} data-test="chart-table-toggle">
        ${asTable ? "View as chart" : "View as table"}</button>` : null}
      <button type="button" class="btn small quiet" onClick=${png} data-test="export-png">Export PNG</button>
      <button type="button" class="btn small quiet" onClick=${csv} data-test="export-csv">Export CSV</button>
    </div>`;
}

// Whether an alert is one of the alerts of a clicked point or cell: the same id, else the same column, metric,
// segment and period, read from the alert's own fields or, failing that, from the parts of its id.
export function matchesAlert(alert, scope) {
  if (scope.alert_id) return alert.alert_id === scope.alert_id;
  const parts = String(alert.alert_id || "").split("|");
  const same = (field, wanted) => !wanted || (alert[field] !== undefined ? alert[field] === wanted : parts.includes(wanted));
  return same("column", scope.column) && same("metric", scope.metric) && same("segment", scope.segment)
    && ((alert.last_period ?? alert.period) !== undefined ? (alert.last_period ?? alert.period) === scope.period : parts.includes(scope.period));
}
