// The BI screen: the project's declared AI/BI dashboards with the freshness of their source tables, and the semantic
// models with their refresh history. Refreshing a model is the only write; an already-running refresh is a warning.
// State is always a word and a glyph, never colour alone.
import { html, useState, useResource, ResourceView, api } from "/static/js/kit.js";

const GLYPH = { fresh: "✓ fresh", stale: "! stale", unknown: "? unknown", running: "↻ running", failed: "✕ failed", completed: "✓ completed" };

function when(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

function Tables({ tables, unresolved }) {
  if (!tables.length && !unresolved.length) return html`<span class="muted">no source tables found</span>`;
  return html`<ul class="plain" data-test="tables">
    ${tables.map((t) => html`<li data-test="table" data-name=${t.name} data-state=${t.state}>
      <code>${t.name}</code> — <span data-test="table-state">${GLYPH[t.state] || t.state}</span>
      ${t.age_hours == null ? html` <span class="muted">(${t.reason || "no update time"})</span>` : html` <span class="muted">updated ${when(t.updated)}, ${t.age_hours} h ago</span>`}</li>`)}
    ${unresolved.map((n) => html`<li class="muted" data-test="unresolved"><code>${n}</code> — not a catalog.schema.table name, freshness not read</li>`)}
  </ul>`;
}

function Dashboards({ panel, tick }) {
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/catalog`, tick);
  return html`<${ResourceView} resource=${data} isEmpty=${(d) => d.dashboards.length === 0 && d.missing.length === 0 && !d.reason}
      empty="No dashboards declared.">${(d) => html`
    ${d.reason ? html`<p class="muted" data-test="reason">${d.reason}</p>` : null}
    ${d.missing.length ? html`<p class="muted" data-test="missing">Declared but not found in the workspace: ${d.missing.join(", ")}</p>` : null}
    ${d.dashboards.length ? html`<table class="table" data-test="dashboards">
      <thead><tr><th>Dashboard</th><th>Owner</th><th>Last update</th><th>Source data</th><th>Source tables</th></tr></thead>
      <tbody>${d.dashboards.map((x) => html`<tr data-test="dashboard" data-id=${x.id} data-state=${x.state}>
        <td>${x.name}<div class="muted"><code>${x.path}</code></div></td>
        <td>${x.owner || "—"}</td>
        <td>${when(x.updated)}</td>
        <td data-test="state">${GLYPH[x.state] || x.state}</td>
        <td><${Tables} tables=${x.tables} unresolved=${x.unresolved} /></td>
      </tr>`)}</tbody></table>` : null}`}<//>`;
}

function Models({ panel, tick }) {
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/semantic`, tick);
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState("");
  const refresh = async (model) => {
    setBusy(model);
    setNotice(null);
    try {
      const done = await api(`/api/panels/${encodeURIComponent(panel.id)}/refresh`, { method: "POST", body: { model } });
      setNotice({ kind: done.warning ? "warning" : "ok", text: done.warning ? `Warning: ${done.warning}.` : "Refresh requested." });
      data.reload();
    } catch (error) {
      setNotice({ kind: "error", text: `Error: ${error.message}` });
    }
    setBusy("");
  };
  return html`<${ResourceView} resource=${data} isEmpty=${(d) => d.models.length === 0 && !d.reason} empty="No semantic models declared.">${(d) => html`
    ${d.reason ? html`<p class="muted" data-test="reason">${d.reason}</p>` : null}
    ${notice ? html`<p role=${notice.kind === "error" ? "alert" : "status"} data-test="notice" data-kind=${notice.kind}>${notice.text}</p>` : null}
    ${d.models.map((m) => html`<section class="card" data-test="model" data-id=${m.id} data-state=${m.state}>
      <h3>${m.name} <span data-test="state">${GLYPH[m.state] || m.state}</span></h3>
      <button type="button" class="btn" data-test="refresh-model" disabled=${busy === m.id} onClick=${() => refresh(m.id)}>Refresh now</button>
      ${m.error ? html`<p role="alert" data-test="model-error">${m.error}</p>` : null}
      <table class="table" data-test="history"><thead><tr><th>Status</th><th>Started</th><th>Ended</th><th>Kind</th></tr></thead>
        <tbody>${m.history.map((h) => html`<tr data-test="refresh-row" data-status=${h.status}>
          <td>${GLYPH[h.status] || h.status}</td><td>${h.started || "—"}</td><td>${h.ended || "—"}</td><td>${h.kind || "—"}</td></tr>`)}</tbody></table>
    </section>`)}`}<//>`;
}

export default function BI({ panel, view, tick }) {
  const tab = view === "models" ? "models" : "dashboards";
  return html`<section class="card" data-test="bi">
    <nav class="tabs" aria-label="BI views">
      <a href="#/bi/dashboards" data-test="tab-dashboards" aria-current=${tab === "dashboards" ? "page" : null}>Dashboards</a>
      <a href="#/bi/models" data-test="tab-models" aria-current=${tab === "models" ? "page" : null}>Semantic models</a>
    </nav>
    ${tab === "dashboards" ? html`<${Dashboards} panel=${panel} tick=${tick} />` : html`<${Models} panel=${panel} tick=${tick} />`}
  </section>`;
}
