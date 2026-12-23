// As vistas de uma spec e de Decidir, e as peças que o board e o épico dividem com elas: os links das vistas, o diálogo
// de confirmação, a linha de aviso e o auxiliar de escrita.
import {
  html, useState, useEffect, useRef, api, useResource, ResourceView, Page, Card, Pill, Tag, StepPill, ago, plural,
  shortDate, daysSince,
} from "/static/js/kit.js";
import { Markdown, inline, safeHref } from "/static/screens/tarefas/markdown.js";

const BASE = "/api/panels/tarefas";
export const read = (name, params = {}) => {
  const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  return `${BASE}/${name}${query ? "?" + query : ""}`;
};
export const write = (name, body) => api(`${BASE}/${name}`, { method: "POST", body });
export const viewHref = (view) => "#/tarefas" + (view ? "/" + encodeURIComponent(view) : "");
export const LEVEL_WORD = { story: "Story", feature: "Feature", epic: "Épico" };

// Uma linha dizendo o que aconteceu: "ok" ou "error" (um conflito é um erro com a própria mensagem), sempre em palavras.
export function Notice({ notice, onClose }) {
  if (!notice) return null;
  return html`<div class=${"notice notice-" + notice.kind} role=${notice.kind === "error" ? "alert" : "status"}
      data-test=${notice.test || "notice"}>
    <strong>${notice.kind === "error" ? "Não feito" : "Feito"}</strong> <span>${notice.text}</span>
    ${notice.href ? html`<a href=${notice.href}>Abrir</a>` : null}
    <button type="button" class="btn btn-small" onClick=${onClose} aria-label="Fechar aviso">×</button></div>`;
}

export function toNotice(error) {
  const conflict = error && error.status === 409;
  return { kind: "error", text: (error && error.message) || "A escrita falhou.", test: conflict ? "conflict" : "notice" };
}

// Um modal que pergunta antes de uma escrita; Escape ou Cancelar fecha sem escrever.
export function Dialog({ title, children, onClose, test = "dialog" }) {
  const box = useRef(null);
  useEffect(() => {
    const before = document.activeElement;
    const first = box.current && box.current.querySelector("input, textarea, button.primary");
    if (first) first.focus();
    const keys = (event) => {
      if (event.key === "Escape") { onClose(); return; }
      if (event.key !== "Tab" || !box.current) return;
      const stops = [...box.current.querySelectorAll("input, textarea, select, button")].filter((el) => !el.disabled);
      const edge = event.shiftKey ? stops[0] : stops[stops.length - 1];
      if (document.activeElement === edge) { event.preventDefault(); stops[event.shiftKey ? stops.length - 1 : 0].focus(); }
    };
    window.addEventListener("keydown", keys);
    return () => {
      window.removeEventListener("keydown", keys);
      if (before && before.isConnected && typeof before.focus === "function") before.focus();
    };
  }, []);
  return html`<div class="dialog-backdrop" onClick=${(e) => { if (e.target === e.currentTarget) onClose(); }}>
    <div class="dialog" role="dialog" aria-modal="true" aria-label=${title} data-test=${test} ref=${box}>
      <h2>${title}</h2>${children}</div></div>`;
}

export function Confirm({ text, action, onConfirm, onClose }) {
  const [busy, setBusy] = useState(false);
  const go = async () => { setBusy(true); try { await onConfirm(); } finally { setBusy(false); onClose(); } };
  return html`<${Dialog} title="Confirmar" onClose=${onClose} test="confirm">
    <p>${text}</p>
    <div class="dialog-actions">
      <button type="button" class="btn" onClick=${onClose} data-test="confirm-no">Cancelar</button>
      <button type="button" class="btn primary" onClick=${go} disabled=${busy} data-test="confirm-yes">${action}</button>
    </div><//>`;
}

export function NoteForm({ spec, label, prefix = "", action = "Adicionar nota", onDone }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      await write("note", { spec, text: prefix + text });
      setText("");
      onDone({ kind: "ok", text: `Nota registrada na #${spec}.` });
    } catch (error) {
      onDone(toNotice(error));
    } finally {
      setBusy(false);
    }
  };
  return html`<form class="form" onSubmit=${save} data-test="note-form">
    <label>${label || `Nota para a #${spec}`}<textarea rows="3" value=${text} onInput=${(e) => setText(e.target.value)}
      data-test="note-text" required></textarea></label>
    <div class="dialog-actions"><button type="submit" class="btn" disabled=${busy || !text.trim()} data-test="note-save">${action}</button></div></form>`;
}

const approveText = (spec, title) => `Aprovar a #${spec} "${title}"? O store registra a sua aprovação.`;

