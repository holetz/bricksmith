// The "sessions" screen: Claude Code and OpenCode sessions of the project's checkout and worktrees (read-only).
// Copying a resume command is the only action; state is a word and a glyph, never color alone.
import { html, useState, useResource, ResourceView } from "/static/js/kit.js";

const GLYPH = { active: "▶ active", idle: "◼ idle", ended: "○ ended" };

function ago(epoch) {
  if (!epoch) return "—";
  const s = Math.max(0, Math.round(Date.now() / 1000 - epoch));
  if (s < 90) return `${s}s ago`;
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 129600) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function Copy({ text }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); } catch { window.prompt("Copy the command", text); }
  };
  return html`<button type="button" class="btn btn-small" data-test="copy" title=${text} onClick=${copy}>${done ? "Copied" : "Copy resume"}</button>`;
}

export default function Sessions({ panel, tick }) {
  const [filter, setFilter] = useState("all");
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/list`, tick);
  return html`<section class="card" data-test="sessions">
    <${ResourceView} resource=${data} isEmpty=${(d) => d.sessions.length === 0} empty="No agent sessions found for this project.">${(d) => {
      const rows = d.sessions.filter((s) => filter === "all" || s.state === filter);
      return html`
        <p class="muted" data-test="counts">${d.counts.active} active · ${d.counts.idle} idle · ${d.counts.ended} ended${d.skipped ? ` · ${d.skipped} unreadable skipped` : ""}</p>
        <label>State <select value=${filter} data-test="filter" onChange=${(e) => setFilter(e.target.value)}>
          ${["all", "active", "idle", "ended"].map((v) => html`<option value=${v}>${v}</option>`)}</select></label>
        <table class="table" data-test="table">
          <thead><tr><th>Harness</th><th>Title</th><th>Branch</th><th>State</th><th>Last activity</th><th>Subagents</th><th>Tokens</th><th>Cost</th><th>Actions</th></tr></thead>
          <tbody>${rows.map((s) => html`<tr data-test="session" data-id=${s.id} data-state=${s.state}>
            <td>${s.harness}</td>
            <td>${s.title}<div class="muted"><code>${s.directory}</code></div></td>
            <td>${s.branch || "—"}${s.spec ? html` <span class="chip">spec #${s.spec}</span>` : null}</td>
            <td data-test="state">${GLYPH[s.state] || s.state}</td>
            <td>${ago(s.last_activity)}</td>
            <td>${s.subagents}</td>
            <td>${s.tokens == null ? "—" : s.tokens.toLocaleString()}</td>
            <td>${s.cost == null ? "—" : `$${s.cost.toFixed(2)}`}</td>
            <td>${s.url ? html`<a class="btn btn-small" href=${s.url} target="_blank" rel="noopener">Open in OpenCode</a> ` : null}<${Copy} text=${s.resume} /></td>
          </tr>`)}</tbody>
        </table>`;
    }}<//>
  </section>`;
}
