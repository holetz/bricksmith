// As vistas de uma spec e de Esperando, e as peças que o board e o épico dividem com elas: os links das vistas, o diálogo
// de confirmação, a linha de aviso e o auxiliar de escrita.
import {
  html, useState, api, useResource, ResourceView, NotRead, Page, Card, Pill, Tag, TypeTag, LevelTag, StepPill, Dialog, LEVEL_WORD, ago,
  plural, shortDate, dayMonth, longDate, daysSince, NotesCard, Effort, minutesText, NO_BASIS, FormDialog, writeNote, may, RoleNote,
} from "/static/js/kit.js";
import { Markdown, inline, safeHref } from "/static/screens/tarefas/markdown.js";

const BASE = "/api/panels/tarefas";
export const read = (name, params = {}) => {
  const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  return `${BASE}/${name}${query ? "?" + query : ""}`;
};
export const write = (name, body) => api(`${BASE}/${name}`, { method: "POST", body });
export const viewHref = (view) => "#/tarefas" + (view ? "/" + encodeURIComponent(view) : "");
export { Dialog, LEVEL_WORD };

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

// `wait` com uma nota é uma pergunta: o texto responde essa nota em vez de virar descoberta. A recusa fica no formulário,
// com o texto: `onDone` é só do sucesso, e `onStale` relê a tela quando o store mudou (409) sem fechar nada.
export function NoteForm({ spec, wait, label, prefix = "", action, onDone, onStale }) {
  const note = wait && wait.note;
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(null);
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    setRefused(null);
    try {
      let said = `Descoberta registrada na #${spec}.`;
      if (note) {
        const kind = ["spec", "milestone", "project"].find((k) => wait[k]);
        const sent = await writeNote("message", { kind, id: wait[kind], subject: wait.subject, text, reply: note });
        said = sent.agent ? "Resposta gravada como nota de agente: nada foi encerrado." : "Resposta gravada.";
      } else {
        await write("note", { spec, text: prefix + text });
      }
      setText("");
      onDone({ kind: "ok", text: said });
    } catch (error) {
      setRefused(toNotice(error));
      if (error && error.status === 409 && onStale) onStale();
    } finally {
      setBusy(false);
    }
  };
  return html`<form class="form" onSubmit=${save} data-test="note-form">
    <label>${label || (note ? "Resposta" : `Descoberta da #${spec}`)}<textarea rows="3" value=${text} onInput=${(e) => setText(e.target.value)}
      data-test="note-text" maxlength=${note ? 600 : undefined} required></textarea></label>
    ${refused ? html`<p class="notice notice-error" role="alert" data-test=${refused.test}>${refused.text}</p>` : null}
    <div class="dialog-actions"><button type="submit" class="btn" disabled=${busy || !text.trim()} data-test="note-save">${action || (note ? "Responder" : "Registrar descoberta")}</button></div></form>`;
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

// O motivo de uma parte da spec não ter sido lida, ou nada.
const unreadOf = (spec, heading) => (spec.unread || {})[heading];

function Sections({ spec, sections, empty, retry }) {
  const filled = sections.filter((s) => s.body || unreadOf(spec, s.heading));
  if (!filled.length) return html`<${Card}><p class="muted">${empty}</p><//>`;
  return filled.map((s) => html`<${Card} title=${HEADING[s.heading] || s.heading} key=${s.heading} data-heading=${s.heading}>${unreadOf(spec, s.heading)
    ? html`<${NotRead} reason=${unreadOf(spec, s.heading)} retry=${retry} />` : html`<${Markdown} text=${s.body} level=${3} />`}<//>`);
}

// O que falta escrever: primeiro o que falta para a spec ficar pronta, depois o resto. Numa concluída nada mais se escreve.
function unwrittenLine(s) {
  const names = (list) => list.map((m) => HEADING[m] || m).join(", ");
  const rest = s.phase === "plans" ? s.sections.filter((x) => (x.state === "absent" || x.state === "empty") && !s.missing.includes(x.heading))
    .map((x) => x.heading) : [];
  if (!s.missing.length) return rest.length ? `Por escrever: ${names(rest)}` : "";
  return `Faltam ${names(s.missing)}${rest.length ? `. Também por escrever: ${names(rest)}` : ""}`;
}

const taskWord = (task, running) => (task.checked ? ["Feito", "ok"] : task.blocked ? ["Bloqueada", "critical"] : running ? ["Em curso", "accent"] : ["A fazer", "neutral"]);