// Uma linha de `## Tasks` que a gramática não lê (spec 2563) não conta como tarefa: a tela a mostra, nunca a esconde.
export function Malformed({ lines }) {
  if (!lines || !lines.length) return null;
  return html`<div class="notice notice-error" data-test="malformed"><p>Linhas que não são lidas como task:</p>
    <ul>${lines.map((m) => html`<li><code>linha ${m.line}: ${m.text}</code></li>`)}</ul></div>`;
}

const HEADING = {
  Problem: "Problema", Proposal: "Proposta", "Out of Scope": "Fora do escopo", Impact: "Impacto", Validation: "Critérios de aceite",
  Design: "Desenho", "Alternatives Considered": "Alternativas consideradas", "Open Decisions": "Decisões em aberto", Risks: "Riscos",
  Handoff: "Passagem", Outcome: "Resultado",
};
// As seções de cada aba; uma seção que nenhuma aba nomeia cai em "Desenho".
const TAB_SECTIONS = { impact: ["Impact"], proof: ["Validation", "Outcome", "Handoff"] };
const OVERVIEW = ["Problem", "Proposal", "Tasks"];
const FIRST_TASKS = 8;
const FIRST_FINDINGS = 6;

function Sections({ sections, empty }) {
  const filled = sections.filter((s) => s.body);
  if (!filled.length) return html`<${Card}><p class="muted">${empty}</p><//>`;
  return filled.map((s) => html`<${Card} title=${HEADING[s.heading] || s.heading} key=${s.heading} data-heading=${s.heading}><${Markdown} text=${s.body} level=${3} /><//>`);
}

const taskWord = (task, running) => (task.checked ? ["Feito", "ok"] : task.blocked ? ["Bloqueada", "critical"] : running ? ["Em curso", "accent"] : ["A fazer", "neutral"]);

function Tasks({ spec: s, limit, more }) {
  const done = s.tasks.filter((t) => t.checked).length;
  const next = s.lane === "build" ? s.tasks.findIndex((t) => !t.checked && !t.blocked) : -1;
  const shown = limit ? s.tasks.slice(0, limit) : s.tasks;
  return html`<${Card} title=${s.tasks.length ? `Tasks · ${done} de ${s.tasks.length}` : "Tasks"} data-test="tasks-list">
    ${s.tasks.length ? html`<ul class="rows">${shown.map((t, i) => {
      const [word, tone] = taskWord(t, i === next);
      return html`<li><${Tag} tone=${tone}>${word}<//><span class="grow">${inline(t.text)}</span></li>`;
    })}</ul>` : html`<p class="muted">Nenhuma task ainda.</p>`}
    ${shown.length < s.tasks.length ? html`<p class="sub-head"><button type="button" class="link-btn" onClick=${more}>Ver as ${s.tasks.length} tasks</button></p>` : null}
    <${Malformed} lines=${s.malformedTasks} /><//>`;
}

function Links({ title, items, none }) {
  return html`<div><h3>${title}</h3>${items.length ? html`<ul class="rows">${items.map((d) => html`<li><code>${d.id}</code>
    <a href=${viewHref("spec:" + d.id)}>${d.title || "Sem título"}</a>${d.lane ? html`<${StepPill} step=${d.lane} />` : null}</li>`)}</ul>`
    : html`<p class="note">${none}</p>`}</div>`;
}

function Findings({ spec, limit }) {
  const all = [...spec.decisions.map((text) => ["Decisão", text]), ...spec.discoveries.map((text) => ["Descoberta", text])];
  if (!all.length) return html`<p class="muted">Nenhuma registrada.</p>`;
  return all.slice(0, limit || all.length).map(([kind, text]) => html`<div class="finding" data-test=${kind === "Decisão" ? "decision" : "discovery"}><strong>${kind}</strong> · ${inline(text)}</div>`);
}

