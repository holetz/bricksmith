// The "quality" screen: the declared quality dimensions as a grid, the evidence behind each with its source, the gaps
// and an action that turns one gap into a spec; then two information-quality measures: first-published against revised
// values per table, and each delivery's deadline, delay and cause. Read-only: nothing here runs a check. State is a glyph and a word
// (the evidence word, such as "stale"), never color alone.
import { html, useState, useResource, ResourceView, api, StateBadge } from "/static/js/kit.js";

const BADGE = { proven: "ok", failing: "critical", stale: "attention", missing: "attention", uncovered: "attention" };

function Word({ state }) {
  return html`<span data-test="word" data-word=${state}><${StateBadge} state=${BADGE[state] || "unknown"} /> <strong>${state}</strong></span>`;
}

function Evidence({ item }) {
  return html`<tr data-test="evidence" data-id=${item.id} data-state=${item.state}>
    <td>${item.kind}</td>
    <td><code>${item.ref}</code>${item.dataset ? html` <span class="chip">${item.dataset}</span>` : null}</td>
    <td><${Word} state=${item.state} />${item.overdue ? html` <span class="chip marker-blocked" data-test="overdue">overdue</span>` : null}</td>
    <td>${item.observed || "—"}</td>
    <td data-test="source">${item.source || "—"}</td>
    <td class="muted">${item.reason || ""}</td>
  </tr>`;
}

function Dimension({ dim }) {
  return html`<section class="card" data-test="dimension" data-name=${dim.name} data-state=${dim.state} aria-label=${"Dimension " + dim.name}>
    <h3>${dim.name} <${Word} state=${dim.state} /></h3>
    ${dim.evidence.length === 0
      ? html`<p class="muted" data-test="uncovered">No evidence is declared for this dimension.</p>`
      : html`<table class="table">
        <thead><tr><th>Kind</th><th>Reference</th><th>State</th><th>Observed</th><th>Source</th><th>Why</th></tr></thead>
        <tbody>${dim.evidence.map((e) => html`<${Evidence} item=${e} />`)}</tbody>
      </table>`}
  </section>`;
}

const DELIVERY = { on_time: "ok", pending: "unknown", late: "attention", overdue: "critical" };

function percent(value) {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(1)}%`;
}

function Revisions({ data }) {
  return html`<section class="card" data-test="revisions" aria-label="Revisions">
    <h3>Revisions: first published against revised</h3>
    <p class="muted">revision ledger: ${data.ledger ? html`<code>${data.ledger}</code>` : "none declared"}${data.unreadable
      ? html` · <span data-test="unreadable">${data.unreadable} unreadable rows</span>` : null}</p>
    ${data.tables.length === 0 ? html`<p data-test="no-revisions">No published values recorded.</p>` : html`<table class="table">
      <thead><tr><th>Table</th><th>Period</th><th>First published</th><th>Revised</th><th>Revisions</th><th>Deviation</th><th>Relative</th></tr></thead>
      <tbody>${data.tables.flatMap((t) => t.periods.map((p) => html`<tr data-test="revision" data-table=${t.table} data-period=${p.period} data-changed=${String(p.changed)}>
        <td>${t.table}</td>
        <td>${p.period}</td>
        <td>${p.first} <span class="muted">${p.first_at}${p.first_version === null ? "" : ` v${p.first_version}`}</span></td>
        <td>${p.revised} <span class="muted">${p.revised_at}${p.revised_version === null ? "" : ` v${p.revised_version}`}</span></td>
        <td>${p.revisions}</td>
        <td data-test="deviation">${p.changed ? html`<strong>revised</strong> ${p.deviation}` : "unchanged"}</td>
        <td>${percent(p.relative)}</td>
      </tr>`))}</tbody>
    </table>`}
  </section>`;
}

function Deliveries({ data }) {
  return html`<section class="card" data-test="deliveries" aria-label="Deliveries">
    <h3>Deliveries: deadline, delay and cause</h3>
    <p class="muted">milestone entries: ${data.milestones ? html`<code>${data.milestones}</code>` : "none declared"}</p>
    <table class="table">
      <thead><tr><th>Period</th><th>Milestone</th><th>Deadline</th><th>State</th><th>Delivered</th><th>Delay (days)</th><th>Cause</th></tr></thead>
      <tbody>${data.items.map((d) => html`<tr data-test="delivery" data-period=${d.period} data-milestone=${d.milestone} data-state=${d.state}>
        <td>${d.period}</td>
        <td>${d.milestone}</td>
        <td>${d.deadline}</td>
        <td><span data-test="word" data-word=${d.state}><${StateBadge} state=${DELIVERY[d.state] || "unknown"} /> <strong>${d.state.replace("_", " ")}</strong></span></td>
        <td>${d.delivered ? html`${d.delivered} <span class="muted">by ${d.author}</span>` : "—"}</td>
        <td>${d.delay_days}</td>
        <td>${d.uncaused ? html`<span class="chip marker-blocked" data-test="uncaused">no cause declared</span>` : d.cause || "—"}</td>
      </tr>`)}</tbody>
    </table>
  </section>`;
}

function GapSpec({ gap }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const send = async () => {
    setBusy(true);
    try {
      const body = gap.evidence ? { evidence: gap.evidence } : { dimension: gap.dimension };
      const done = await api("/api/panels/quality/gap-spec", { method: "POST", body });
      setNote({ ok: true, text: `Captured as spec #${done.spec}.` });
    } catch (error) {
      setNote({ ok: false, text: error.message });
      setBusy(false);
    }
  };
  return html`<span>
    <button type="button" class="btn btn-small" disabled=${busy} data-test="gap-spec" onClick=${send}>Turn gap into spec</button>
    ${note ? html` <span role=${note.ok ? "status" : "alert"} data-test="gap-note">${note.text}</span>` : null}
  </span>`;
}

