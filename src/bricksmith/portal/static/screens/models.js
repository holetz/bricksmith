// The "models" screen: registered models of the configured scopes, one model's versions and review records, and a
// review request that captures a spec. Read-only over the registry: nothing here retrains, promotes or moves an alias.
// Monitoring state is a word and a glyph, never color alone.
import { html, useState, useResource, ResourceView, api, StateBadge } from "/static/js/kit.js";

const MONITORING = { ok: "ok", attention: "attention", critical: "critical", unknown: "unknown" };

function Monitoring({ word }) {
  return MONITORING[word]
    ? html`<${StateBadge} state=${word} />`
    : html`<span class="muted" data-test="monitoring-none">${word}</span>`;
}

function Aliases({ aliases }) {
  const names = Object.keys(aliases);
  return names.length
    ? names.map((a) => html`<span class="chip" data-test="alias">${a} → v${aliases[a]}</span> `)
    : html`<span class="muted">no alias</span>`;
}

function Review({ name }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const send = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const done = await api("/api/panels/models/review", { method: "POST", body: { name, reason } });
      setNote({ ok: true, text: `Review requested as spec #${done.spec}.` });
      setOpen(false);
      setReason("");
    } catch (error) {
      setNote({ ok: false, text: error.message });
    }
    setBusy(false);
  };
  return html`<div data-test="review">
    ${open ? html`<form onSubmit=${send}>
      <label>Why a review? <textarea rows="3" maxlength="2000" value=${reason} data-test="review-reason"
        onInput=${(e) => setReason(e.target.value)}></textarea></label>
      <button type="submit" class="btn primary" disabled=${busy} data-test="review-send">Capture review spec</button>
      <button type="button" class="btn" onClick=${() => setOpen(false)}>Cancel</button>
    </form>` : html`<button type="button" class="btn" data-test="review-open" onClick=${() => setOpen(true)}>Open review</button>`}
    ${note ? html`<p role=${note.ok ? "status" : "alert"} data-test="review-note">${note.text}</p>` : null}
  </div>`;
}

function Detail({ name, tick, onClose }) {
  const found = useResource(`/api/panels/models/detail?name=${encodeURIComponent(name)}`, tick);
  return html`<section class="card" data-test="detail" aria-label=${"Model " + name}>
    <p><button type="button" class="btn btn-small" data-test="detail-close" onClick=${onClose}>← All models</button></p>
    <${ResourceView} resource=${found} empty="No such model.">${(d) => html`
      <h2>${d.name}</h2>
      <p>Aliases: <${Aliases} aliases=${d.aliases} /></p>
      <p>Monitoring: <${Monitoring} word=${d.monitoring} />
        ${d.monitoring === "not configured" ? null : html` <a href="#/model-monitoring" data-test="monitoring-link">Open model monitoring</a>`}</p>
      <${Review} name=${d.name} />
      <table class="table" data-test="versions">
        <thead><tr><th>Version</th><th>State</th><th>Aliases</th><th>Run</th><th>Review records</th></tr></thead>
        <tbody>${d.versions.map((v) => html`<tr data-test="version" data-version=${v.version}>
          <td>v${v.version}</td>
          <td>${v.state}</td>
          <td>${v.aliases.length ? v.aliases.join(", ") : "—"}</td>
          <td><code>${v.run_id}</code></td>
          <td>${v.events.length ? v.events.map((e) => html`<div data-test="event">${e.action || "event"} ${e.alias ? "(" + e.alias + ") " : ""}${e.from == null ? "" : "v" + e.from + " → "}v${e.to}${e.at ? " · " + e.at : ""}${e.reason ? " — " + e.reason : ""}</div>`) : "—"}</td>
        </tr>`)}</tbody>
      </table>
      ${Object.keys(d.history).length ? html`<h3>Alias history</h3>
        <ul data-test="history">${Object.entries(d.history).map(([alias, moves]) => html`<li>${alias}: ${moves.length ? moves.map((m) => `${m.from == null ? "—" : "v" + m.from} → v${m.to}`).join(", ") : "no recorded move"}</li>`)}</ul>` : null}
    `}<//>
  </section>`;
}

export default function Models({ panel, tick }) {
  const [open, setOpen] = useState("");
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/list`, tick);
  if (open) return html`<${Detail} name=${open} tick=${tick} onClose=${() => setOpen("")} />`;
  return html`<section class="card" data-test="models">
    <${ResourceView} resource=${data} isEmpty=${(d) => d.models.length === 0} empty="No registered models in the configured scopes.">${(d) => html`
      <p class="muted" data-test="counts">${d.models.length} models in ${d.scopes.join(", ")}${d.truncated ? " · listing truncated: narrow the scopes" : ""}</p>
      <table class="table" data-test="table">
        <thead><tr><th>Model</th><th>Aliases</th><th>Versions</th><th>Latest</th><th>Monitoring</th><th>Actions</th></tr></thead>
        <tbody>${d.models.map((m) => html`<tr data-test="model" data-name=${m.name}>
          <td><button type="button" class="btn btn-small" data-test="model-open" onClick=${() => setOpen(m.name)}>${m.name}</button></td>
          <td><${Aliases} aliases=${m.aliases} /></td>
          <td>${m.versions}</td>
          <td>${m.latest == null ? "—" : "v" + m.latest}</td>
          <td><${Monitoring} word=${m.monitoring} /></td>
          <td>${m.monitoring === "not configured" ? null : html`<a href="#/model-monitoring">Monitoring</a>`}</td>
        </tr>`)}</tbody>
      </table>`}<//>
  </section>`;
}