function Tasks({ spec: s, limit, more, retry }) {
  if (unreadOf(s, "Tasks")) return html`<${Card} title="Tasks" data-test="tasks-list"><${NotRead} reason=${unreadOf(s, "Tasks")} retry=${retry} /><//>`;
  const done = s.tasks.filter((t) => t.checked).length;
  const next = s.lane === "build" ? s.tasks.findIndex((t) => !t.checked && !t.blocked) : -1;
  // O resumo mostra uma janela em volta da próxima aberta, com duas antes dela quando há.
  const open = s.tasks.findIndex((t) => !t.checked && !t.blocked);
  const at = open >= 0 ? open : s.tasks.findIndex((t) => !t.checked);
  const from = limit ? Math.max(0, Math.min((at >= 0 ? at : s.tasks.length) - 2, s.tasks.length - limit)) : 0;
  const shown = limit ? s.tasks.slice(from, from + limit) : s.tasks;
  const left = [[from, "antes"], [s.tasks.length - from - shown.length, "depois"]]
    .filter(([n]) => n).map(([n, where]) => `${plural(n, "task", "tasks")} ${where}`).join(" · ");
  return html`<${Card} title=${s.tasks.length ? `Tasks · ${done} de ${s.tasks.length}` : "Tasks"} data-test="tasks-list">
    ${s.tasks.length ? html`<ul class="rows">${shown.map((t, i) => {
      const [word, tone] = taskWord(t, from + i === next);
      return html`<li><${Tag} tone=${tone}>${word}<//><span class="grow">${inline(t.text)}</span>${
        t.checked && t.commit ? html`<code data-test="task-commit" title="Commit desta task">${t.commit.slice(0, 7)}</code>` : null}</li>`;
    })}</ul>` : html`<p class="muted">Nenhuma task ainda.</p>`}
    ${shown.length < s.tasks.length ? html`<p class="sub-head"><span class="note" data-test="tasks-left">${left} · </span><button type="button" class="link-btn" onClick=${more}>Ver as ${s.tasks.length} tasks</button></p>` : null}
    <${Malformed} lines=${s.malformedTasks} /><//>`;
}

function Links({ title, items, none }) {
  return html`<div><h3>${title}</h3>${items.length ? html`<ul class="rows">${items.map((d) => html`<li><code>${d.id}</code>
    <a href=${viewHref("spec:" + d.id)}>${d.title || "Sem título"}</a>${d.lane ? html`<${StepPill} step=${d.lane} />` : null}</li>`)}</ul>`
    : html`<p class="note">${none}</p>`}</div>`;
}

function Findings({ spec, limit, retry }) {
  if (unreadOf(spec, "Discoveries")) return html`<${NotRead} reason=${unreadOf(spec, "Discoveries")} retry=${retry} />`;
  const all = [...spec.decisions.map((text) => ["Decisão", text]), ...spec.discoveries.map((text) => ["Descoberta", text])];
  if (!all.length) return html`<p class="muted">Nenhuma registrada.</p>`;
  return all.slice(0, limit || all.length).map(([kind, text]) => html`<div class="finding" data-test=${kind === "Decisão" ? "decision" : "discovery"}><strong>${kind}</strong> · ${inline(text)}</div>`);
}

// As etapas humanas da spec: o que ela espera de uma pessoa e, das concluídas, quem concluiu e o que saiu dali.
const STEP = { proposed: ["Proposta", "neutral"], open: ["Em aberto", "accent"], done: ["Concluída", "ok"], dropped: ["Dispensada", "neutral"] };
function Steps({ items }) {
  if (!items.length) return null;
  return html`<div data-test="spec-steps"><h3>Etapas humanas</h3><ul class="rows">${items.map((s) => html`<li key=${s.id}><${Tag} tone=${STEP[s.state][1]}>${STEP[s.state][0]}<//>
    <span class="grow">${s.name}<span class="note"> · ${s.result ? `${s.by || "sem autor"}, ${shortDate(s.day)}: ${s.result}`
      : `${s.owner || "sem responsável"}, ${s.due ? shortDate(s.due) : "sem data"}`}</span></span></li>`)}</ul></div>`;
}

