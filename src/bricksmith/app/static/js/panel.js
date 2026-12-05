// The side panel of one alert: its message, the timeline of its decisions and its series focused on its period.
import { html, useEffect, useRef, useMemo } from "./lib.js";
import { Badge } from "./ui.js";
import { facets } from "./queue.js";
import { label, show, periodOf, finite, words } from "./format.js";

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
    const border = css("--border");
    const light = { red: css("--red"), yellow: css("--yellow"), green: css("--green") };
    const periods = points.map(periodOf);
    const at = periods.indexOf(period);
    const from = Math.max(0, (at < 0 ? periods.length - 1 : at) - 3);
    const to = Math.min(periods.length - 1, (at < 0 ? periods.length - 1 : at) + 3);
    chart.setOption({
      animation: false,
      aria: { enabled: true },
      grid: { left: 48, right: 16, top: 16, bottom: 56 },
      tooltip: { trigger: "item", formatter: (p) => echarts.format.encodeHTML(`${p.name}: ${p.value}`) },
      dataZoom: [{ type: "inside", startValue: from, endValue: to }, { type: "slider", startValue: from, endValue: to, height: 14 }],
      xAxis: { type: "category", data: periods, axisLabel: { color: muted }, axisLine: { lineStyle: { color: border } } },
      yAxis: { type: "value", scale: true, axisLabel: { color: muted }, splitLine: { lineStyle: { color: border } } },
      series: [{
        type: "line", symbol: "circle", lineStyle: { color: text, width: 2 }, itemStyle: { color: text },
        data: points.map((p, i) => ({
          value: finite(p.value) ? Number(p.value) : null,
          itemStyle: { color: light[p.light || p.status] || muted, borderColor: periods[i] === period ? text : "transparent",
            borderWidth: periods[i] === period ? 2 : 0 },
          symbolSize: periods[i] === period ? 14 : 7,
        })),
        markLine: at < 0 ? undefined : { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: muted, type: "dashed" },
          data: [{ xAxis: period }] },
      }],
    });
    const resize = () => chart.resize();
    window.addEventListener("resize", resize);
    return () => { window.removeEventListener("resize", resize); chart.dispose(); };
  }, [points, period, theme]);
  return html`<div ref=${host} class="chart small" data-test="panel-chart" role="img"
    aria-label=${"Series of the alert, focused on " + (period || "its period")}></div>`;
}

export function AlertPanel({ row, kind, actions, series, theme, onClose }) {
  const f = facets(row, kind);
  const timeline = useMemo(() => (actions || []).filter((a) => a.alert_id === row.alert_id), [actions, row.alert_id]);
  const points = useMemo(() => seriesOf(series || [], row, kind), [series, row, kind]);
  return html`<aside class="panel" data-test="alert-panel" aria-label=${"Alert " + row.alert_id}>
    <header><h3>Alert</h3><button type="button" class="btn" onClick=${onClose} aria-label="Close the alert panel">Close</button></header>
    <p class="subtle" data-test="panel-id">${row.alert_id}</p>
    <p class="badges"><${Badge} value=${row.severity || "open"} /><${Badge} value=${row.effective_state || row.state || "open"} />
      ${row.pending ? html`<${Badge} value="pending" />` : null}</p>
    <p data-test="panel-message">${row.message}</p>
    <dl class="facts">
      ${[["column", f.column], ["metric", f.metric], ["segment", f.segment], ["period", f.period]]
        .filter(([, v]) => v).map(([k, v]) => html`<div><dt>${label(k)}</dt><dd>${v}</dd></div>`)}
    </dl>
    <h4>Decisions</h4>
    ${timeline.length ? html`<ol class="timeline" data-test="timeline">${timeline.map((a) => html`<li>
        <strong>${words(a.action)}</strong>${a.resolution ? " · " + a.resolution : ""}
        <span class="subtle"> · ${a.author} · <time datetime=${a.created_at}>${show("created_at", a.created_at)}</time></span>
        ${a.valid_until ? html`<span class="subtle"> · until ${show("valid_until", a.valid_until)}</span>` : null}
        ${a.reason ? html`<div class="reason">${a.reason}</div>` : null}
      </li>`)}</ol>` : html`<p class="hint" data-test="timeline">No decision yet.</p>`}
    <h4>Series</h4>
    ${points.length ? html`<${Focus} points=${points} period=${f.period} theme=${theme} />`
      : html`<p class="hint" data-test="panel-chart">No series matches this alert.</p>`}
  </aside>`;
}
