// The side panel of one alert: its message, the timeline of its decisions and its series focused on its period.
import { html, useEffect, useRef, useMemo } from "./lib.js";
import { Badge, CutNote, DecisionsCut, Facts, ScaleNote, Stale, ok } from "./ui.js";
import { scaled } from "./readings.js";
import { scaleLines } from "./charts/series-chart.js";
import { facets } from "./queue.js";
import { exact, figure, label, show, periodOf, finite, words } from "./format.js";

// The tokens come from the element that carries them: the page itself, or the root the portal scopes the app's CSS to.
const css = (name) => getComputedStyle(document.querySelector("[data-monitoring-root]") || document.documentElement)
  .getPropertyValue(name).trim();

// The points of the alert's own series (its column, metric and segment), by period.
export function seriesOf(points, row, kind) {
  const f = facets(row, kind);
  return points.filter((p) => (!f.column || p.column === f.column) && (!f.metric || p.metric === f.metric)
    && (p.segment || "") === f.segment);
}

function Focus({ points, period, theme }) {
  const host = useRef(null);
  useEffect(() => {
    const echarts = window.echarts;
    if (!host.current || !echarts) return undefined;
    const chart = echarts.init(host.current, null, { renderer: "canvas" });
    const text = css("--text");
    const muted = css("--muted");
    const light = { red: css("--red"), yellow: css("--yellow"), green: css("--green") };
    const periods = points.map(periodOf);
    const at = periods.indexOf(period);
    const to = Math.min(periods.length - 1, (at < 0 ? periods.length - 1 : at) + 2);
    const last = points[at < 0 ? points.length - 1 : at] || {};
    const limit = (field, color) => (finite(last[field]) ? [{ yAxis: Number(last[field]), lineStyle: { color, type: "dashed", width: 1.5 } }] : []);
    const limits = [...limit("green_limit", light.green), ...limit("red_limit", light.red)];
    const values = [...points.map((p) => p.value), last.green_limit, last.red_limit].filter(finite).map(Number);
    if (!values.length) values.push(0);
    const pad = (Math.max(...values) - Math.min(...values)) * 0.12 || 1;
    chart.setOption({
      animation: false,
      aria: { enabled: true },
      grid: { left: 14, right: 20, top: 14, bottom: 26 },
      tooltip: { trigger: "item", formatter: (p) => [`${p.name}: ${finite(p.value) ? p.value : "no data"}`, ...scaleLines(points[p.dataIndex] || {})]
        .map((text) => echarts.format.encodeHTML(text)).join("<br/>") },
      dataZoom: [{ type: "inside", startValue: Math.max(0, to - 11), endValue: to }],
      xAxis: { type: "category", data: periods, axisLabel: { color: muted, fontSize: 10 }, axisLine: { show: false }, axisTick: { show: false } },
      yAxis: { type: "value", show: false, min: Math.min(...values) - pad, max: Math.max(...values) + pad },
      series: [{
        type: "line", symbol: "circle", lineStyle: { color: text, width: 2.5 }, itemStyle: { color: text },
        data: points.map((p, i) => ({
          value: finite(p.value) ? Number(p.value) : null, itemStyle: { color: light[p.light || p.status] || muted },
          symbolSize: periods[i] === period ? 12 : 4,
        })),
        markLine: limits.length ? { silent: true, symbol: "none", label: { show: false }, data: limits } : undefined,
      }],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => { window.removeEventListener("resize", resize); chart.dispose(); };
  }, [points, period, theme]);
  return html`<div ref=${host} class="chart small" data-test="panel-chart" role="img"
    aria-label=${"Series of the alert, focused on " + (period || "its period")}></div>`;
}

// "psi 0.31 · amount": the metric, its last value, and where it was measured.
export function titleOf(row, kind) {
  const f = facets(row, kind);
  const value = row.last_value ?? row.value;
  return [[f.metric, finite(value) ? figure(value) : ""].filter(Boolean).join(" "), f.column || (kind === "stability" ? "whole table" : ""), f.segment]
    .filter(Boolean).join(" · ") || row.alert_id;
}

export function AlertPanel({ row, kind, actions, series, theme, onClose, openSeries, openRuns, named }) {
  const f = facets(row, kind);
  const timeline = useMemo(() => (actions.data || []).filter((a) => a.alert_id === row.alert_id), [actions.data, row.alert_id]);
  const points = useMemo(() => scaled(seriesOf(series.data || [], row, kind)), [series.data, row, kind]);
  return html`<aside class="split-side" aria-label=${"Alert " + row.alert_id}><section class="card panel" data-test="alert-panel">
    <header><h4>Alert in focus</h4><button type="button" class="btn link" onClick=${onClose} aria-label="Close the alert panel">Esc closes</button></header>
    <h2 title=${exact(row.last_value ?? row.value)}>${titleOf(row, kind)}</h2>
    <p class="tags"><${Badge} value=${row.severity || "open"} /><span class="tag">${words(row.effective_state || row.state || "open")}</span>
      ${row.pending ? html`<${Badge} value="pending" />` : null}</p>
    <p data-test="panel-message">${row.message}</p>
    ${points.length ? html`<${Focus} points=${points} period=${f.period} theme=${theme} />`
      : html`<p class="hint" data-test="panel-chart">${series.data ? "No series matches this alert."
        : series.error ? "The series could not be read: " + series.error : "Reading the series…"}</p>`}
    <${ScaleNote} points=${points} /><${Stale} resource=${series} /><${CutNote} cut=${series.cut} />
    <${Facts} items=${[...(named ? [[kind === "stability" ? "Dataset" : "Model", f.entity]] : []), ["Period", f.period], ["Opened in", row.opened_period], ["Flagged periods", row.flagged_periods], [label("segment"), f.segment]]} />
    <h4>Timeline</h4><${Stale} resource=${actions} /><${DecisionsCut} cut=${actions.cut} />
    ${timeline.length ? html`<ol class="timeline" data-test="timeline">${timeline.map((a) => html`<li>
        <strong><time datetime=${a.created_at}>${show("created_at", a.created_at)}</time></strong> · ${words(a.action)}${a.resolution ? " · " + words(a.resolution) : ""} by ${a.author}${a.valid_until ? ` · until ${show("valid_until", a.valid_until)}` : ""}
        ${a.reason ? html`<span class="reason">${a.reason}</span>` : null}
      </li>`)}</ol>` : html`<p class="hint" data-test="timeline">${ok(actions) ? (actions.cut ? "No decision among the ones that were read." : "No decision yet.")
        : actions.error ? "The decisions could not be read" + (actions.data ? "." : ": " + actions.error) : "Reading the decisions…"}</p>`}
    <p class="tags"><button type="button" class="btn link" onClick=${openSeries}>Open the series</button><button type="button" class="btn link" onClick=${openRuns}>See the runs</button></p>
    <p class="subtle"><code data-test="panel-id">${row.alert_id}</code></p>
  </section></aside>`;
}