// Os marcos que a spec atende (por que, e a situação de cada um), de quem depende e quem espera por ela.
function Marcos({ spec, onLink }) {
  const free = spec.all_milestones.filter((m) => !spec.milestones.some((s) => s.id === m.id));
  return html`<${Card} class="card" data-test="spec-marcos">
    <header class="card-head"><h2>Marcos e dependências</h2>
      ${spec.writable && may(spec, "tarefas/milestone-link") && spec.phase === "plans" && free.length ? html`<button type="button" class="btn btn-small" onClick=${onLink}>Ligar a um marco</button>` : null}</header>
    ${spec.milestones.length ? html`<div class="spec-marcos">${spec.milestones.map((m) => html`<div class="spec-marco" key=${m.id}>
      <span class="marco-head"><strong>${m.name}</strong><strong class="num">${dayMonth(m.due)}</strong></span>
      <span class="muted">${m.why}</span>
      ${m.situation ? html`<span class=${"tone-text tone-" + m.situation.tone}>${m.situation.word.toLowerCase()}${m.forecast && m.forecast.chance !== null ? ` · ${m.forecast.chance}% de chance na data` : ""}</span>` : null}</div>`)}</div>`
      : html`<p class="note">Não atende a nenhum marco.</p>`}
    <${Steps} items=${spec.steps} />
    <div class="split"><${Links} title="Depende de" items=${spec.depends_on} none="Não depende de outra spec." />
      <${Links} title="Quem espera por esta" items=${spec.dependents} none="Nenhuma spec espera por esta." /></div><//>`;
}

function LinkForm({ spec, onDone, onClose }) {
  const [milestone, setMilestone] = useState("");
  const free = spec.all_milestones.filter((m) => !spec.milestones.some((s) => s.id === m.id));
  const save = async (event) => {
    event.preventDefault();
    try {
      await write("milestone-link", { spec: spec.id, milestone });
      onDone({ kind: "ok", text: `#${spec.id} ligada ao marco.` });
    } catch (error) {
      onDone(toNotice(error));
    }
  };
  return html`<${Dialog} title="Ligar a um marco" onClose=${onClose} test="link-marco"><form class="form" onSubmit=${save}>
    <label>Marco<select value=${milestone} onChange=${(e) => setMilestone(e.target.value)} required><option value="">Escolha…</option>
      ${free.map((m) => html`<option value=${m.id}>${m.name}</option>`)}</select></label>
    <div class="dialog-actions"><button type="button" class="btn" onClick=${onClose}>Cancelar</button><button type="submit" class="btn primary" disabled=${!milestone}>Ligar</button></div></form><//>`;
}

const OKR_WORD = { planned: "prevista", linked: "participa", pending: "medição pendente", valued: "com valor" };
const OKR_BASIS = { measured: "medido", estimated: "estimado" };
const OKR_LEFT = { abandoned: "spec abandonada", noEvidence: "sem evidência", outOfRange: "fora do limite ou sem número", otherUnit: "outra unidade" };

function Okrs({ spec }) {
  if (!spec.okrs.length) return null;
  return html`<${Card} title="Contribui para os OKRs" data-test="spec-okrs"><ul class="okr-list">${spec.okrs.map((r) => html`<li key=${r.objective + "/" + r.kr}>
    <a href=${"#/okrs/" + encodeURIComponent(r.objective)}>${r.objectiveName}: ${r.resultName}</a>
    <span class="sub">${"value" in r ? `${String(r.value).replace(".", ",")} ${r.unit || ""} ${OKR_BASIS[r.basis] || ""}` : OKR_WORD[r.status] || r.status}${r.left ? ` · não contado: ${OKR_LEFT[r.left]}` : ""}</span></li>`)}</ul><//>`;
}

// ---- esforço ---------------------------------------------------------------------------------------------------

const PART = { decide: "decidir", review: "revisar", act: "agir fora" };

function fixedLine(side, names) {
  const who = side.by === "human-in-context" ? "uma pessoa, na conversa" : names[side.by] || side.by || "autor não registrado";
  const by = side.origin === "agent" ? `por um agente${side.by && side.by !== "agent" ? ` (${who})` : ""}` : `por ${side.by === "human" ? "uma pessoa" : who}`;
  return `fixado ${by}${side.date ? ` em ${shortDate(side.date)}` : ""}${side.why ? `: ${side.why}` : ""}`;
}

const rangeLine = (label, r) => `${label}: p50 ${r.p50} · p85 ${r.p85} min, ${plural(r.samples, "spec medida", "specs medidas")} (método ${r.method}${
  r.group && r.group.complexity ? `, complexidade ${r.group.complexity}` : ""}${r.group && r.group.tasks ? `, ${r.group.tasks} tasks` : ""})`;

