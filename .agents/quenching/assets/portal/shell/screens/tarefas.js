// A tela "Tarefas": o board de specs (colunas por etapa, filtros, rank por arrastar ou teclado, captura), uma spec, um
// épico e o que espera uma decisão. Vistas: "board" (padrão), "new" (o board com a captura aberta), "spec:<id>",
// "epic:<id>", "decide" e "epics", que hoje é o Portfólio. As peças ficam em /static/screens/tarefas/ (a tela é servida
// em /screens/tarefas.js, então os imports são absolutos). Um movimento muda só o rank, depois de confirmar; um board
// que mudou desde a carga responde 409, mostrado e recarregado.
import {
  html, useState, useEffect, useResource, ResourceView, Page, Pill, Tag, TypeTag, LevelTag, MilestoneChip, Segmented,
  Progress, SearchField, Select, STEP_WORD, ago, plural, milestoneText, may, RoleNote,
} from "/static/js/kit.js";
import { read, write, viewHref, Notice, toNotice, Dialog, Confirm, SpecView, DecideView } from "/static/screens/tarefas/detail.js";
import { EpicView } from "/static/screens/tarefas/epic.js";

const PLACE = { before: "antes da", after: "depois da" };

function Marker({ card }) {
  if (card.blocked) return html`<${Pill} tone="critical" data-test="blocked" title=${card.block_reason || (card.waiting_on.length ? "espera " + card.waiting_on.join(", ") : undefined)}>
    ${card.waiting_on.length ? "Em espera" : "Bloqueada"}<//>`;
  if ((card.waits_for || []).length) return html`<${Pill} tone="strong" data-test="waits-step" title=${"espera " + card.waits_for.join(", ")}>Espera pessoa<//>`;
  if (card.waits) return html`<${Pill} tone="strong">Decidir<//>`;
  if (card.claimed) return html`<${Pill} tone="accent" data-test="claimed" title=${"reservada por " + card.claimed}>Agente ativo<//>`;
  return null;
}

