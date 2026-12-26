// The "models" screen: the registered models of the configured scopes as one table with version tags and a monitoring
// pill, and the chosen model's versions, alias history and review request in the side detail. Read-only over the
// registry: nothing here retrains, promotes or moves an alias. Monitoring state is a word and a glyph, never colour alone.
import { encoded } from "/static/app/js/address.js";
import {
  html, useState, useResource, ResourceView, api, plural, PageHead, Card, Split, Table, Chips, Facts, KpiRow, Kpi, Tag,
  Notice, StateBadge, ErrorState, Behind, atLeast, press, stylesheet,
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
  // One key for each opening of the form and each text in it: sent again it is written once.
  const [formKey, setFormKey] = useState(press);
  const show = () => { setFormKey(press()); setOpen(true); };
  const edit = (value) => { setReason(value); setFormKey(press()); };
  const send = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const answer = await api("/api/panels/models/review", { method: "POST", body: { name, reason, form_key: formKey } });
      done(answer.spec);
      setOpen(false);
      edit("");
    } catch (failure) {
      setError(failure.message);
    }
    setBusy(false);
  };
  return html`<div data-test="review">
    ${open ? html`<form class="capture-form" onSubmit=${send}>
      <label>Why a review? <textarea rows="3" maxlength="2000" value=${reason} data-test="review-reason"
        onInput=${(e) => edit(e.target.value)}></textarea></label>
      <div class="page-actions"><button type="submit" class="btn strong" disabled=${busy} data-test="review-send">Capture review spec</button>
        <button type="button" class="btn" onClick=${() => setOpen(false)}>Cancel</button></div>
    </form>` : html`<button type="button" class="btn strong" data-test="review-open" onClick=${show}>Open review</button>`}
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
        ? moves.map((m) => `${m.from == null ? "—" : "v" + m.from} → v${m.to}`).join(", ") : "no move read"}</li>`)}</ul></div>` : null}`;
}

function Detail({ model, tick, review, refused, off }) {
  const found = useResource(`/api/panels/models/detail?name=${encoded(model.name)}`, tick);
  return html`<${Card} data-test="detail" data-detail=${model.name}>
    <div class="detail-head"><span class="note">${scopeOf(model.name)}</span><h2>${short(model.name)}</h2>
      <${Aliases} aliases=${model.aliases} /></div>
    <${Facts} tiles items=${[
      ["Latest version", model.latest == null ? "—" : "v" + model.latest],
      ["Versions", model.versions],
      ["Monitoring", html`<${Monitoring} word=${model.monitoring} />`],
    ]} />
    ${model.monitoring === OFF ? null : html`<a href="#/model-monitoring" data-test="monitoring-link">Open model monitoring</a>`}
    <${Behind} resources=${[found]} />
    <${ResourceView} resource=${found} empty="No such model.">${(d) => html`<${Versions} found=${d} />`}<//>
    ${off ? html`<p class="note" data-test="writes-off">${off[0].toUpperCase() + off.slice(1)}</p>`
      : review ? html`<${Review} name=${model.name} done=${review} />` : null}
    ${refused ? html`<${ErrorState} error=${refused.error} retry=${refused.retry} />` : null}<//>`;
}

const FILTERS = [["all", "All"], ["critical", "Critical"], ["attention", "Attention"], ["ok", "OK"], ["unknown", "Unknown"]];