// Os dois lados do cartão. Numa spec concluída o agente é o tempo medido contra a faixa de antes; a faixa de hoje, que
// já conhece o resultado, não aparece. Numa abandonada só vale o que alguém fixou.
export function effortSides(data, dropped) {
  const { agent, human } = data.effort;
  const names = data.names || {};
  const pinned = agent.origin === "human" || agent.origin === "agent";
  const unbased = agent.basis === "none" ? "fixado sem base de comparação no histórico" : "";
  let left;
  if (data.concluded) {
    const { measured, before, times } = data.concluded;
    left = {
      minutes: measured, kind: "medido",
      lines: [
        measured === null ? "esta spec não guarda o tempo medido" : "",
        before && before.p50 !== null ? rangeLine(`estimado antes, com o que estava concluído até ${shortDate(before.asOf)}`, before)
          : before ? `sem comparação: em ${shortDate(before.asOf)}, quando a spec foi escrita, o store não tinha base`
            : "sem comparação: o store não diz quando a spec foi escrita",
        times !== null ? `levou ${String(times).replace(".", ",")}x o p50 previsto` : "",
        pinned ? `valor ${minutesText(agent.minutes)} ${fixedLine(agent, names)}; fora da comparação` : "",
      ],
      warnings: before && before.warnings,
    };
  } else {
    const history = !dropped && agent.p50 !== null && agent.p50 !== undefined;
    const minutes = dropped && !pinned ? null : agent.minutes;
    left = {
      minutes, kind: pinned ? "fixado" : "estimado",
      lines: [
        pinned ? fixedLine(agent, names) : "",
        history ? rangeLine(pinned ? "o histórico estima" : "estimado pelo histórico", agent) : "",
        !pinned && !history && !dropped ? `nada fixado, e o histórico não tem base${agent.samples ? ` (${plural(agent.samples, "spec medida", "specs medidas")})` : ""}` : "",
        unbased,
      ],
      warnings: history ? agent.warnings : [],
    };
  }
  const automatic = human.origin === "default";
  const shown = automatic && dropped && !data.concluded ? null : human.total;
  const parts = Object.entries(PART).map(([key, word]) => `${word} ${human[key] === null ? "?" : human[key]}`).join(" · ");
  return {
    agent: left,
    human: {
      minutes: shown, kind: automatic ? "teto automático" : "registrado",
      lines: human.origin === null || shown === null ? ["nenhuma atenção registrada"]
        : [`${parts} (minutos, teto de cada faixa)`,
          automatic ? "padrão pelo número de tasks: ninguém informou, e não se soma numa fila" : fixedLine(human, names),
          data.concluded ? "a atenção não é medida: não há real para comparar" : ""],
    },
  };
}

function PinDialog({ spec, version, bands, onClose, onDone, onStale, agentRun }) {
  const options = bands.map((b) => [String(b), `${b} min`]);
  const fields = [
    { name: "agent", label: "Agente, em minutos", type: "number", optional: true },
    { name: "decide", label: "Você: decidir", options, optional: true },
    { name: "review", label: "Você: revisar", options, optional: true },
    { name: "act", label: "Você: agir fora do sistema", options, optional: true },
    { name: "why", label: "Motivo" },
  ];
  return html`<${FormDialog} title=${`Fixar o esforço da #${spec}`} action="Fixar" fields=${fields} onClose=${onClose}
    note=${"Preencha o que quer fixar. A primeira atenção sua pede as três partes (0 é um valor). O motivo fica gravado na spec, sem e-mail." + (agentRun ? " Este portal roda dentro de um agente: o valor é gravado como do agente e não substitui o que uma pessoa fixou." : "")}
    onSubmit=${async (values) => {
      try { await write("effort", { spec, version, ...values }); } catch (e) { if (e.status === 409) onStale(); throw e; }
      onDone();
    }} />`;
}

function EffortCard({ spec, tick }) {
  const [pinning, setPinning] = useState(null);   // a versão que o cartão mostrava ao abrir o diálogo
  const res = useResource(read("effort", { id: spec.id }), tick);
  const done = () => res.reload();
  return html`<${Card} class="card" data-test="spec-effort">
    <header class="card-head"><h2>Esforço</h2>
      ${res.data && res.data.writable && may(res.data, "tarefas/effort") && spec.phase === "plans" ? html`<button type="button" class="btn btn-small" data-test="effort-pin" onClick=${() => setPinning(res.data.version)}>Fixar valor</button>` : null}</header>
    <${ResourceView} resource=${res}>${(d) => html`
      <${Effort} ...${effortSides(d, spec.lane === "dropped")} />
      <p class="note sub-head">Os dois não se somam.</p>
      ${pinning ? html`<${PinDialog} spec=${spec.id} version=${pinning} bands=${d.bands} agentRun=${d.agent_run} onClose=${() => setPinning(null)}
        onDone=${done} onStale=${done} />` : null}`}<//><//>`;
}

