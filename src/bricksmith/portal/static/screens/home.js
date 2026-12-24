// The "home" screen: a greeting with what waits, the key figures of the panels with something to say, "My queue" (the
// merge of every panel's inbox, one primary action per row) and the latest failures. Data is text, never markup.
import {
  html, useResource, usePendingReload, useState, ResourceView, Breadcrumb, Card, Split, KpiRow, Kpi, StateBadge, Tag,
  Segmented, Select, Empty, Loading, Behind, Unread, api, readAgain, ago, atLeast, plural, route, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/home.css");

export const ownsHead = true;

const ROLES = ["viewer", "operator", "approver"];
const FAILURE_KINDS = ["failed-run", "stuck-task"];
const FIGURES = 5;
const FAILURES = 6;
// The order of "something to say": the heaviest state first, then what waits, then the navigation order. What nobody could
// read comes before what is well.
const RANK = { critical: 0, attention: 1, running: 2, unknown: 3, ok: 4 };
const TONES = { critical: "critical", attention: "attention" };

const when = (iso) => (iso ? iso.replace("T", " ").replace("+00:00", " UTC") : "");
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// The time for an item of today, else its day; an item without a moment shows nothing.
function moment(iso) {
  if (!iso) return "";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const today = at.toDateString() === new Date().toDateString();
  return today && iso.includes("T") ? at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
    : at.toLocaleDateString("en-GB", { day: "2-digit", month: "short", timeZone: iso.includes("T") ? undefined : "UTC" });
}

// How many items wait, from an inbox read whole (`partial` false) or in part: a part never says that nothing waits.
function waits(waiting, partial) {
  if (waiting === null) return "";
  if (!waiting) return partial ? " · what waits for you could not be read in full" : " · nothing waits for you";
  return ` · ${atLeast(waiting, partial)} ${waiting === 1 ? "item waits" : "items wait"} for you`;
}

function Head({ waiting, partial, role, onRole }) {
  const now = new Date();
  const hour = now.getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const day = now.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  return html`<${Breadcrumb} items=${[{ text: "Home" }]} />
    <header class="page-head">
      <div class="page-title"><h1>${greeting}</h1><p data-test="greeting-line">${day}${waits(waiting, partial)}</p></div>
      <${Segmented} label="Filter the queue by role" data-test="filter-role" value=${role} onPick=${onRole}
        options=${[["", "Any role"], ...ROLES.map((r) => [r, capital(r)])]} />
    </header>`;
}

// The panels with no figure of their own, counted by state, each a link to its screen.
function Others({ panels }) {
  if (!panels.length) return null;
  const states = Object.keys(RANK).map((state) => [state, panels.filter((p) => p.summary.state === state)]).filter(([, found]) => found.length);
  return html`<div class="others" data-test="others"><strong>${plural(panels.length, "more panel")}</strong>
    ${states.map(([state, found]) => html`<span key=${state} data-others=${state}>${found.length} <${StateBadge} state=${state} /> ${found.map((p, i) => html`${i ? ", " : ""}<a
      href=${route(p.id)}>${p.title}${p.summary.waiting ? ` (${p.summary.waiting} waiting)` : ""}</a>`)}</span>`)}</div>`;
}

function Figures({ panels }) {
  const ranked = panels.map((p, at) => [p, at])
    .sort(([a, i], [b, j]) => RANK[a.summary.state] - RANK[b.summary.state] || b.summary.waiting - a.summary.waiting || i - j)
    .map(([p]) => p);
  const shown = ranked.slice(0, FIGURES);
  if (!shown.length) return null;
  return html`<section aria-labelledby="figures-title"><h2 id="figures-title" class="sr-only">Key figures</h2>
    <${KpiRow} data-test="cards">${shown.map((p) => {
      const { state, waiting, reason, text, source } = p.summary;
      return html`<${Kpi} key=${p.id} data-card=${p.id} href=${"#/" + encodeURIComponent(p.id)} label=${p.title}
        value=${waiting ? html`<span data-test="waiting">${waiting}</span>` : html`<${StateBadge} state=${state} />`}
        unit=${waiting ? html`waiting <${StateBadge} state=${state} />` : null} tone=${TONES[state]}
        text=${reason ? "Unavailable: " + reason : text} source=${source || p.source || "not declared"} />`;
    })}<//><${Others} panels=${ranked.slice(FIGURES)} /></section>`;
}

function Item({ item, titles, readOnly, done }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const action = item.action && item.action.write ? item.action : null;
  const href = item.href || "#/" + item.panel;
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
  const context = [titles[item.panel] || item.panel, item.state, item.role && item.role !== "viewer" ? "needs " + item.role : ""];
  return html`<li data-item=${item.id} data-panel-of=${item.panel}>
    <${Tag} kind tone=${TONES[item.state] || "neutral"}>${capital((item.kind || item.state).replaceAll("-", " "))}<//>
    <div class="row-text"><a class="title" href=${href}>${item.title}</a>
      <span class="context">${context.filter(Boolean).join(" · ")}</span></div>
    <span class="age" title=${when(item.since)}>${ago(item.since)}</span>
    ${action ? html`<button type="button" class="btn btn-small act" data-test="item-action" disabled=${busy || readOnly}
        title=${readOnly ? "The portal is read-only." : ""} onClick=${run}>${action.label || action.write}</button>`
      : html`<a class="btn btn-small act" data-test="item-open" href=${href} aria-label=${"Open " + item.title}>Open</a>`}
    ${error ? html`<span class="action-error" role="alert" data-test="action-error">${error}</span>` : null}
  </li>`;
}

function Queue({ titles, inbox, partial, readOnly, role }) {
  const [panel, setPanel] = useState("");
  const { items, unread } = inbox.data || { items: [], unread: [] };
  const shown = items.filter((i) => (!panel || i.panel === panel) && (!role || (i.role || "viewer") === role));
  const named = [...new Set(items.map((i) => i.panel))];
  return html`<${Card} flush title="My queue" data-test="queue"
    note=${inbox.data ? html`<span data-test="queue-count">${shown.length} of ${items.length} ${partial ? "read" : "waiting"}</span> · most severe first` : null}
    actions=${html`<${Select} label="Panel" data-test="filter-panel" value=${panel} onPick=${setPanel} all="All panels"
      options=${named.map((id) => [id, titles[id] || id])} />`}>
    <${Behind} resources=${[inbox]} />
    <${Unread} items=${unread.map((u) => ({ ...u, href: route(u.panel) }))} what="panel" retry=${readAgain} />
    <${ResourceView} resource=${inbox} isEmpty=${(d) => !d.items.length && !partial} empty="Nothing waits for you.">${() => shown.length
      ? html`<ul class="queue">${shown.map((i) => html`<${Item} key=${i.panel + "/" + i.id} item=${i} titles=${titles} readOnly=${readOnly} done=${inbox.reload} />`)}</ul>`
      : html`<${Empty} text=${!items.length ? "No item was read." : partial ? "No item that was read matches the filters." : "No item matches the filters."} />`}<//>
  <//>`;
}

function Failures({ inbox, partial, titles }) {
  if (!inbox.data) return inbox.error ? html`<${Empty} text="The failures could not be read." />` : html`<${Loading} cards=${0} />`;
  const latest = inbox.data.items.filter((i) => FAILURE_KINDS.includes(i.kind))
    .sort((a, b) => (b.since || "").localeCompare(a.since || "")).slice(0, FAILURES);
  const missing = partial ? html`<p class="note" data-test="failures-partial">Not everything could be read, so a failure may be missing here.</p>` : null;
  if (!latest.length) return missing || html`<${Empty} text="No failures reported." />`;
  return html`${missing}<ul class="failures" data-test="failures">${latest.map((i) => html`<li data-item=${i.id}>
    <span class="at" title=${when(i.since)}>${moment(i.since)}</span>
    <span class=${"dot dot-" + i.state} aria-hidden="true"></span>
    <span class="row-text"><a class="title" href=${i.href || "#/" + i.panel}>${i.title}</a>
      <span class="context">${titles[i.panel] || i.panel} · ${i.state}</span></span></li>`)}</ul>`;
}

export default function Home({ panel, tick }) {
  const declared = useResource("/api/panels", tick);
  usePendingReload(declared);
  const inbox = useResource("/api/inbox", tick);
  const [role, setRole] = useState("");
  // Some panel did not answer, or the last read failed and what is shown is an older one.
  // An item of kind "unread" says that part of a panel was not read: it is listed, and never counted as waiting.
  const items = inbox.data ? inbox.data.items : [];
  const waiting = items.filter((i) => i.kind !== "unread").length;
  const partial = Boolean(inbox.error || (inbox.data && (inbox.data.unread.length || waiting < items.length)));
  return html`<div class="home" data-test="home">
    <${Head} waiting=${inbox.data ? waiting : null} partial=${partial} role=${role} onRole=${setRole} />
    <${ResourceView} resource=${declared}>${(data) => {
      const others = data.panels.filter((p) => p.id !== panel.id);
      const titles = Object.fromEntries(others.map((p) => [p.id, p.title]));
      return html`<${Behind} resources=${[declared]} /><${Figures} panels=${others} />
        <${Split} label="Latest failures" detail=${html`<${Card} title="Latest failures"><${Failures} inbox=${inbox} partial=${partial} titles=${titles} /><//>`}>
          <${Queue} titles=${titles} inbox=${inbox} partial=${partial} readOnly=${data.read_only} role=${role} />
        <//>`;
    }}<//>
  </div>`;
}
