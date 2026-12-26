// The "quality" screen: key figures, one table of the declared dimensions beside the evidence of the chosen one and the
// action that turns its gap into a spec; then two information-quality ledgers: each delivery's deadline, delay and
// cause, and first-published against revised values per table. Read-only: nothing here runs a check. State is a glyph
// and a word (the evidence word, such as "stale"), never color alone. A figure appears only when a read backs it.
import {
  html, useState, useResource, ResourceView, api, stylesheet, PageHead, Card, Split, KpiRow, Kpi, Table, Tag, Facts,
  Segmented, Behind, atLeast, plural, press,
} from "/static/js/kit.js";

await stylesheet("/static/screens/quality.css");

export const ownsHead = true;

const WORDS = {
  proven: ["ok", "✓"], failing: ["critical", "✕"], stale: ["attention", "!"], missing: ["attention", "!"],
  unread: ["neutral", "?"],
  uncovered: ["attention", "!"], on_time: ["ok", "✓"], pending: ["neutral", "?"], late: ["attention", "!"],
  overdue: ["critical", "✕"],
};

function Word({ state }) {
  const [tone, glyph] = WORDS[state] || ["neutral", "?"];
  return html`<${Tag} tone=${tone} data-test="word" data-word=${state}><span aria-hidden="true">${glyph}</span> ${state.replace("_", " ")}<//>`;
}

const proven = (dim) => dim.evidence.filter((e) => e.state === "proven").length;
const unread = (dim) => dim.evidence.some((e) => e.state === "unread"); // such an evidence may be a pass or a gap
const gapped = (dim) => dim.state !== "proven" && dim.state !== "unread";
const share = (dim) => {
  const n = dim.evidence.length ? atLeast(proven(dim), unread(dim)) : null;
  return n === null ? "—" : `${n}/${dim.evidence.length}`;
};

// The button that captures a spec for one gap; what it answered is kept by the screen, so it survives another row.
function GapSpec({ gap, id, note, setNote, off }) {
  const [own] = useState(press); // the same for two clicks that come before the screen draws again
  const send = async () => {
    const key = (note && note.key) || own; // kept with the gap: asked again after a lost answer, it captures once
    setNote(id, { busy: true, key });
    try {
      const body = { form_key: key, ...(gap.evidence ? { evidence: gap.evidence } : { dimension: gap.dimension }) };
      const done = await api("/api/panels/quality/gap-spec", { method: "POST", body });
      setNote(id, { busy: true, key, ok: true, text: `Captured as spec #${done.spec}.` });
    } catch (error) {
      setNote(id, { key, ok: false, text: error.message });
    }
  };
  if (off) return null; // the card says why, once
  return html`<button type="button" class="btn strong wide" disabled=${Boolean(note && note.busy)} data-test="gap-spec" onClick=${send}>Turn gap into spec</button>
    ${note && note.text ? html`<p role=${note.ok ? "status" : "alert"} data-test="gap-note">${note.text}</p>` : null}`;
}

function Evidence({ item, note, setNote, off }) {
  return html`<article class="evidence" data-test="evidence" data-id=${item.id} data-state=${item.state}>
    <p class="evidence-head"><${Tag} kind>${item.kind}<//> <code>${item.ref}</code>
      ${item.dataset ? html` <span class="chip">${item.dataset}</span>` : null}</p>
    <p class="evidence-head"><${Word} state=${item.state} />
      ${item.overdue ? html` <${Tag} tone="critical" data-test="overdue">overdue<//>` : null}</p>
    <${Facts} items=${[
      ["Observed", item.observed || (item.state === "unread" ? "not read" : "never")],
      ["Source", item.source || "none", { "data-test": "source" }],
      item.reason ? ["Why", item.reason] : null,
    ]} />
    ${item.state === "proven" || item.state === "unread" ? null : html`<div class="gap" data-test="gap" data-kind="evidence" data-id=${item.id}>
      <p><strong>Gap.</strong> The ${item.kind} evidence is ${item.state}${item.overdue ? " and overdue" : ""}.</p>
      <${GapSpec} gap=${{ evidence: item.id }} id=${"evidence:" + item.id} note=${note} setNote=${setNote} off=${off} />
    </div>`}
  </article>`;
}

function Detail({ dim, notes, setNote, off }) {
  // A gap is what offers a spec: with none, there is nothing to explain.
  const offers = !dim.evidence.length || dim.evidence.some((e) => e.state !== "proven" && e.state !== "unread");
  return html`<${Card} data-test="dimension" data-name=${dim.name} data-state=${dim.state}>
    <header><span class="kicker">Dimension</span><h2>${dim.name}</h2><p><${Word} state=${dim.state} /></p></header>
    ${off && offers ? html`<p class="note" data-test="writes-off">${off[0].toUpperCase() + off.slice(1)}</p>` : null}
    ${dim.evidence.map((e) => html`<${Evidence} key=${e.id} item=${e} note=${notes["evidence:" + e.id]} setNote=${setNote} off=${off} />`)}
    ${dim.evidence.length ? null : html`<div class="gap" data-test="gap" data-kind="uncovered">
      <p data-test="uncovered"><strong>Gap.</strong> No evidence is declared for this dimension.</p>
      <${GapSpec} key=${dim.name} gap=${{ dimension: dim.name }} id=${"dimension:" + dim.name} note=${notes["dimension:" + dim.name]} setNote=${setNote} off=${off} />
    </div>`}
  <//>`;
}

