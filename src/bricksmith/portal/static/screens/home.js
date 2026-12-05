// The "home" screen: a card per panel (state word, waiting count, source), the latest failures and "My queue", the
// merge of every panel's inbox with filters by panel and role and each item's primary action. Data is text, never markup.
import { html, useResource, usePendingReload, ResourceView, useState, StateBadge, Empty, api } from "/static/js/kit.js";

const ROLES = ["viewer", "operator", "approver"];
const FAILURE_KINDS = ["failed-run", "stuck-task"];

function linkStyle() {
  if (document.getElementById("home-screen-css")) return;
  const link = document.createElement("link");
  link.id = "home-screen-css";
  link.rel = "stylesheet";
  link.href = "/static/screens/home.css";
  document.head.appendChild(link);
}

const when = (iso) => (iso ? iso.replace("T", " ").replace("+00:00", " UTC") : "");

function Cards({ panels }) {
  return html`<ul class="home-cards" data-test="cards">${panels.map((p) => html`<li class="home-card" data-card=${p.id}>
    <a class="title" href=${"#/" + encodeURIComponent(p.id)}>${p.title}</a>
    <span><${StateBadge} state=${p.summary.state} />
      ${p.summary.waiting ? html` <span class="count" data-test="waiting" title="waiting for a person">${p.summary.waiting}</span>` : null}</span>
    <span class="line">${p.summary.reason ? "Unavailable: " + p.summary.reason : p.summary.text}</span>
    <span class="source">Source: ${p.summary.source || p.source || "not declared"}</span>
  </li>`)}</ul>`;
}

function Failures({ items, titles }) {
  const latest = items.filter((i) => FAILURE_KINDS.includes(i.kind))
    .sort((a, b) => (b.since || "").localeCompare(a.since || "")).slice(0, 5);
  if (!latest.length) return html`<${Empty} text="No failures reported." />`;
  return html`<ul class="failures" data-test="failures">${latest.map((i) => html`<li data-item=${i.id}>
    <${StateBadge} state=${i.state} />
    <a class="title" href=${i.href || "#/" + i.panel}>${i.title}</a>
    <span class="panel-tag">${titles[i.panel] || i.panel}</span>
    <span class="note">${when(i.since)}</span></li>`)}</ul>`;
}

function Item({ item, titles, readOnly, done }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const action = item.action && item.action.write ? item.action : null;
  const run = async () => {
    setBusy(true);
    setError("");
    try {
      await api(`/api/panels/${encodeURIComponent(item.panel)}/${encodeURIComponent(action.write)}`, { method: "POST", body: action.body || {} });
      done();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  return html`<li data-item=${item.id} data-panel-of=${item.panel}>
    <${StateBadge} state=${item.state} />
    <a class="title" href=${item.href || "#/" + item.panel}>${item.title}</a>
    <span class="panel-tag">${titles[item.panel] || item.panel}</span>
    ${item.role && item.role !== "viewer" ? html`<span class="note" data-test="role">needs ${item.role}</span>` : null}
    <span class="note">${when(item.since)}</span>
    ${action ? html`<button type="button" class="btn btn-small" data-test="item-action" disabled=${busy || readOnly}
      title=${readOnly ? "The portal is read-only." : ""} onClick=${run}>${action.label || action.write}</button>` : null}
    ${error ? html`<span class="action-error" role="alert" data-test="action-error">${error}</span>` : null}
  </li>`;
}

function Queue({ panels, inbox, readOnly }) {
  const [panel, setPanel] = useState("");
  const [role, setRole] = useState("");
  const titles = Object.fromEntries(panels.map((p) => [p.id, p.title]));
  const items = inbox.data ? inbox.data.items : [];
  const shown = items.filter((i) => (!panel || i.panel === panel) && (!role || (i.role || "viewer") === role));
  const named = [...new Set(items.map((i) => i.panel))];
  return html`<section class="card" data-test="queue" aria-labelledby="queue-title">
    <h2 id="queue-title">My queue</h2>
    <div class="filters">
      <label>Panel <select data-test="filter-panel" value=${panel} onChange=${(e) => setPanel(e.target.value)}>
        <option value="">All panels</option>
        ${named.map((id) => html`<option value=${id}>${titles[id] || id}</option>`)}</select></label>
      <label>Role <select data-test="filter-role" value=${role} onChange=${(e) => setRole(e.target.value)}>
        <option value="">Any role</option>
        ${ROLES.map((r) => html`<option value=${r}>${r}</option>`)}</select></label>
      <span class="note" data-test="queue-count">${shown.length} of ${items.length} waiting</span>
    </div>
    <${ResourceView} resource=${inbox} isEmpty=${(d) => !d.items.length} empty="Nothing waits for you.">${() => shown.length
      ? html`<ul class="queue">${shown.map((i) => html`<${Item} key=${i.panel + "/" + i.id} item=${i} titles=${titles} readOnly=${readOnly} done=${inbox.reload} />`)}</ul>`
      : html`<${Empty} text="No item matches the filters." />`}<//>
  </section>`;
}

export default function Home({ panel, tick }) {
  linkStyle();
  const declared = useResource("/api/panels", tick);
  usePendingReload(declared);
  const inbox = useResource("/api/inbox", tick);
  return html`<div class="home" data-test="home">
    <${ResourceView} resource=${declared}>${(data) => {
      const others = data.panels.filter((p) => p.id !== panel.id);
      const titles = Object.fromEntries(others.map((p) => [p.id, p.title]));
      return html`<section class="card" aria-labelledby="cards-title"><h2 id="cards-title">Panels</h2>
          <${Cards} panels=${others} /></section>
        <section class="card" aria-labelledby="failures-title"><h2 id="failures-title">Latest failures</h2>
          ${inbox.data ? html`<${Failures} items=${inbox.data.items} titles=${titles} />` : html`<${Empty} text="Loading…" />`}</section>
        <${Queue} panels=${others} inbox=${inbox} readOnly=${data.read_only} />`;
    }}<//>
  </div>`;
}
