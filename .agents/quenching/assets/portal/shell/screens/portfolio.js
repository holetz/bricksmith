// A tela "Portfólio": os números do store, os épicos numa tabela em ordem de prioridade (saúde, avanço, meta e próximo
// passo), cuja linha abre as ondas, e o que está fora de épico; e o Gantt do cronograma do store. Vistas: "portfolio"
// (padrão) e "gantt". As duas só leem. Datas vêm do cronograma, nunca inventadas. O Gantt fica em
// /static/screens/portfolio/ (a tela é servida em /screens/portfolio.js, então os imports são absolutos).
import {
  html, useState, useResource, ResourceView, Page, Kpi, Pill, Tag, SegBar, Segmented, SearchField, Select, StepPill, plural, shortDate, waveName,
} from "/static/js/kit.js";
import { GanttView } from "/static/screens/portfolio/gantt.js";

const BASE = "/api/panels/portfolio";
const taskHref = (view) => "#/tarefas/" + encodeURIComponent(view);
const HEALTH = { "on-time": ["No prazo", "ok"], risk: ["Em risco", "attention"], late: ["Atrasado", "critical"], undated: ["Sem meta", "neutral"] };
const FIRST = 10;

const segments = (row) => ["done", "build", "design", "blocked"].map((name) => [name, row.segments[name]]);
const total = (row) => Object.values(row.segments).reduce((n, x) => n + x, 0);
const isDone = (row) => total(row) > 0 && row.segments.done === total(row);

function Waves({ row, span }) {
  return html`<tr class="pf-open"><td colspan=${span}><ul class="pf-waves">${row.waves.map((w) => html`<li data-wave=${w.wave}>
    <span>${waveName(w)}</span><${SegBar} parts=${segments(w)} /><span class="note" data-test="wave-numbers">${w.done} de ${w.total}${w.segments.blocked ? ` · ${plural(w.segments.blocked, "bloqueada", "bloqueadas")}` : ""}</span></li>`)}</ul>
    ${row.at_risk.length ? html`<details data-test="at-risk"><summary>${plural(row.at_risk.length, "spec em espera ou bloqueada", "specs em espera ou bloqueadas")}</summary>
      <ul>${row.at_risk.map((m) => html`<li data-risk=${m.label}>${m.title}: ${m.reason}</li>`)}</ul></details>` : null}</td></tr>`;
}

function EpicRow({ row, open, onToggle, team, person }) {
  const [word, tone] = HEALTH[row.health];
  const span = 7 + (team ? 1 : 0) + (person ? 1 : 0);
  const all = total(row);
  const name = html`<span class="pf-name"><a href=${taskHref("epic:" + row.id)}>${row.title}</a>
    <span class="pf-size">${row.tags.map((t) => html`<${Tag}>${t}<//>`)}<span>#${row.id}${row.error ? "" : ` · ${plural(row.waves.length, "onda", "ondas")} · ${plural(all, "spec", "specs")}`}</span></span></span>`;
  if (row.error) {
    return html`<tr class="pf-row" data-epic=${row.id}><td></td><td class="num">${String(row.position).padStart(2, "0")}</td><td>${name}</td>
      <td colspan=${span - 3}><${Pill} tone="attention" class="pill tone-attention wrap">Sem leitura: ${row.error}<//></td></tr>`;
  }
  return html`<tr class="pf-row" data-epic=${row.id}>
      <td><button type="button" class="fold" aria-expanded=${open} aria-label=${`${open ? "Recolher" : "Abrir"} as ondas de ${row.title}`} onClick=${onToggle}>${open ? "▾" : "▸"}</button></td>
      <td class="num"><strong>${String(row.position).padStart(2, "0")}</strong></td>
      <td>${name}</td>
      ${team ? html`<td><strong>${row.team || "—"}</strong></td>` : null}
      ${person ? html`<td>${row.person || "—"}</td>` : null}
      <td><span class="pf-progress"><${SegBar} parts=${segments(row)} /><span data-test="epic-progress">${row.segments.done} de ${all} concluídas${row.segments.blocked ? ` · ${plural(row.segments.blocked, "bloqueada", "bloqueadas")}` : ""}</span></span></td>
      <td data-test="epic-dates">${row.due ? html`<strong class="num">${shortDate(row.due)}</strong><span class="sub">${row.due_is === "epic" ? "prazo do épico" : "primeira spec com data"}</span>` : html`<span class="muted">Sem meta</span>`}</td>
      <td><${Pill} tone=${tone} data-health=${row.health}>${word}<//></td>
      <td>${row.next.spec ? html`<a class="next" href=${taskHref("spec:" + row.next.spec)}>${row.next.text}</a>` : row.next.text || "—"}</td>
    </tr>${open ? html`<${Waves} row=${row} span=${span} />` : null}`;
}