// The figures of the two ledgers appear only when the ledger behind them was read.
function Figures({ data }) {
  const total = data.dimensions.length;
  const done = data.dimensions.filter((d) => d.state === "proven").length;
  const partial = data.dimensions.some(unread);
  const open = data.dimensions.filter(gapped).length;
  const skipped = data.ledger_rows_unread > 0; // a row that names no requirement that was read may still be a gap
  const [sure, gaps] = [atLeast(done, partial), atLeast(open, partial || skipped)];
  const items = data.deliveries.unmeasured ? [] : data.deliveries.items;
  const late = items.filter((d) => d.state === "late" || d.state === "overdue").length;
  const uncaused = items.filter((d) => d.uncaused).length;
  const periods = data.revisions.tables.flatMap((t) => t.periods);
  const revised = periods.filter((p) => p.changed).length;
  const seen = atLeast(revised, data.revisions.unreadable > 0); // a row that could not be read may be a revision
  return html`<${KpiRow} data-test="counts">
    ${sure === null ? null : html`<${Kpi} label="Proven dimensions" value=${sure} unit=${`of ${total}`} tone=${done === total && !skipped ? "ok" : undefined}
      text=${skipped ? "every evidence passes in the rows that were read" : "every evidence passes"} />`}
    ${gaps === null ? null : html`<${Kpi} label="Dimensions with a gap" value=${gaps} unit=${`of ${total}`} tone=${open ? "attention" : undefined}
      text=${[(partial || skipped) && !data.gaps.length ? "" : `${partial || skipped ? "at least " : ""}${plural(data.gaps.length, "evidence gap")}`,
        `${plural(data.uncovered.length, "dimension")} without evidence`].filter(Boolean).join(" · ")} />`}
    ${items.length ? html`<${Kpi} label="Deliveries late or overdue" value=${late} unit=${`of ${items.length}`}
      tone=${late ? "critical" : undefined} text=${`${uncaused} without a declared cause`} />` : null}
    ${periods.length && seen !== null ? html`<${Kpi} label="Table periods revised" value=${seen} unit=${`of ${periods.length}`}
      tone=${revised ? "attention" : undefined} text=${`across ${plural(data.revisions.tables.length, "table")}`} />` : null}
  <//>`;
}

function Grid({ data, filter, selected, pick }) {
  const rows = filter === "gaps" ? data.dimensions.filter(gapped) : data.dimensions;
  return html`<${Card} flush data-test="grid" aria-label="Dimension grid">
    ${rows.length ? html`<${Table} rows=${rows} rowKey=${(d) => d.name} selected=${selected} onPick=${pick}
      rowProps=${(d) => ({ "data-test": "grid-row", "data-name": d.name, "data-state": d.state })} columns=${[
        { key: "name", label: "Dimension" },
        { key: "evidence", label: "Evidence", render: (d) => (d.evidence.length
          ? d.evidence.map((e) => html`<span class="ref">${e.kind} <code>${e.ref}</code></span>`)
          : html`<span class="muted">none declared</span>`) },
        { key: "proven", label: "Proven", num: true, render: share },
        { key: "state", label: "State", render: (d) => html`<${Word} state=${d.state} />` },
      ]} />` : html`<p class="pad" data-test="no-gaps">${data.dimensions.some(unread) || data.ledger_rows_unread
      ? "No gap in the evidence that was read." : "Every declared dimension is proven."}</p>`}
    <p class="table-foot">Outcomes ledger: ${data.ledger ? html`<code>${data.ledger}</code>` : "none declared"}${data.ledger_unread
      ? html` · <span data-test="ledger-unread">${data.ledger_unread}, so the evidence it holds is unread</span>` : null}${data.ledger_rows_unread
      ? html` · <span data-test="ledger-rows-unread">${plural(data.ledger_rows_unread, "row")} could not be read</span>` : null}</p>
  <//>`;
}