function Models({ found, tick, review, refused }) {
  const [filter, setFilter] = useState("all");
  const [picked, setPicked] = useState("");
  const all = found.models;
  const monitored = all.some((m) => m.monitoring !== OFF);
  const count = (word) => all.filter((m) => m.monitoring === word).length;
  const cut = found.truncated;
  // A model with an unknown state may belong under any judged one, so those counts are floors.
  const unjudged = monitored ? count("unknown") : 0;
  const floor = (id) => cut || (unjudged > 0 && !["all", "unknown"].includes(id));
  const figure = (label, n, tone, partial = cut) => {
    const value = atLeast(n, partial);
    return value === null ? null : html`<${Kpi} label=${label} value=${value} tone=${n ? tone : undefined} />`;
  };
  const active = monitored ? filter : "all"; // no chips, no filter: nothing would clear it
  const rows = active === "all" ? all : all.filter((m) => m.monitoring === active);
  const model = rows.find((m) => m.name === picked) || rows.find((m) => m.monitoring === "critical") || rows[0];
  const mayBelong = unjudged && active !== "unknown"
    ? ` ${plural(unjudged, "model")} with no judged monitoring state may belong here.` : "";
  const columns = [
    { key: "name", label: "Model", className: "col-name", render: (m) => html`<span data-test="model-open">${short(m.name)}<span class="sub">${scopeOf(m.name)}</span></span>` },
    { key: "aliases", label: "Version tags", render: (m) => html`<${Aliases} aliases=${m.aliases} />` },
    { key: "versions", label: "Versions", className: "num" },
    { key: "latest", label: "Latest", className: "num", render: (m) => (m.latest == null ? "—" : "v" + m.latest) },
    { key: "monitoring", label: "Monitoring", render: (m) => html`<${Monitoring} word=${m.monitoring} />` },
  ];
  return html`<${KpiRow} data-test="figures">
      ${figure("Registered models", all.length)}
      ${figure("Versions of these models", all.reduce((n, m) => n + m.versions, 0))}
      ${monitored ? html`${figure("Models with critical monitoring", count("critical"), "critical", floor("critical"))}
        ${figure("Models needing attention", count("attention"), "attention", floor("attention"))}` : null}<//>
    ${unjudged ? html`<p class="notice" role="status" data-test="unjudged">${unjudged} of ${plural(all.length, "model")} ${unjudged === 1 ? "has" : "have"} no judged monitoring state:
      the critical, attention and OK counts are floors, and a count of none is left out.</p>` : null}
    ${monitored ? html`<${Chips} label="Filter by monitoring" data-test="filter" value=${active} onPick=${setFilter}
      options=${FILTERS.map(([id, text]) => [id, text, atLeast(id === "all" ? all.length : count(id), floor(id)) ?? undefined])} />` : null}
    <${Split} label="Selected model" detail=${model ? html`<${Detail} key=${model.name} model=${model} tick=${tick} review=${review} refused=${refused} off=${found.writes_off} />` : null}>
      <${Card} flush>
        <${Table} data-test="table" caption="Registered models" columns=${columns} rows=${rows} rowKey=${(m) => m.name}
          selected=${model && model.name} onPick=${setPicked} empty=${`No ${cut ? "listed " : ""}model matches this filter.${mayBelong}`}
          rowProps=${(m) => ({ "data-test": "model", "data-name": m.name })}
          foot=${`${plural(all.length, "model")} ${cut ? "listed from" : "in"} ${found.scopes.join(", ")}${cut ? "; listing truncated: narrow the scopes" : ""}.`} />
      <//>
    <//>`;
}

export default function ModelsScreen({ panel, view, tick }) {
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/list`, tick);
  const portal = useResource("/api/panels", 0); // read once: the mode never changes while the portal runs
  const [notice, setNotice] = useState(null);
  // A read-only portal refuses the write, so it offers no button; until the answer arrives none is shown either.
  const writes = Boolean(portal.data && !portal.data.read_only && (panel.writes || []).includes("review"));
  const refused = !portal.data && portal.error && (panel.writes || []).includes("review")
    ? { error: portal.error, retry: portal.reload } : null;
  const review = writes ? (spec) => setNotice({ kind: "ok", test: "review-note", text: `Review requested as spec #${spec}.` }) : null;
  const monitored = data.data && data.data.monitoring;
  return html`<div class="models stack" data-test="models">
    <${PageHead} panel=${panel} view=${view} lead=${`The registered models of the configured scopes, their versions and aliases. ${(panel.writes || []).includes("review")
      ? "A review request captures a spec; nothing" : "Nothing"} changes in the registry.`}
      actions=${monitored ? html`<a class="btn primary" href="#/model-monitoring">View monitoring</a>` : null} />
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${Behind} resources=${[data]} />
    <${ResourceView} resource=${data} isEmpty=${(d) => d.models.length === 0 && !d.truncated} empty="No registered models in the configured scopes.">
      ${(d) => html`<${Models} found=${d} tick=${tick} review=${review} refused=${refused} />`}<//>
  </div>`;
}