export default function Quality({ panel, tick }) {
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/grid`, tick);
  return html`<div data-test="quality">
    <${ResourceView} resource=${data} isEmpty=${(d) => d.dimensions.length === 0} empty="No dimensions declared.">${(d) => html`
      <p class="muted" data-test="counts">${d.dimensions.length} dimensions, ${d.gaps.length} evidence gaps, ${d.uncovered.length} uncovered
        · outcomes ledger: ${d.ledger ? html`<code>${d.ledger}</code>` : "none declared"}</p>
      <section class="card" data-test="grid" aria-label="Dimension grid">
        <table class="table">
          <thead><tr><th>Dimension</th><th>State</th><th>Evidence</th><th>Proven</th></tr></thead>
          <tbody>${d.dimensions.map((x) => html`<tr data-test="grid-row" data-name=${x.name} data-state=${x.state}>
            <td>${x.name}</td>
            <td><${Word} state=${x.state} /></td>
            <td>${x.evidence.length}</td>
            <td>${x.evidence.filter((e) => e.state === "proven").length}</td>
          </tr>`)}</tbody>
        </table>
      </section>
      ${d.dimensions.map((x) => html`<${Dimension} dim=${x} />`)}
      <section class="card" data-test="gaps" aria-label="Gaps">
        <h3>Gaps</h3>
        ${d.gaps.length + d.uncovered.length === 0 ? html`<p data-test="no-gaps">Every declared dimension is proven.</p>` : html`<ul>
          ${d.uncovered.map((name) => html`<li data-test="gap" data-kind="uncovered">${name}: no evidence declared
            <${GapSpec} gap=${{ dimension: name }} /></li>`)}
          ${d.gaps.map((g) => html`<li data-test="gap" data-kind="evidence" data-id=${g.id}>${g.dimension}: ${g.kind} <code>${g.ref}</code> is ${g.state}${g.overdue ? " and overdue" : ""}
            <${GapSpec} gap=${{ evidence: g.id }} /></li>`)}
        </ul>`}
      </section>
      <${Revisions} data=${d.revisions} />
      ${d.deliveries.items.length ? html`<${Deliveries} data=${d.deliveries} />` : null}`}<//>
  </div>`;
}
