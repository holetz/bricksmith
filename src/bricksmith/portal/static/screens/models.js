// The "models" screen: the registered models of the configured scopes as one table with version tags and a monitoring
// pill, and the chosen model's versions, alias history and review request in the side detail. Read-only over the
// registry: nothing here retrains, promotes or moves an alias. Monitoring state is a word and a glyph, never colour alone.
import {
  html, useState, useResource, ResourceView, api, plural, PageHead, Card, Split, Table, Chips, Facts, KpiRow, Kpi, Tag,
  Notice, StateBadge, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/models.css");

export const ownsHead = true;

const MONITORING = ["critical", "attention", "ok", "unknown"];
const OFF = "not configured";

function Monitoring({ word }) {
  return MONITORING.includes(word)
    ? html`<${StateBadge} state=${word} />`
    : html`<span class="note" data-test="monitoring-none">${word}</span>`;
}

function Aliases({ aliases }) {
  const names = Object.keys(aliases);
  return names.length
    ? html`<span class="tags">${names.map((a) => html`<${Tag} kind tone=${a === "champion" ? "strong" : "neutral"} data-test="alias">${a} → v${aliases[a]}<//>`)}</span>`
    : html`<span class="note">no alias</span>`;
}

// A model's short name, with the catalog.schema it sits in.
const short = (name) => name.slice(name.lastIndexOf(".") + 1);
const scopeOf = (name) => name.slice(0, name.lastIndexOf("."));

function Review({ name, done }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const send = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const answer = await api("/api/panels/models/review", { method: "POST", body: { name, reason } });
      done(answer.spec);
      setOpen(false);
      setReason("");
    } catch (failure) {
      setError(failure.message);
    }
    setBusy(false);
  };
  return html`<div data-test="review">
    ${open ? html`<form class="capture-form" onSubmit=${send}>
      <label>Why a review? <textarea rows="3" maxlength="2000" value=${reason} data-test="review-reason"
        onInput=${(e) => setReason(e.target.value)}></textarea></label>
      <div class="page-actions"><button type="submit" class="btn strong" disabled=${busy} data-test="review-send">Capture review spec</button>
        <button type="button" class="btn" onClick=${() => setOpen(false)}>Cancel</button></div>
    </form>` : html`<button type="button" class="btn strong" data-test="review-open" onClick=${() => setOpen(true)}>Open review</button>`}
    ${error ? html`<p class="ink-critical" role="alert" data-test="review-error">${error}</p>` : null}
  </div>`;
}

function Versions({ found }) {
  return html`<div><h3>${plural(found.versions.length, "version")}</h3>
      <ul class="versions" data-test="versions">${found.versions.map((v) => html`<li key=${v.version} data-test="version" data-version=${v.version}>
        <div class="line"><strong>v${v.version}</strong><span class="note">${v.state}</span>
          ${v.aliases.map((a) => html`<${Tag} kind tone=${a === "champion" ? "strong" : "neutral"}>${a}<//>`)}</div>
        <span class="note">run <code>${v.run_id}</code></span>
        ${v.events.map((e) => html`<span class="note" data-test="event">${e.action || "event"} ${e.alias ? "(" + e.alias + ") " : ""}${e.from == null ? "" : "v" + e.from + " → "}v${e.to}${e.at ? " · " + e.at : ""}${e.reason ? ": " + e.reason : ""}</span>`)}
      </li>`)}</ul></div>
    ${Object.keys(found.history).length ? html`<div><h3>Alias history</h3>
      <ul class="history" data-test="history">${Object.entries(found.history).map(([alias, moves]) => html`<li key=${alias}>${alias}: ${moves.length
        ? moves.map((m) => `${m.from == null ? "—" : "v" + m.from} → v${m.to}`).join(", ") : "no recorded move"}</li>`)}</ul></div>` : null}`;
}

function Detail({ model, tick, review }) {
  const found = useResource(`/api/panels/models/detail?name=${encodeURIComponent(model.name)}`, tick);
  return html`<${Card} data-test="detail" data-detail=${model.name}>
    <div class="detail-head"><span class="note">${scopeOf(model.name)}</span><h2>${short(model.name)}</h2>
      <${Aliases} aliases=${model.aliases} /></div>
    <${Facts} tiles items=${[
      ["Latest version", model.latest == null ? "—" : "v" + model.latest],
      ["Versions", model.versions],
      ["Monitoring", html`<${Monitoring} word=${model.monitoring} />`],
    ]} />
    ${model.monitoring === OFF ? null : html`<a href="#/model-monitoring" data-test="monitoring-link">Open model monitoring</a>`}
    <${ResourceView} resource=${found} empty="No such model.">${(d) => html`<${Versions} found=${d} />`}<//>
    ${review ? html`<${Review} name=${model.name} done=${review} />` : null}<//>`;
}