function Overview({ spec, onDone, open }) {
  const body = (heading) => (spec.sections.find((s) => s.heading === heading) || {}).body;
  const claim = spec.claimed;
  return html`<div class="columns-2">
    <div class="wide stack">
      <${Card} title="Problema e resultado esperado">
        ${body("Problem") ? html`<${Markdown} text=${body("Problem")} level=${3} />` : html`<p class="muted">O problema ainda não foi escrito.</p>`}
        ${body("Proposal") ? html`<h3 class="sub-head">Resultado esperado</h3><${Markdown} text=${body("Proposal")} level=${3} />` : null}
        ${body("Validation") ? html`<h3 class="sub-head">Critérios de aceite</h3><${Markdown} text=${body("Validation")} level=${3} />` : null}<//>
      <${Card} title="Dependências"><div class="split">
        <${Links} title="Depende de" items=${spec.depends_on} none="Não depende de outra spec." />
        <${Links} title="Quem espera por esta" items=${spec.dependents} none="Nenhuma spec espera por esta." /></div><//>
      <${Tasks} spec=${spec} limit=${FIRST_TASKS} more=${() => open("tasks")} />
    </div>
    <aside class="narrow stack">
      ${claim ? html`<${Card} title="Sessão do agente" note=${html`<${Pill} tone="accent">Ativa<//>`}><p data-test="claimed">Reservada por <strong>${claim}</strong>.</p><//>` : null}
      <${Card} title="Decisões e descobertas" data-test="findings"><${Findings} spec=${spec} limit=${FIRST_FINDINGS} />
        ${spec.decisions.length + spec.discoveries.length > FIRST_FINDINGS ? html`<p class="sub-head"><button type="button" class="link-btn" onClick=${() => open("decisions")}>Ver todas</button></p>` : null}<//>
      <${Card}><div class="numbers">
        <div><span>Idade</span><strong>${spec.age_days === null ? "—" : `${spec.age_days} d`}</strong></div>
        <div><span>Tasks</span><strong>${spec.tasks.filter((t) => t.checked).length}/${spec.tasks.length}</strong></div>
        <div><span>Decisões</span><strong>${spec.decisions.length}</strong></div>
        <div><span>Complexidade</span><strong>${spec.complexity || "—"}</strong></div></div><//>
      ${spec.writable && spec.phase === "plans" ? html`<${Card}><${NoteForm} spec=${spec.id} onDone=${onDone} /><//>` : null}
      <code class="command" data-test="view-cli">${spec.cli}</code>
    </aside></div>`;
}

const RECORD = {
  priority: "Prioridade", refined: "Refinada", approved: "Aprovada", branch: "Branch", pr: "Pull request", reviewed: "Revisada", merge: "Merge",
  run: "Rodada", swept: "Varredura", released: "Publicada", outcome: "Resultado", buildCost: "Custo da construção",
};

function History({ records }) {
  const rows = Object.entries(records).map(([name, value]) => {
    const fields = value && typeof value === "object" ? Object.entries(value).filter(([k, v]) => k !== "date" && v !== null && v !== "") : [["", value]];
    return { name, date: (value && value.date) || "", text: fields.map(([k, v]) => `${k ? k + ": " : ""}${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ") };
  }).sort((a, b) => (a.date || "9999").localeCompare(b.date || "9999"));
  return html`<${Card} title="Histórico" note="os registros que o store guarda desta spec" flush>
    ${rows.length ? html`<div class="scroll-x"><table class="table" data-test="records"><thead><tr><th>Data</th><th>Registro</th><th>Conteúdo</th></tr></thead>
      <tbody>${rows.map((r) => html`<tr><td class="num">${shortDate(r.date) || "—"}</td><td><strong>${RECORD[r.name] || r.name}</strong></td><td>${r.text || "—"}</td></tr>`)}</tbody></table></div>`
      : html`<p class="lane-empty">Nenhum registro ainda.</p>`}<//>`;
}

function Decision({ spec, onApprove, onNote }) {
  if (!spec.waiting) return null;
  const approval = spec.waiting.kind === "approval";
  return html`<section class="decision" data-test="decision"><div class="decision-text"><div class="kicker">Espera a sua decisão</div>
      <strong>${approval ? "Aprovar o desenho e liberar a execução?" : "O que destrava esta spec?"}</strong>
      <p>${approval ? `O desenho está completo, com ${plural(spec.tasks.length, "task", "tasks")}. A aprovação fica registrada no store.` : `A spec está ${spec.waiting.reason}.`}</p></div>
    ${spec.writable ? html`<div class="page-actions">
      ${approval && spec.can_approve ? html`<button type="button" class="btn primary" data-test="approve" onClick=${onApprove}>Aprovar</button>` : null}
      <button type="button" class=${"btn" + (approval ? "" : " primary")} data-test="ask-change" onClick=${onNote}>${approval ? "Pedir mudança" : "Registrar a decisão"}</button></div>` : null}
  </section>`;
}