function percent(value) {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(1)}%`;
}

const published = (value, at, version) => html`${value}<span class="sub">${at}${version === null ? "" : ` · v${version}`}</span>`;

function Revisions({ data }) {
  const rows = data.tables.flatMap((t) => t.periods.map((p) => ({ table: t.table, ...p })));
  return html`<${Card} flush title="Revisions" note="first published against revised" data-test="revisions">
    <p class="pad note">Revision ledger: ${data.ledger ? html`<code>${data.ledger}</code>` : "none declared"}${data.unreadable
      ? html` · <span data-test="unreadable">${data.unreadable} unreadable rows</span>` : null}</p>
    ${rows.length === 0 ? html`<p class="pad" data-test="no-revisions">${data.unread ? `The revision ledger ${data.unread}, so no published value was read.`
      : data.unreadable ? "No published value could be read." : "No published values recorded."}</p>` : html`<${Table} rows=${rows}
      rowKey=${(r) => `${r.table}/${r.period}`}
      rowProps=${(r) => ({ "data-test": "revision", "data-table": r.table, "data-period": r.period, "data-changed": String(r.changed) })}
      columns=${[
        { key: "table", label: "Table", render: (r) => html`<strong>${r.table}</strong>` },
        { key: "period", label: "Period", className: "num" },
        { key: "first", label: "First published", render: (r) => published(r.first, r.first_at, r.first_version) },
        { key: "revised", label: "Revised", render: (r) => published(r.revised, r.revised_at, r.revised_version) },
        { key: "revisions", label: "Revisions", num: true },
        { key: "deviation", label: "Deviation", render: (r) => html`<span data-test="deviation">${r.changed
          ? html`<strong>revised</strong> ${r.deviation}` : "unchanged"}</span>` },
        { key: "relative", label: "Relative", num: true, render: (r) => percent(r.relative) },
      ]} />`}
  <//>`;
}

// Without a milestones file that was read whole no delivery can be judged: the deadlines are listed, the outcome is named as unmeasured and the reason is said.
function Deliveries({ data }) {
  const read = !data.unmeasured;
  const unmeasured = html`<span class="muted">not measured</span>`;
  return html`<${Card} flush title="Deliveries" note="deadline, delay and cause" data-test="deliveries">
    <p class="pad note">Milestone entries: ${data.milestones ? html`<code>${data.milestones}</code>` : "none declared"}${read || !data.milestones ? null
      : html` · <span data-test="unmeasured">${data.unmeasured}</span>`}</p>
    <${Table} rows=${data.items} rowKey=${(d) => `${d.period}/${d.milestone}`}
      rowProps=${(d) => ({ "data-test": "delivery", "data-period": d.period, "data-milestone": d.milestone, "data-state": d.state })}
      columns=${[
        { key: "milestone", label: "Milestone", render: (d) => html`<strong>${d.milestone}</strong><span class="sub">period ${d.period}</span>` },
        { key: "deadline", label: "Deadline", className: "num" },
        { key: "state", label: "State", render: (d) => (read ? html`<${Word} state=${d.state} />` : unmeasured) },
        { key: "delivered", label: "Delivered", render: (d) => (d.delivered
          ? html`<span class="num">${d.delivered}</span><span class="sub">by ${d.author}</span>` : "—") },
        { key: "delay_days", label: "Delay (days)", num: true, render: (d) => (read && d.state !== "pending" ? d.delay_days : "—") },
        { key: "cause", label: "Cause", render: (d) => (read && d.uncaused
          ? html`<${Tag} tone="critical" data-test="uncaused">no cause declared<//>` : d.cause || "—") },
      ]} />
  <//>`;
}

export default function Quality({ panel, view, tick }) {
  const resource = useResource(`/api/panels/${encodeURIComponent(panel.id)}/grid`, tick);
  const [filter, setFilter] = useState("all");
  const [chosen, choose] = useState(null);
  const [notes, setNotes] = useState({});
  const setNote = (id, note) => setNotes((found) => ({ ...found, [id]: note }));
  const data = resource.data;
  const open = data ? data.dimensions.filter(gapped) : [];
  const partial = Boolean(data && (data.dimensions.some(unread) || data.ledger_rows_unread));
  return html`<div class="stack quality" data-test="quality">
    <${PageHead} panel=${panel} view=${view} lead="Each declared quality dimension, the evidence that serves it and what is still missing."
      actions=${data && data.dimensions.length ? html`<${Segmented} label="Dimensions shown" value=${filter} onPick=${setFilter} data-test="filter"
        options=${[["all", "All", data.dimensions.length], ["gaps", "With a gap", atLeast(open.length, partial) ?? undefined]]} />` : null} />
    <${Behind} resources=${[resource]} />
    <${ResourceView} resource=${resource} isEmpty=${(d) => d.dimensions.length === 0} empty="No dimensions declared.">${(d) => {
      const shown = filter === "gaps" ? open : d.dimensions;
      const dim = shown.find((x) => x.name === chosen) || shown.find((x) => x.state !== "proven") || shown[0];
      return html`
        <${Figures} data=${d} />
        <${Split} label="Dimension detail" detail=${dim ? html`<${Detail} dim=${dim} notes=${notes} setNote=${setNote} off=${d.writes_off} />` : null}>
          <${Grid} data=${d} filter=${filter} selected=${dim && dim.name} pick=${choose} />
        <//>
        ${d.deliveries.items.length ? html`<${Deliveries} data=${d.deliveries} />` : null}
        <${Revisions} data=${d.revisions} />`;
    }}<//>
  </div>`;
}
