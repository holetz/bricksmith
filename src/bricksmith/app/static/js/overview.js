// The overview: one status card per dataset and per model version above a sortable table of the same rows.
import { html, useMemo } from "./lib.js";
import { Badge, Block, Table } from "./ui.js";
import { show, tone } from "./format.js";

// One row per dataset and per model version (the latest monitoring period of each).
export function entities(monitors) {
  const rows = (monitors.stability || []).map((r) => ({
    monitor: "stability", name: r.dataset, status: r.status, period: r.latest_period,
    open_alerts: r.open_alerts, red: r.red, yellow: r.yellow, last_run: r.last_run_at,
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

const KIND = { stability: "Dataset", model: "Model" };

function StatusCard({ row, open }) {
  const title = row.version ? `${row.name} · v${row.version}` : row.name;
  return html`<button type="button" class=${"status-card " + tone(row.status)} data-test="status-card"
      aria-label=${`${KIND[row.monitor]} ${title}, status ${row.status}`} onClick=${() => open(row)}>
    <span class="kind">${KIND[row.monitor]}</span>
    <span class="name">${title}</span>
    <${Badge} value=${row.status} />
    <span class="meta"><span>Period ${row.period || "—"}</span>
      <span>Red ${row.red ?? 0} · Yellow ${row.yellow ?? 0}</span></span>
    ${row.last_run ? html`<span class="subtle">Last run <time datetime=${row.last_run} title=${row.last_run}>${show("last_run", row.last_run)}</time></span>` : null}
  </button>`;
}

const COLUMNS = ["monitor", "name", "version", "status", "period", "open_alerts", "red", "yellow", "last_run"];

export function Overview({ resource, open }) {
  const rows = useMemo(() => (resource.data ? entities(resource.data.monitors) : []), [resource.data]);
  const display = rows.map((r) => ({ ...r, monitor: KIND[r.monitor] }));
  return html`<${Block} title="Overview" resource=${resource} testid="overview">
    <div class="stack">
      <div class="cards">${rows.map((row) => html`<${StatusCard} row=${row} open=${open} />`)}</div>
      <${Table} columns=${COLUMNS} rows=${display} sortable=${true} testid="entities"
        onPick=${(row) => open(rows[display.indexOf(row)])} empty="No dataset or model is monitored yet." />
    </div>
  </${Block}>`;
}