function Overview({ spec, onDone, onStale, open, onLink, tick }) {
  const body = (heading) => (spec.sections.find((s) => s.heading === heading) || {}).body;
  const text = (heading) => (unreadOf(spec, heading) ? html`<${NotRead} reason=${unreadOf(spec, heading)} retry=${onStale} />`
    : body(heading) ? html`<${Markdown} text=${body(heading)} level=${3} />` : null);
  const claim = spec.claimed;
  return html`<div class="columns-2">
    <div class="wide stack">
      <${Card} title="Problema e resultado esperado">
        ${text("Problem") || html`<p class="muted">O problema ainda não foi escrito.</p>`}
        ${text("Proposal") ? html`<h3 class="sub-head">Resultado esperado</h3>${text("Proposal")}` : null}
        ${text("Validation") ? html`<h3 class="sub-head">Critérios de aceite</h3>${text("Validation")}` : null}<//>
      <${Marcos} spec=${spec} onLink=${onLink} />
      <${Okrs} spec=${spec} />
      <${Tasks} spec=${spec} limit=${FIRST_TASKS} more=${() => open("tasks")} retry=${onStale} />
      <${NotesCard} kind="spec" id=${spec.id} tick=${tick} />
    </div>
    <aside class="narrow stack">
      <${EffortCard} spec=${spec} tick=${tick} />
      ${claim ? html`<${Card} title="Sessão do agente" note=${html`<${Pill} tone="accent">Ativa<//>`}><p data-test="claimed">Reservada por <strong>${claim}</strong>.</p><//>` : null}
      <${Card} title="Decisões e descobertas" data-test="findings"><${Findings} spec=${spec} limit=${FIRST_FINDINGS} retry=${onStale} />
        ${spec.decisions.length + spec.discoveries.length > FIRST_FINDINGS ? html`<p class="sub-head"><button type="button" class="link-btn" onClick=${() => open("decisions")}>Ver todas</button></p>` : null}<//>
      <${Card}><div class="numbers">
        <div><span>Idade</span><strong>${spec.age_days === null ? "—" : `${spec.age_days} d`}</strong></div>
        <div><span>Tasks</span><strong>${unreadOf(spec, "Tasks") ? "—" : `${spec.tasks.filter((t) => t.checked).length}/${spec.tasks.length}`}</strong></div>
        <div><span>Decisões</span><strong>${unreadOf(spec, "Discoveries") ? "—" : spec.decisions.length}</strong></div>
        ${spec.commits ? html`<div><span>Commits</span><strong>${spec.commits}</strong></div>` : null}
        <div><span>Complexidade</span><strong>${spec.complexity || "—"}</strong></div></div><//>
      ${spec.writable && may(spec, "tarefas/note") && spec.phase === "plans" ? html`<${Card}><${NoteForm} spec=${spec.id} onDone=${onDone} onStale=${onStale} /><//>` : null}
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

// A escrita que o `NoteForm` faz: a resposta quando o que espera é uma nota, senão a descoberta.
const noteWrite = (wait) => (wait && wait.note ? "revisao/message" : "tarefas/note");

// Os botões que a tela de uma spec teria, para dizer quais o papel não permite.
function specWrites(s) {
  const open = s.phase === "plans";
  return [
    ...(s.waiting && s.waiting.kind === "approval" ? [["tarefas/approve", "aprovar"]] : []),
    ...(s.waiting ? [[noteWrite(s.waiting), s.waiting.kind === "approval" ? "pedir mudança" : "registrar a decisão"]] : []),
    ...(open ? [["tarefas/note", "registrar descoberta"], ["tarefas/effort", "fixar o esforço"]] : []),
    ...(open && s.all_milestones.some((m) => !s.milestones.some((x) => x.id === m.id)) ? [["tarefas/milestone-link", "ligar a um marco"]] : []),
  ];
}

function Decision({ spec, onApprove, onNote }) {
  if (!spec.waiting) return null;
  const approval = spec.waiting.kind === "approval";
  return html`<section class="decision" data-test="decision"><div class="decision-text"><div class="kicker">Espera a sua decisão</div>
      <strong>${approval ? "Aprovar o desenho e liberar a execução?" : "O que destrava esta spec?"}</strong>
      <p>${approval ? `O desenho está completo${unreadOf(spec, "Tasks") ? "" : `, com ${plural(spec.tasks.length, "task", "tasks")}`}. A aprovação fica registrada no store.` : spec.waiting.note ? `Há uma ${spec.waiting.reason}` : `A spec está ${spec.waiting.reason}.`}</p>
      ${approval && spec.approve_how && may(spec, "tarefas/approve") ? html`<p data-test="approve-how">${inline(spec.approve_how)}</p>` : null}</div>
    ${spec.writable ? html`<div class="page-actions">
      ${approval && spec.can_approve && may(spec, "tarefas/approve") ? html`<button type="button" class="btn primary" data-test="approve" onClick=${onApprove}>Aprovar</button>` : null}
      ${may(spec, noteWrite(spec.waiting)) ? html`<button type="button" class=${"btn" + (approval ? "" : " primary")} data-test="ask-change" onClick=${onNote}>${approval ? "Pedir mudança" : "Registrar a decisão"}</button>` : null}</div>` : null}
  </section>`;
}

function Trail({ steps }) {
  const word = { done: "feita", current: "atual", todo: "por vir" };
  return html`<ol class="trail" data-test="trail" aria-label="Etapas">${steps.map((s) => html`<li class=${"step-" + s.state} data-step=${s.step}
    aria-current=${s.state === "current" ? "step" : undefined}><strong>${s.title}<span class="sr-only"> (${word[s.state]})</span></strong>
    <span>${/^\d{4}-/.test(s.note) ? shortDate(s.note) : s.note || "—"}</span></li>`)}</ol>`;
}

// ---- uma spec --------------------------------------------------------------------------------------------------

// As abas pelo padrão do WAI-ARIA: setas, Home e End escolhem e levam o foco; só a escolhida fica na ordem do Tab.
function TabBar({ tabs, current, onPick }) {
  const keys = (event) => {
    const buttons = event.currentTarget.children;
    const at = Array.prototype.indexOf.call(buttons, event.target);
    const to = { ArrowRight: (at + 1) % tabs.length, ArrowLeft: (at - 1 + tabs.length) % tabs.length, Home: 0, End: tabs.length - 1 }[event.key];
    if (to === undefined || event.altKey || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    onPick(tabs[to][0]);
    buttons[to].focus();
  };
  return html`<div class="tabs" role="tablist" aria-label="Seções da spec" onKeyDown=${keys}>${tabs.map(([key, label]) => html`<button type="button" role="tab" id=${"tab-" + key}
    aria-selected=${current === key} aria-controls="tab-panel" data-tab=${key} tabindex=${current === key ? 0 : -1} onClick=${() => onPick(key)}>${label}</button>`)}</div>`;
}

export function SpecView({ id, tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState("");
  const [shown, setShown] = useState(null);   // a versão do que a pessoa tinha na tela ao clicar em "Aprovar"
  const [tab, setTab] = useState("overview");
  const spec = useResource(read("spec", { id }), tick);
  const done = (n) => { setNotice(n); setAsking(""); spec.reload(); };
  const s = spec.data;
  const crumbs = [{ text: "Specs" }, s && s.epic ? { text: "Portfólio", href: "#/portfolio" } : { text: "Board", href: viewHref("board") },
    ...(s && s.epic ? [{ text: s.epic.title, href: viewHref("epic:" + s.epic.id) }] : []),
    ...((s && s.feature_titles) || []).slice(0, 1).map((f) => ({ text: f.title, href: viewHref("spec:" + f.id) })),
    { text: `${(s && LEVEL_WORD[s.level]) || "Spec"} ${id}` }];
  const approve = async () => {
    try { await write("approve", { spec: id, version: shown }); done({ kind: "ok", text: `#${id} aprovada.` }); } catch (e) { done(toNotice(e)); }
  };
  return html`<div class="page" data-test="spec-view"><${Page} crumbs=${crumbs}>
    <${ResourceView} resource=${spec}>${() => {
      const named = [...OVERVIEW, ...Object.values(TAB_SECTIONS).flat()];
      const of = (key) => s.sections.filter((x) => (key === "design" ? !named.includes(x.heading) : TAB_SECTIONS[key].includes(x.heading)));
      const tabs = [["overview", "Visão geral"], ["tasks", `Tasks (${unreadOf(s, "Tasks") ? "?" : s.tasks.length})`], ["impact", "Impacto"], ["design", "Desenho"],
        ["decisions", `Decisões (${unreadOf(s, "Discoveries") ? "?" : s.decisions.length + s.discoveries.length})`], ["proof", "Evidências"], ["history", "Histórico"]];
      return html`
      <${Card} class="card spec-head">
        <div class="badges"><${Tag} tone="dark" data-test="spec-level">${(LEVEL_WORD[s.level] || "Spec").toUpperCase()}<//><${TypeTag} id=${s.type_id} name=${s.type} />${s.tags.map((t) => html`<${Tag} tone="outline">${t}<//>`)}<code class="muted">${s.id}</code>
          <${StepPill} step=${s.waiting && s.waiting.kind === "decision" && !s.waiting.note ? "blocked" : s.lane} prefix="Etapa · " />
          ${s.epic ? html`<${Pill} class="pill tone-neutral wrap">Épico · ${s.epic.title}<//>` : null}
          ${(s.feature_titles || []).map((f) => html`<${Pill} class="pill tone-neutral wrap">Feature · ${f.title}<//>`)}
          ${s.loose ? html`<${Pill} data-test="loose">${s.loose}<//>` : null}
          ${s.rank ? html`<${Pill}>Prioridade ${s.rank} de ${s.open}<//>` : null}</div>
        <h1 data-test="spec-title">${s.title}</h1>
        <div class="spec-facts">
          ${s.team ? html`<span>Time <strong>${s.team}</strong></span>` : null}
          <span>Responsável <strong>${s.assignee || "ninguém"}</strong></span>
          ${s.links.branch ? html`<span>Ramo <code data-test="branch">${s.links.branch}</code></span>` : null}
          ${s.links.pr ? html`<span>PR <a href=${safeHref(s.links.pr)} target="_blank" rel="noopener noreferrer" data-test="pr-link">#${s.links.pr_number || "aberto"}</a></span>` : null}
          <span>Criada ${ago(s.age_days)}</span>
          ${s.planned ? html`<span data-test="planned">Previsão <strong>${longDate(new Date(s.planned + "T12:00:00"))}</strong></span>` : null}
          ${s.due ? html`<span data-test="due">Prazo que vale <strong>${longDate(new Date(s.due + "T12:00:00"))}</strong>${s.due_via === "milestone" ? ", do marco mais próximo" : ""}</span>` : null}
          ${unwrittenLine(s) ? html`<span data-test="unwritten">${unwrittenLine(s)}</span>` : null}
        </div>
        <${Trail} steps=${s.trail} /><//>
      <${Decision} spec=${s} onApprove=${() => { setShown(s.version); setAsking("approve"); }} onNote=${() => setAsking("note")} />
      ${s.writable ? html`<${RoleNote} data=${s} writes=${specWrites(s)} />` : null}
      <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
      <${TabBar} tabs=${tabs} current=${tab} onPick=${setTab} />
      <div class="stack" role="tabpanel" id="tab-panel" aria-labelledby=${"tab-" + tab}>
        ${tab === "overview" ? html`<${Overview} spec=${s} onDone=${done} onStale=${spec.reload} open=${setTab} onLink=${() => setAsking("link")} tick=${tick} />` : null}
        ${tab === "tasks" ? html`<${Tasks} spec=${s} retry=${spec.reload} />` : null}
        ${tab === "impact" ? html`<${Sections} spec=${s} retry=${spec.reload} sections=${of("impact")} empty="O impacto ainda não foi escrito." />` : null}
        ${tab === "design" ? html`<${Sections} spec=${s} retry=${spec.reload} sections=${of("design")} empty="O desenho ainda não foi escrito." />` : null}
        ${tab === "decisions" ? html`<${Card} title="Decisões e descobertas"><${Findings} spec=${s} retry=${spec.reload} /><//>` : null}
        ${tab === "proof" ? html`<${Sections} spec=${s} retry=${spec.reload} sections=${of("proof")} empty="Nenhuma evidência registrada ainda." />` : null}
        ${tab === "history" ? html`<${History} records=${s.records} />` : null}
      </div>
      ${asking === "link" ? html`<${LinkForm} spec=${s} onDone=${done} onClose=${() => setAsking("")} />` : null}
      ${asking === "approve" ? html`<${Confirm} text=${approveText(s.id, s.title)} action="Aprovar" onClose=${() => setAsking("")} onConfirm=${approve} />` : null}
      ${asking === "note" ? html`<${Dialog} title=${s.waiting && s.waiting.kind === "approval" ? "Pedir mudança" : "Registrar a decisão"} onClose=${() => setAsking("")} test="ask-note">
        <${NoteForm} spec=${s.id} wait=${s.waiting} action="Registrar" onDone=${done} onStale=${spec.reload} label=${s.waiting && s.waiting.kind === "approval" ? "O que precisa mudar antes de aprovar" : "O que foi decidido"}
          prefix=${s.waiting && s.waiting.kind === "approval" ? "mudança pedida: " : "decision: "} /><//>` : null}`;
    }}<//><//></div>`;
}

// ---- Esperando -------------------------------------------------------------------------------------------------

// A atenção de um grupo: os minutos registrados das specs listadas, cada spec uma vez; sem nenhum, "sem base".
const askedText = (g) => `${plural(g.specs, "spec", "specs")} · atenção registrada: ${minutesText(g.minutes)}${g.noBasis ? ` · ${NO_BASIS} em ${g.noBasis}` : ""}`;

export function DecideView({ tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [noting, setNoting] = useState("");
  // Recusadas por terem mudado: a fila não mostra o texto, então a linha passa a levar à spec em vez de aprovar.
  const [changed, setChanged] = useState([]);
  const decide = useResource(read("decide"), tick);
  const done = (n) => { setNotice(n); setNoting(""); decide.reload(); };
  const approve = async () => {
    try { await write("approve", { spec: asking.spec, version: asking.version }); done({ kind: "ok", text: `#${asking.spec} aprovada.` }); } catch (e) {
      if (e.status === 409) setChanged((was) => [...was, asking.spec]);
      done({ ...toNotice(e), ...(e.status === 409 ? { href: asking.href } : {}) });
    }
  };
  // Um item que espera duas pessoas aparece nas duas: a nota aberta é a daquele grupo.
  const row = (d, item, group) => {
    const open = noting === `${group}/${item.id}`;
    return html`<li data-spec=${item.spec} data-kind=${item.kind} key=${item.id}>
      <${Tag} tone=${item.kind === "approval" ? "accent" : item.kind === "step" ? "neutral" : "critical"}>${item.kind === "approval" ? "Aprovar" : item.kind === "step" ? "Etapa humana" : "Decidir"}<//>
      <div class="queue-text"><a href=${item.href}>${item.title}</a><span class="note">${item.where} · ${item.reason}</span></div>
      ${item.spec ? html`<span class="note" data-test="minutes">atenção: ${minutesText(item.minutes)}</span>` : null}
      <span class="note">${ago(daysSince(item.since))}</span>
      ${d.writable && item.actions.includes("note") && (may(d, noteWrite(item)) || may(d, "tarefas/approve")) ? html`<span class="page-actions">
        ${may(d, noteWrite(item)) ? html`<button type="button" class="btn btn-small" data-test="decide-note" aria-expanded=${open} onClick=${() => setNoting(open ? "" : `${group}/${item.id}`)}>${item.note ? "Nota" : "Descoberta"}</button>` : null}
        ${d.can_approve && may(d, "tarefas/approve") && item.actions.includes("approve") ? changed.includes(item.spec)
          ? html`<a class="btn btn-small btn-accent" data-test="decide-read" href=${item.href}>Ler a spec</a>`
          : html`<button type="button" class="btn btn-small btn-accent" data-test="decide-approve"
          onClick=${() => setAsking(item)}>Aprovar</button>` : null}</span>` : null}
      ${open ? html`<div class="queue-note"><${NoteForm} spec=${item.spec} wait=${item} onDone=${done} onStale=${decide.reload} /></div>` : null}
    </li>`;
  };
  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: "Board", href: viewHref("board") }, { text: "Esperando" }]} title="Esperando"
      lead="O que espera por uma pessoa: specs prontas sem aprovação, bloqueadas, perguntas sem resposta e etapas humanas em aberto, com os minutos de atenção registrados.">
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${decide} isEmpty=${(d) => !d.items.length} empty="Nada espera uma decisão.">${(d) => {
      const byId = Object.fromEntries(d.items.map((item) => [item.id, item]));
      const asks = [...(d.items.some((i) => i.kind === "approval") ? [["tarefas/approve", "aprovar"]] : []),
        ...d.items.filter((i) => i.actions.includes("note")).map((i) => [noteWrite(i), i.note ? "responder notas" : "registrar descoberta"])];
      return html`${d.writable ? html`<${RoleNote} data=${d} writes=${asks} />` : null}${d.approve_how && may(d, "tarefas/approve") && d.items.some((i) => i.kind === "approval") ? html`<div class="notice" data-test="approve-how"><p>${inline(d.approve_how)}</p></div>` : null}${d.people ? d.groups.map((g) => html`<${Card} flush title=${g.name} note=${askedText(g)} key=${g.person || "-"} data-test="decide-view" data-person=${g.person || ""}>
          <ul class="queue">${g.ids.map((id) => row(d, byId[id], g.person || "-"))}</ul><//>`)
        : html`<${Card} flush title="Tudo o que espera" note=${d.groups.length ? askedText(d.groups[0]) : ""} data-test="decide-view">
          <ul class="queue">${d.items.map((item) => row(d, item, "-"))}</ul><//>`}
      ${asking ? html`<${Confirm} text=${approveText(asking.spec, asking.title)} action="Aprovar" onClose=${() => setAsking(null)} onConfirm=${approve} />` : null}`;
    }}<//><//>`;
}