const FILTERS = [["all", "All"], ["critical", "Critical"], ["attention", "Attention"], ["ok", "OK"], ["unknown", "Unknown"]];

function Models({ found, tick, review }) {
  const [filter, setFilter] = useState("all");
  const [picked, setPicked] = useState("");
  const all = found.models;
  const monitored = all.some((m) => m.monitoring !== OFF);
  const count = (word) => all.filter((m) => m.monitoring === word).length;
  const rows = filter === "all" ? all : all.filter((m) => m.monitoring === filter);
  const model = rows.find((m) => m.name === picked) || rows.find((m) => m.monitoring === "critical") || rows[0];
  const columns = [
    { key: "name", label: "Model", className: "col-name", render: (m) => html`<span data-test="model-open">${short(m.name)}<span class="sub">${scopeOf(m.name)}</span></span>` },
    { key: "aliases", label: "Version tags", render: (m) => html`<${Aliases} aliases=${m.aliases} />` },
    { key: "versions", label: "Versions", className: "num" },
    { key: "latest", label: "Latest", className: "num", render: (m) => (m.latest == null ? "—" : "v" + m.latest) },
    { key: "monitoring", label: "Monitoring", render: (m) => html`<${Monitoring} word=${m.monitoring} />` },
  ];
  return html`<${KpiRow} data-test="figures">
      <${Kpi} label="Registered models" value=${all.length} />
      <${Kpi} label="Versions of these models" value=${all.reduce((n, m) => n + m.versions, 0)} />
      ${monitored ? html`<${Kpi} label="Models with critical monitoring" value=${count("critical")} tone=${count("critical") ? "critical" : undefined} />
        <${Kpi} label="Models needing attention" value=${count("attention")} tone=${count("attention") ? "attention" : undefined} />` : null}<//>
    ${monitored ? html`<${Chips} label="Filter by monitoring" data-test="filter" value=${filter} onPick=${setFilter}
      options=${FILTERS.map(([id, text]) => [id, text, id === "all" ? all.length : count(id)])} />` : null}
    <${Split} label="Selected model" detail=${model ? html`<${Detail} key=${model.name} model=${model} tick=${tick} review=${review} />` : null}>
      <${Card} flush>
        <${Table} data-test="table" caption="Registered models" columns=${columns} rows=${rows} rowKey=${(m) => m.name}
          selected=${model && model.name} onPick=${setPicked} empty="No model matches this filter."
          rowProps=${(m) => ({ "data-test": "model", "data-name": m.name })}
          foot=${`${plural(all.length, "model")} in ${found.scopes.join(", ")}${found.truncated ? "; listing truncated: narrow the scopes" : ""}.`} />
      <//>
    <//>`;
}

export default function ModelsScreen({ panel, view, tick }) {
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/list`, tick);
  const portal = useResource("/api/panels", 0); // read once: the mode never changes while the portal runs
  const [notice, setNotice] = useState(null);
  // A read-only portal refuses the write, so it offers no button; until the answer arrives none is shown either.
  const writes = Boolean(portal.data && !portal.data.read_only && (panel.writes || []).includes("review"));
  const review = writes ? (spec) => setNotice({ kind: "ok", test: "review-note", text: `Review requested as spec #${spec}.` }) : null;
  const monitored = data.data && data.data.monitoring;
  return html`<div class="models stack" data-test="models">
    <${PageHead} panel=${panel} view=${view} lead="The registered models of the configured scopes, their versions and aliases. A review request captures a spec; nothing changes in the registry."
      actions=${monitored ? html`<a class="btn primary" href="#/model-monitoring">View monitoring</a>` : null} />
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${data} isEmpty=${(d) => d.models.length === 0} empty="No registered models in the configured scopes.">
      ${(d) => html`<${Models} found=${d} tick=${tick} review=${review} />`}<//>
  </div>`;
}