function Trail({ steps }) {
  const word = { done: "feita", current: "atual", todo: "por vir" };
  return html`<ol class="trail" data-test="trail" aria-label="Etapas">${steps.map((s) => html`<li class=${"step-" + s.state} data-step=${s.step}
    aria-current=${s.state === "current" ? "step" : undefined}><strong>${s.title}<span class="sr-only"> (${word[s.state]})</span></strong>
    <span>${/^\d{4}-/.test(s.note) ? shortDate(s.note) : s.note || "—"}</span></li>`)}</ol>`;
}

// ---- uma spec --------------------------------------------------------------------------------------------------

export function SpecView({ id, tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState("");
  const [tab, setTab] = useState("overview");
  const spec = useResource(read("spec", { id }), tick);
  const done = (n) => { setNotice(n); setAsking(""); spec.reload(); };
  const s = spec.data;
  const crumbs = [{ text: "Specs" }, { text: "Board", href: viewHref("board") },
    ...(s && s.epic ? [{ text: s.epic.title, href: viewHref("epic:" + s.epic.id) }] : []), { text: `Spec ${id}` }];
  const approve = async () => {
    try { await write("approve", { spec: id }); done({ kind: "ok", text: `#${id} aprovada.` }); } catch (e) { done(toNotice(e)); }
  };
  return html`<div class="page" data-test="spec-view"><${Page} crumbs=${crumbs}>
    <${ResourceView} resource=${spec}>${() => {
      const named = [...OVERVIEW, ...Object.values(TAB_SECTIONS).flat()];
      const of = (key) => s.sections.filter((x) => (key === "design" ? !named.includes(x.heading) : TAB_SECTIONS[key].includes(x.heading)));
      const tabs = [["overview", "Visão geral"], ["tasks", `Tasks (${s.tasks.length})`], ["impact", "Impacto"], ["design", "Desenho"],
        ["decisions", `Decisões (${s.decisions.length + s.discoveries.length})`], ["proof", "Evidências"], ["history", "Histórico"]];
      return html`
      <${Card} class="card spec-head">
        <div class="badges"><${Tag} tone="dark" data-test="spec-level">${(LEVEL_WORD[s.level] || "Spec").toUpperCase()}<//>${s.tags.map((t) => html`<${Tag} tone="outline">${t}<//>`)}<code class="muted">${s.id}</code>
          <${StepPill} step=${s.waiting && s.waiting.kind === "decision" ? "blocked" : s.lane} prefix="Etapa · " />
          ${s.epic ? html`<${Pill} class="pill tone-neutral wrap">Épico · ${s.epic.title}<//>` : null}
          ${(s.features || []).map((id) => html`<${Pill}>Feature · #${id}<//>`)}
          ${s.loose ? html`<${Pill} data-test="loose">${s.loose}<//>` : null}
          ${s.rank ? html`<${Pill}>Prioridade ${s.rank} de ${s.open}<//>` : null}</div>
        <h1 data-test="spec-title">${s.title}</h1>
        <div class="spec-facts">
          ${s.team ? html`<span>Time <strong>${s.team}</strong></span>` : null}
          <span>Responsável <strong>${s.assignee || "ninguém"}</strong></span>
          ${s.links.branch ? html`<span>Ramo <code data-test="branch">${s.links.branch}</code></span>` : null}
          ${s.links.pr ? html`<span>PR <a href=${safeHref(s.links.pr)} target="_blank" rel="noopener noreferrer" data-test="pr-link">#${s.links.pr_number || "aberto"}</a></span>` : null}
          <span>Criada ${ago(s.age_days)}</span>
          ${s.due ? html`<span>Prazo <strong>${shortDate(s.due)}</strong></span>` : null}
          ${!s.ready && s.missing.length ? html`<span>Faltam ${s.missing.map((m) => HEADING[m] || m).join(", ")}</span>` : null}
        </div>
        <${Trail} steps=${s.trail} /><//>
      <${Decision} spec=${s} onApprove=${() => setAsking("approve")} onNote=${() => setAsking("note")} />
      <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
      <div class="tabs" role="tablist" aria-label="Seções da spec">${tabs.map(([key, label]) => html`<button type="button" role="tab" id=${"tab-" + key}
        aria-selected=${tab === key} aria-controls="tab-panel" data-tab=${key} onClick=${() => setTab(key)}>${label}</button>`)}</div>
      <div class="stack" role="tabpanel" id="tab-panel" aria-labelledby=${"tab-" + tab}>
        ${tab === "overview" ? html`<${Overview} spec=${s} onDone=${done} open=${setTab} />` : null}
        ${tab === "tasks" ? html`<${Tasks} spec=${s} />` : null}
        ${tab === "impact" ? html`<${Sections} sections=${of("impact")} empty="O impacto ainda não foi escrito." />` : null}
        ${tab === "design" ? html`<${Sections} sections=${of("design")} empty="O desenho ainda não foi escrito." />` : null}
        ${tab === "decisions" ? html`<${Card} title="Decisões e descobertas"><${Findings} spec=${s} /><//>` : null}
        ${tab === "proof" ? html`<${Sections} sections=${of("proof")} empty="Nenhuma evidência registrada ainda." />` : null}
        ${tab === "history" ? html`<${History} records=${s.records} />` : null}
      </div>
      ${asking === "approve" ? html`<${Confirm} text=${approveText(s.id, s.title)} action="Aprovar" onClose=${() => setAsking("")} onConfirm=${approve} />` : null}
      ${asking === "note" ? html`<${Dialog} title=${s.waiting && s.waiting.kind === "approval" ? "Pedir mudança" : "Registrar a decisão"} onClose=${() => setAsking("")} test="ask-note">
        <${NoteForm} spec=${s.id} action="Registrar" onDone=${done} label=${s.waiting && s.waiting.kind === "approval" ? "O que precisa mudar antes de aprovar" : "O que foi decidido"}
          prefix=${s.waiting && s.waiting.kind === "approval" ? "mudança pedida: " : "decision: "} /><//>` : null}`;
    }}<//><//></div>`;
}

// ---- Decidir ---------------------------------------------------------------------------------------------------

export function DecideView({ tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [noting, setNoting] = useState("");
  const decide = useResource(read("decide"), tick);
  const done = (n) => { setNotice(n); setNoting(""); decide.reload(); };
  const approve = async () => {
    try { await write("approve", { spec: asking.spec }); done({ kind: "ok", text: `#${asking.spec} aprovada.` }); } catch (e) { done(toNotice(e)); }
  };
  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: "Board", href: viewHref("board") }, { text: "Decidir" }]} title="Decidir"
      lead="As specs prontas que esperam a sua aprovação e as bloqueadas que esperam uma decisão.">
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${decide} isEmpty=${(d) => !d.items.length} empty="Nada espera uma decisão.">${(d) => html`
      <${Card} flush data-test="decide-view"><ul class="queue">${d.items.map((item) => html`<li data-spec=${item.spec} data-kind=${item.kind} key=${item.spec}>
        <${Tag} tone=${item.kind === "approval" ? "accent" : "critical"}>${item.kind === "approval" ? "Aprovar" : "Decidir"}<//>
        <div class="queue-text"><a href=${viewHref("spec:" + item.spec)}>${item.title}</a><span class="note">#${item.spec} · ${item.reason}</span></div>
        <span class="note">${ago(daysSince(item.since))}</span>
        ${d.writable ? html`<span class="page-actions">
          <button type="button" class="btn btn-small" data-test="decide-note" aria-expanded=${noting === item.spec} onClick=${() => setNoting(noting === item.spec ? "" : item.spec)}>Nota</button>
          ${d.can_approve && item.actions.includes("approve") ? html`<button type="button" class="btn btn-small btn-accent" data-test="decide-approve"
            onClick=${() => setAsking(item)}>Aprovar</button>` : null}</span>` : null}
        ${noting === item.spec ? html`<div class="queue-note"><${NoteForm} spec=${item.spec} onDone=${done} /></div>` : null}
      </li>`)}</ul><//>
      ${asking ? html`<${Confirm} text=${approveText(asking.spec, asking.title)} action="Aprovar" onClose=${() => setAsking(null)} onConfirm=${approve} />` : null}`}<//><//>`;
}