function Card({ card, index, count, writable, onMove, drag, step, place }) {
  const movable = Boolean(writable && card.lane !== "done" && !step);
  const keys = (event) => {
    if (!movable || !event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    onMove(card, event.key === "ArrowUp" ? -1 : 1);
  };
  const who = [card.team ? html`<strong>${card.team_name}</strong>` : null, card.person_name].filter(Boolean);
  return html`<li class=${"task-card" + (card.waits ? " waits" : "")} data-test="card" data-id=${card.id} draggable=${movable}
      onDragStart=${(e) => { e.dataTransfer.setData("text/plain", card.id); e.dataTransfer.effectAllowed = "move"; drag.start(card); }}
      onDragEnd=${() => drag.end()}
      onDragOver=${(e) => { if (drag.accepts(card)) e.preventDefault(); }}
      onDrop=${(e) => { e.preventDefault(); drag.drop(card); }}>
    <span class="card-top">${place ? html`<strong class="num" data-test="place">${place}º</strong>` : null}<code>${card.id}</code><${LevelTag} level=${card.level === "story" ? "" : card.level} /><${TypeTag} id=${card.type_id} name=${card.type} />${card.tags.slice(0, 2).map((t) => html`<${Tag} tone="outline">${t}<//>`)}<${Marker} card=${card} /></span>
    <a class="card-title" href=${viewHref("spec:" + card.id)} onKeyDown=${keys} aria-keyshortcuts=${movable ? "Alt+ArrowUp Alt+ArrowDown" : undefined}>${card.title}</a>
    ${place ? html`<span class="card-why" data-test="why">${card.reason}</span>` : null}
    ${card.block_reason ? html`<span class="card-why" data-test="block-reason">${card.block_reason}</span>` : null}
    ${(card.feature_titles || []).map((f) => html`<span class="card-epic" data-test="feature">Feature · ${f.title}</span>`)}
    ${card.loose ? html`<span class="card-epic loose" data-test="loose">${card.loose}</span>` : null}
    ${card.epic ? html`<span class="card-epic">Épico · ${card.epic.title}${card.epic.wave ? ` · onda ${card.epic.wave}` : ""}</span>`
      : card.loose ? null : (card.epics || []).map((id) => html`<span class="card-epic">Épico · #${id}</span>`)}
    ${card.malformed && card.malformed.length ? html`<${Tag} tone="critical" data-test="malformed"
      title=${card.malformed.map((m) => `linha ${m.line}: ${m.text}`).join("\n")}>${plural(card.malformed.length, "linha", "linhas")} fora da gramática<//>` : null}
    ${step || place || (card.milestones || []).length ? html`<span class="card-marcos">${step || place ? html`<${Pill}>${STEP_WORD[card.lane] || "Sem etapa"}<//>` : null}${(card.milestones || []).map((m) => html`<${MilestoneChip} milestone=${m} />`)}</span>` : null}
    <${Progress} ...${card.tasks} tone=${card.lane === "done" ? "done" : card.blocked && !card.waiting_on.length ? "blocked" : "build"} />
    <span class="card-bottom"><span class="who">${who.length ? who.map((w, i) => html`${i ? " · " : ""}${w}`) : "Sem responsável"}</span>
      <span class="age" title=${card.lane === "done" ? "desde a conclusão" : "desde a captura"}>${ago(card.age_days)}</span></span>
    ${movable ? html`<span class="card-moves">
      <button type="button" class="btn btn-small" disabled=${index === 0} aria-label=${`Subir a #${card.id}`} title="Subir (Alt + ↑)"
        data-test="move-up" onClick=${() => onMove(card, -1)}>↑</button>
      <button type="button" class="btn btn-small" disabled=${index === count - 1} aria-label=${`Descer a #${card.id}`} title="Descer (Alt + ↓)"
        data-test="move-down" onClick=${() => onMove(card, 1)}>↓</button></span>` : null}
  </li>`;
}

function CaptureDialog({ subjects, defaultSubject, onClose, onDone }) {
  const [subject, setSubject] = useState(defaultSubject);
  const [title, setTitle] = useState("");
  const [problem, setProblem] = useState("");
  const [formKey] = useState(() => crypto.randomUUID());   // reenviar este formulário não cria outra spec
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const done = await write("capture", { title, problem, subject, form_key: formKey });
      onDone({ kind: "ok", text: `Criada a #${done.spec}.`, href: viewHref("spec:" + done.spec) });
      onClose();
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  };
  return html`<${Dialog} title="Nova story" onClose=${onClose} test="capture">
    <form onSubmit=${save} class="form">
      <label>Título<input value=${title} maxlength="200" required data-test="capture-title"
        onInput=${(e) => setTitle(e.target.value)} /></label>
      ${subjects.length ? html`<label>Assunto<select value=${subject} required data-test="capture-subject"
        onChange=${(e) => setSubject(e.target.value)}><option value="">Escolha</option>
        ${subjects.map((s) => html`<option value=${s.id}>${s.name}</option>`)}</select></label>` : null}
      <label>Problema<textarea rows="5" value=${problem} required data-test="capture-problem"
        onInput=${(e) => setProblem(e.target.value)}></textarea></label>
      ${error ? html`<p class="notice notice-error" role="alert">${error}</p>` : null}
      <div class="dialog-actions">
        <button type="button" class="btn" onClick=${onClose}>Cancelar</button>
        <button type="submit" class="btn primary" disabled=${busy || !title.trim() || !problem.trim() || (subjects.length > 0 && !subject)} data-test="capture-save">Criar</button></div>
    </form><//>`;
}

// Uma contagem sobre um épico que não foi lido inteiro é um piso; um piso de zero não diz nada, então não se sabe.
const floor = (n, partial) => (!partial ? n : n ? `ao menos ${n}` : "?");
const told = (one, many) => (n, partial) => (partial && !n ? `${many}: não se sabe` : `${floor(n, partial)} ${n === 1 ? one : many}`);

// Os épicos que não se leram: os cartões deles podem estar sem onda, sem bloqueio ou fora do quadro.
function EpicsUnread({ epics, retry }) {
  if (!epics || !epics.length) return null;
  return html`<div class="notice notice-stale" role="status" data-test="epics-unread"><div class="notice-text">
      <strong>${plural(epics.length, "épico não pôde ser lido", "épicos não puderam ser lidos")}.</strong> Os cartões ligados podem aparecer incompletos.
      <ul>${epics.map((e) => html`<li key=${e.id}><a href=${viewHref("spec:" + e.id)}>#${e.id} ${e.title}</a>: ${e.reason}</li>`)}</ul></div>
    <button type="button" class="btn btn-small" onClick=${retry}>Ler de novo</button></div>`;
}

// As contagens do rodapé: cada uma filtra o board pelo que conta; a de quem espera decisão leva à fila.
const COUNTS = [
  ["waits", told("decisão espera por você", "decisões esperam por você"), (c) => c.waits, "specs que esperam a sua decisão"],
  ["claimed", told("reserva de agente ativa", "reservas de agente ativas"), (c) => Boolean(c.claimed), "specs com um agente trabalhando agora"],
  ["blocked", told("spec bloqueada", "specs bloqueadas"), (c) => c.blocked, "specs bloqueadas"],
  ["build", told("em execução", "em execução"), (c) => c.lane === "build", "specs em execução"],
];

const NO_FILTERS = { project: "", epic: "", tag: "", type: "", milestone: "", team: "", person: "" };

const GROUPS = [["fila", "Fila"], ["step", "Etapa"], ["feature", "Feature"], ["milestone", "Marco"], ["team", "Time"],
  ["person", "Pessoa"], ["complexity", "Complexidade"]];
// Os níveis de complexidade do store, do menor ao maior.
const LEVELS = { low: "Baixa", medium: "Média", high: "Alta", xhigh: "Muito alta" };
const ORDER = {
  person: (a, b) => a.title.localeCompare(b.title),
  complexity: (a, b) => Object.keys(LEVELS).indexOf(a.key) - Object.keys(LEVELS).indexOf(b.key),
};

// O agrupamento escolhido fica no navegador; sem escolha, o board abre na Fila.
const GROUP_KEY = "portal-board-group";
function storedGroup() {
  try {
    const found = localStorage.getItem(GROUP_KEY);
    return GROUPS.some(([id]) => id === found) ? found : "fila";
  } catch { return "fila"; }
}
const byRank = (a, b) => (a.rank === null) - (b.rank === null) || a.rank - b.rank;

// Colunas por feature, marco, time, pessoa ou complexidade: um cartão que serve a dois marcos aparece nos dois; o total conta cada um uma vez.
function grouped(group, cards, data) {
  const columns = new Map();
  const put = (key, title, card) => columns.set(key, { key, title, cards: [...((columns.get(key) || {}).cards || []), card] });
  if (group === "milestone") data.milestones.forEach((m) => columns.set(m.id, { key: m.id, title: milestoneText(m), cards: [] }));
  cards.forEach((c) => {
    if (group === "milestone") {
      const serves = c.milestones || [];
      if (!serves.length) put("-", "Sem marco", c);
      serves.forEach((m) => put(m.id, milestoneText(m), c));
    } else if (group === "feature") {
      const features = c.feature_titles || [];
      if (c.level === "feature") return; // a feature é o cabeçalho da coluna, não um cartão dela
      if (c.level === "release") put("release", "Releases", c);
      else if (!features.length) put("-", "Sem feature", c);
      if (c.level !== "release") features.forEach((f) => put(f.id, f.title, c));
    } else if (group === "person") put(c.assignee || "-", c.person_name || "Sem pessoa", c);
    else if (group === "complexity") put(c.complexity || "-", LEVELS[c.complexity] || c.complexity || "Sem complexidade", c);
    else put(c.team || "-", c.team_name || "Sem time", c);
  });
  return [...columns.values()].filter((col) => col.cards.length).sort((a, b) => (a.key === "-") - (b.key === "-") || (ORDER[group] ? ORDER[group](a, b) : 0));
}

function Board({ tick, project, capture }) {
  const [group, setGroupState] = useState(storedGroup);
  const setGroup = (next) => {
    try { localStorage.setItem(GROUP_KEY, next); } catch { /* uma janela privada guarda só para a página */ }
    setGroupState(next);
  };
  const [filters, setFilters] = useState(NO_FILTERS);
  const [text, setText] = useState("");
  const [only, setOnly] = useState("");
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [capturing, setCapturing] = useState(Boolean(capture));
  const [dragging, setDragging] = useState(null);
  const board = useResource(read("board", filters), tick);
  const [held, setHeld] = useState(null);   // o último board, para trocar de filtro sem apagar a barra
  const data = board.data || (board.loading ? held : null);
  useEffect(() => { if (board.data) setHeld(board.data); }, [board.data]);
  useEffect(() => { if (capture) setCapturing(true); }, [capture]);

  const cards = data ? Object.fromEntries([...data.columns.flatMap((c) => c.cards), ...data.done].map((c) => [c.id, c])) : {};
  const q = text.trim().toLowerCase();
  const matches = (c) => !q || c.title.toLowerCase().includes(q) || `#${c.id}`.includes(q);
  const count = COUNTS.find(([id]) => id === only);
  const laneCards = (lane) => (lane.lane === "done" ? data.done : lane.cards.map((id) => cards[id])).filter((c) => matches(c) && (!count || count[2](c)));
  const lanes = data ? data.lanes.map((lane) => ({ ...lane, shown: laneCards(lane) })).filter((lane) => !count || lane.shown.length) : [];
  const open = lanes.filter((l) => l.lane !== "done").reduce((n, l) => n + l.shown.length, 0);

  // A Fila: as abertas numa lista só, na ordem do ranking; a posição é a que o servidor conta, com qualquer filtro.
  const queue = lanes.filter((l) => l.lane !== "done").flatMap((l) => l.shown).sort(byRank);
  // O que este agrupamento desenha. Sobre uma leitura incompleta, o vazio fala só do que foi lido.
  const shown = lanes.flatMap((l) => l.shown);
  const columns = data && group !== "fila" && group !== "step" ? grouped(group, shown, data) : [];
  const filtered = Boolean(q || count || Object.values(filters).some(Boolean));
  const none = filtered && !(group === "fila" ? queue : shown).length;
  const clear = () => { setFilters(NO_FILTERS); setText(""); setOnly(""); };
  const ask = (card, target, place) => setAsking({ card, target, place });
  const move = (lane, card, delta) => {
    const target = lane.shown[lane.shown.findIndex((c) => c.id === card.id) + delta];
    if (target) ask(card, target, delta < 0 ? "before" : "after");
  };
  const drag = {
    start: (card) => setDragging(card),
    end: () => setDragging(null),
    accepts: (card) => Boolean(dragging && dragging.id !== card.id && (group === "fila" || dragging.lane === card.lane) && card.lane !== "done"),
    drop: (target) => {
      if (!drag.accepts(target)) return;
      const order = (group === "fila" ? queue : lanes.find((l) => l.lane === target.lane).shown).map((c) => c.id);
      ask(dragging, target, order.indexOf(dragging.id) < order.indexOf(target.id) ? "after" : "before");
      setDragging(null);
    },
  };
  const confirmMove = async () => {
    const { card, target, place } = asking;
    try {
      await write("rank", { spec: card.id, [place]: target.id, version: data.version });
      setNotice({ kind: "ok", text: `#${card.id} movida para ${PLACE[place]} #${target.id}.` });
    } catch (error) {
      setNotice(toNotice(error));
    }
    board.reload();
  };
  const closeCapture = () => { setCapturing(false); if (capture) location.hash = viewHref("board"); };
  const pick = (name) => (value) => setFilters({ ...filters, [name]: value });
  const all = data ? data.columns.flatMap((c) => c.cards) : [];

  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: project }, { text: "Board" }]} title="Board"
      aside="Stories deste repositório por etapa, feature, marco, time, pessoa ou complexidade. Feature, épico e marco são opcionais; o que não tem feature aparece como Avulsa.">
    <${ResourceView} resource=${{ ...board, data }}>${(d) => html`
      <div class="toolbar" data-test="filters">
        <${Segmented} label="Agrupar por" options=${GROUPS} value=${group} onPick=${setGroup} test="board-group" />
        ${d.projects.length ? html`<${Select} label="Projeto" value=${filters.project} all="Todos" options=${d.projects.map((p) => [p.id, p.name])} onPick=${pick("project")} test="filter-project" />` : null}
        ${d.types.length ? html`<${Select} label="Tipo" value=${filters.type} all="Todos" options=${d.types.map((t) => [t.id, t.name])} onPick=${pick("type")} test="filter-type" />` : null}
        <${Select} label="Épico" value=${filters.epic} all="Todos" options=${d.epics.map((e) => [e.id, e.title])} onPick=${pick("epic")} test="filter-epic" />
        ${d.tags.length ? html`<${Select} label="Tag" value=${filters.tag} all="Todas" options=${d.tags.map((t) => [t, t])} onPick=${pick("tag")} test="filter-tag" />` : null}
        ${d.milestones.length ? html`<${Select} label="Marco" value=${filters.milestone} all="Todos" options=${d.milestones.map((m) => [m.id, m.name])} onPick=${pick("milestone")} test="filter-milestone" />` : null}
        ${d.teams.length ? html`<${Select} label="Time" value=${filters.team} all="Todos" options=${d.teams.map((t) => [t, d.team_names[t] || t])} onPick=${pick("team")} test="filter-team" />` : null}
        ${d.people.length ? html`<${Select} label="Pessoa" value=${filters.person} all="Todas" options=${d.people.map((p) => [p, d.person_names[p] || p])} onPick=${pick("person")} test="filter-person" />` : null}
        <${SearchField} label="Filtrar por título ou #id" value=${text} onInput=${setText} test="filter-text" />
        ${d.writable && may(d, "tarefas/capture") ? html`<button type="button" class="btn primary" data-test="capture-open" onClick=${() => setCapturing(true)}>Nova story</button>` : null}
        <span class="note end" data-test="shown">${floor(open, d.partial)} de ${d.total} specs abertas</span>
      </div>
      <${EpicsUnread} epics=${d.epics_unread} retry=${board.reload} />
      <${RoleNote} data=${d} writes=${[["tarefas/capture", "criar story"], ["tarefas/rank", "mudar a ordem"]]} />
      <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
      ${count && !none ? html`<div class="filter-note" role="status"><span>Mostrando <strong>${count[3]}</strong> · ${told("cartão", "cartões")(open, d.partial)}</span>
        <button type="button" class="btn btn-small" onClick=${() => setOnly("")}>Limpar filtro</button></div>` : null}
      ${none ? html`<div class="lane-empty board-none" role="status" data-test="board-none">
          <span>${d.partial ? "Nenhuma spec lida combina com o filtro." : "Nenhuma spec combina com o filtro."}</span>
          <button type="button" class="btn btn-small" data-test="clear-filters" onClick=${clear}>Limpar filtro</button></div>`
      : group === "fila" ? html`<div class="fila" data-test="board" data-group="fila">${queue.length ? html`<ol>${queue.map((card, i) => html`<${Card} card=${card} key=${card.id}
            index=${i} count=${queue.length} place=${card.place} writable=${d.writable && may(d, "tarefas/rank")} drag=${drag} onMove=${(c, delta) => move({ shown: queue }, c, delta)} />`)}</ol>`
          : html`<p class="lane-empty">${d.partial ? "Nenhuma spec lida aqui." : "Nenhuma spec aberta."}</p>`}</div>`
      : group !== "step" && !columns.length ? html`<p class="lane-empty">${shown.length ? "Aqui as features são só o cabeçalho das colunas, e nenhuma outra spec aparece."
          : d.partial ? "Nenhuma spec lida aqui." : "Nenhuma spec aberta."}</p>`
      : group !== "step" ? html`<div class="lanes lanes-group" data-test="board" data-group=${group}>${columns.map((col) => html`<section class="lane" data-test="column" data-stage=${col.key} key=${col.key}
          aria-label=${`${col.title}: ${floor(col.cards.length, d.partial)} specs`}>
        <div class="lane-head"><span class="mark mark-review" aria-hidden="true"></span><h2>${col.title}</h2><span class="note num">${floor(col.cards.length, d.partial)}</span></div>
        <ol>${col.cards.map((card, i) => html`<${Card} card=${card} key=${card.id} index=${i} count=${col.cards.length} writable=${false} drag=${drag} step />`)}</ol></section>`)}</div>`
      : html`<div class=${"lanes" + (lanes.length < 3 ? " lanes-few" : "")} data-test="board">${lanes.map((lane) => html`<section class="lane" data-test="column" data-stage=${lane.lane} key=${lane.lane}
          aria-label=${`${lane.title}: ${lane.shown.length} specs`}>
        <div class="lane-head"><span class=${"mark mark-" + lane.lane} aria-hidden="true"></span><h2>${lane.title}</h2>
          <span class="note num">${floor(lane.count !== undefined && !q && !count ? lane.count : lane.shown.length, d.partial)}</span>
          ${lane.days ? html`<span class="end" title=${`concluídas nos últimos ${lane.days} dias; aparecem as ${lane.shown.length} mais novas`}>${lane.days} dias</span>` : null}</div>
        ${lane.shown.length ? html`<ol>${lane.shown.map((card, i) => html`<${Card} card=${card} key=${card.id} index=${i} count=${lane.shown.length}
            writable=${d.writable && may(d, "tarefas/rank")} drag=${drag} onMove=${(c, delta) => move(lane, c, delta)} />`)}</ol>` : html`<p class="lane-empty">${d.partial ? "Nenhuma spec lida nesta etapa." : "Nenhuma spec nesta etapa."}</p>`}
      </section>`)}</div>`}`}<//>
    ${asking ? html`<${Confirm} action="Mover" onClose=${() => setAsking(null)} onConfirm=${confirmMove}
      text=${`Mover a #${asking.card.id} para ${PLACE[asking.place]} #${asking.target.id}? Isso muda só o rank; a etapa segue a mesma.`} />` : null}
    ${capturing && data && may(data, "tarefas/capture") ? html`<${CaptureDialog} subjects=${data.subjects} defaultSubject=${data.default_subject} onClose=${closeCapture} onDone=${(n) => { setNotice(n); board.reload(); }} />` : null}
  <//>
  ${data ? html`<div class="board-foot" role="group" aria-label="Resumo do quadro">${COUNTS.map(([id, tell, test]) => {
      const said = tell(all.filter(test).length, data.partial);
      return id === "waits" ? html`<a data-count=${id} href=${viewHref("decide")}>${said}</a>`
        : html`<button type="button" aria-pressed=${only === id} data-count=${id} onClick=${() => setOnly(only === id ? "" : id)}>${said}</button>`;
    })}
    <span class="end">${data.writable ? "escritas ligadas" : "só leitura"}</span></div>` : null}`;
}

// O endereço antigo da lista de épicos: a lista é o Portfólio.
function ToPortfolio() {
  useEffect(() => { location.replace("#/portfolio"); }, []);
  return null;
}

export default function TarefasScreen({ view, tick, project }) {
  const [name, arg] = (view || "board").split(/:(.*)/s);
  let body;
  if (name === "spec" && arg) body = html`<${SpecView} id=${arg} tick=${tick} key=${arg} />`;
  else if (name === "epic" && arg) body = html`<${EpicView} id=${arg} tick=${tick} key=${arg} />`;
  else if (name === "epics") body = html`<${ToPortfolio} />`;
  else if (name === "decide") body = html`<${DecideView} tick=${tick} />`;
  else body = html`<${Board} tick=${tick} project=${project} capture=${name === "new"} />`;
  return html`<div class="page" data-test="tarefas" data-view=${name}>${body}</div>`;
}