function Epics({ rows }) {
  const [text, setText] = useState("");
  const [health, setHealth] = useState("");
  const [team, setTeam] = useState("");
  const [hideDone, setHideDone] = useState(true);
  const [open, setOpen] = useState([]);
  const q = text.trim().toLowerCase();
  const base = rows.filter((r) => (!hideDone || !isDone(r)) && (!team || r.team === team));
  const shown = base.filter((r) => (!health || r.health === health) && (!q || r.title.toLowerCase().includes(q) || `#${r.id}`.includes(q)));
  const teams = [...new Set(rows.map((r) => r.team).filter(Boolean))].sort();
  const people = rows.some((r) => r.person);
  const chips = [["", "Todos", base.length], ...Object.entries(HEALTH).map(([id, [word]]) => [id, word, base.filter((r) => r.health === id).length])];
  return html`<section class="card card-flush" aria-label="Épicos" data-test="epics">
    <div class="toolbar table-bar">
      <${SearchField} label="Filtrar épicos por nome" value=${text} onInput=${setText} test="pf-text" />
      <${Segmented} label="Saúde" options=${chips} value=${health} onPick=${setHealth} test="pf-health" />
      ${teams.length ? html`<${Select} label="Time" value=${team} all="Todos" options=${teams.map((t) => [t, t])} onPick=${setTeam} />` : null}
      <label class="field"><input type="checkbox" checked=${hideDone} onChange=${(e) => setHideDone(e.target.checked)} /> Ocultar concluídos</label>
      <span class="note end" data-test="pf-shown">${shown.length} de ${plural(rows.length, "épico", "épicos")}</span></div>
    <div class="scroll-x"><table class="table pf-table"><thead><tr><th><span class="sr-only">Ondas</span></th><th>#</th><th>Épico</th>${teams.length ? html`<th>Time</th>` : null}${people ? html`<th>Responsável</th>` : null}
        <th>Progresso</th><th>Próxima meta</th><th>Saúde</th><th>Próximo passo</th></tr></thead>
      <tbody>${shown.map((r) => html`<${EpicRow} key=${r.id} row=${r} open=${open.includes(r.id)} team=${teams.length > 0} person=${people}
        onToggle=${() => setOpen(open.includes(r.id) ? open.filter((x) => x !== r.id) : [...open, r.id])} />`)}
        ${shown.length ? null : html`<tr><td colspan="9" class="muted">${rows.length ? "Nenhum épico com os filtros atuais." : "Nenhum épico aberto neste store."}</td></tr>`}</tbody></table></div>
    <div class="legend"><span><span class="swatch seg-done"></span>Specs concluídas</span><span><span class="swatch seg-build"></span>Execução e revisão</span>
      <span><span class="swatch seg-design"></span>Desenho e triagem</span><span><span class="swatch seg-blocked"></span>Bloqueada</span>
      <span class="end">A ordem é o ranking que a triagem e os agentes seguem.</span></div></section>`;
}

function Loose({ specs }) {
  const [all, setAll] = useState(false);
  if (!specs.length) return null;
  const shown = all ? specs : specs.slice(0, FIRST);
  const team = specs.some((s) => s.team || s.person), due = specs.some((s) => s.due);
  return html`<section class="card card-flush" aria-label="Fora de épico" data-test="loose">
    <header class="card-head start"><h2>Fora de épico</h2><span class="note">${plural(specs.length, "spec", "specs")} · trabalho pequeno não precisa de épico</span></header>
    <div class="scroll-x"><table class="table"><thead><tr><th>Título</th><th>Etapa</th>${team ? html`<th>Time</th>` : null}${due ? html`<th>Meta</th>` : null}</tr></thead>
      <tbody>${shown.map((s) => html`<tr data-loose=${s.id} key=${s.id}><td><a href=${taskHref("spec:" + s.id)}>${s.title}</a><span class="sub">${s.id} · ${s.tasks.total ? `${s.tasks.done} de ${s.tasks.total} tasks` : "sem tasks ainda"}</span></td>
        <td><${StepPill} step=${s.lane} /></td>${team ? html`<td><strong>${s.team || "—"}</strong><span class="sub">${s.person || ""}</span></td>` : null}
        ${due ? html`<td class="num">${shortDate(s.due) || "Sem meta"}</td>` : null}</tr>`)}</tbody></table></div>
    ${shown.length < specs.length ? html`<button type="button" class="more" onClick=${() => setAll(true)}>Mostrar as ${specs.length}</button>` : null}</section>`;
}

function PortfolioView({ tick }) {
  const res = useResource(`${BASE}/portfolio`, tick);
  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: "Portfólio" }]} title="Portfólio"
      lead="Épicos em ordem de prioridade. O épico organiza uma frente de trabalho e recebe specs a qualquer momento. Quem não precisa de épico aparece em Fora de épico, no fim da página."
      actions=${html`<a class="btn" href="#/portfolio/gantt">Ver no Gantt</a>`}>
    <${ResourceView} resource=${res}>${(d) => html`
      <div class="kpis" data-test="indicators">${d.indicators.map((i) => html`<${Kpi} key=${i.label} ...${i} />`)}</div>
      ${d.checking ? html`<p class="notice" role="status" data-test="checking">Consultando ${plural(d.checking, "PR", "PRs")} no provedor: as specs sem resposta aparecem como não verificadas e o número em risco ainda pode cair.</p>` : null}
      <${Epics} rows=${d.rows} />
      <${Loose} specs=${d.loose} />`}<//><//>`;
}

export default function PortfolioScreen({ view, tick }) {
  const name = view === "gantt" ? "gantt" : "portfolio";
  return html`<div class="page" data-test="portfolio" data-view=${name}>
    ${name === "gantt" ? html`<${GanttView} base=${BASE} tick=${tick} />` : html`<${PortfolioView} tick=${tick} />`}</div>`;
}
