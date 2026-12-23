// A tela "Tarefas": o board de specs (colunas por etapa, filtros, rank por arrastar ou teclado, captura), uma spec, um
// épico e o que espera uma decisão. Vistas: "board" (padrão), "new" (o board com a captura aberta), "spec:<id>",
// "epic:<id>", "decide" e "epics", que hoje é o Portfólio. As peças ficam em /static/screens/tarefas/ (a tela é servida
// em /screens/tarefas.js, então os imports são absolutos). Um movimento muda só o rank, depois de confirmar; um board
// que mudou desde a carga responde 409, mostrado e recarregado.
import {
  html, useState, useEffect, useResource, ResourceView, Page, Pill, Tag, Progress, SearchField, Select, ago, plural,
} from "/static/js/kit.js";
import { read, write, viewHref, Notice, toNotice, Dialog, Confirm, SpecView, DecideView, LEVEL_WORD } from "/static/screens/tarefas/detail.js";
import { EpicView } from "/static/screens/tarefas/epic.js";

const PLACE = { before: "antes da", after: "depois da" };

function Marker({ card }) {
  if (card.blocked) return html`<${Pill} tone="critical" data-test="blocked" title=${card.waiting_on.length ? "espera " + card.waiting_on.join(", ") : undefined}>
    ${card.waiting_on.length ? "Em espera" : "Bloqueada"}<//>`;
  if (card.waits) return html`<${Pill} tone="strong">Decidir<//>`;
  if (card.claimed) return html`<${Pill} tone="accent" data-test="claimed" title=${"reservada por " + card.claimed}>Agente ativo<//>`;
  return null;
}

function Card({ card, index, count, writable, onMove, drag }) {
  const movable = Boolean(writable && card.lane !== "done");
  const keys = (event) => {
    if (!movable || !event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    onMove(card, event.key === "ArrowUp" ? -1 : 1);
  };
  const who = [card.team ? html`<strong>${card.team}</strong>` : null, card.assignee].filter(Boolean);
  return html`<li class=${"task-card" + (card.waits ? " waits" : "")} data-test="card" data-id=${card.id} draggable=${movable}
      onDragStart=${(e) => { e.dataTransfer.setData("text/plain", card.id); e.dataTransfer.effectAllowed = "move"; drag.start(card); }}
      onDragEnd=${() => drag.end()}
      onDragOver=${(e) => { if (drag.accepts(card)) e.preventDefault(); }}
      onDrop=${(e) => { e.preventDefault(); drag.drop(card); }}>
    <span class="card-top"><code>${card.id}</code>${card.level ? html`<${Tag} data-test="level">${LEVEL_WORD[card.level] || card.level}<//>` : null}${card.tags.slice(0, 2).map((t) => html`<${Tag} tone="outline">${t}<//>`)}<${Marker} card=${card} /></span>
    <a class="card-title" href=${viewHref("spec:" + card.id)} onKeyDown=${keys} aria-keyshortcuts=${movable ? "Alt+ArrowUp Alt+ArrowDown" : undefined}>${card.title}</a>
    ${(card.features || []).map((id) => html`<span class="card-epic" data-test="feature">Feature · #${id}</span>`)}
    ${card.epic ? html`<span class="card-epic">Épico · ${card.epic.title}${card.epic.wave ? ` · onda ${card.epic.wave}` : ""}</span>`
      : card.loose ? null : (card.epics || []).map((id) => html`<span class="card-epic">Épico · #${id}</span>`)}
    ${card.loose ? html`<span class="card-epic loose" data-test="loose">${card.loose}</span>` : null}
    ${card.malformed && card.malformed.length ? html`<${Tag} tone="critical" data-test="malformed"
      title=${card.malformed.map((m) => `linha ${m.line}: ${m.text}`).join("\n")}>${plural(card.malformed.length, "linha", "linhas")} fora da gramática<//>` : null}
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      const done = await write("capture", { title, problem, subject });
      onDone({ kind: "ok", text: `Criada a #${done.spec}.`, href: viewHref("spec:" + done.spec) });
      onClose();
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  };
  return html`<${Dialog} title="Nova spec" onClose=${onClose} test="capture">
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

// As contagens do rodapé: cada uma filtra o board pelo que conta.
const COUNTS = [
  ["waits", (n) => (n === 1 ? "1 decisão espera por você" : `${n} decisões esperam por você`), (c) => c.waits, "specs que esperam a sua decisão"],
  ["claimed", (n) => plural(n, "reserva de agente ativa", "reservas de agente ativas"), (c) => Boolean(c.claimed), "specs com um agente trabalhando agora"],
  ["blocked", (n) => plural(n, "spec bloqueada", "specs bloqueadas"), (c) => c.blocked, "specs bloqueadas"],
  ["build", (n) => `${n} em execução`, (c) => c.lane === "build", "specs em execução"],
];

function Board({ tick, project, capture }) {
  const [filters, setFilters] = useState({ epic: "", tag: "", team: "", person: "" });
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

  const ask = (card, target, place) => setAsking({ card, target, place });
  const move = (lane, card, delta) => {
    const target = lane.shown[lane.shown.findIndex((c) => c.id === card.id) + delta];
    if (target) ask(card, target, delta < 0 ? "before" : "after");
  };
  const drag = {
    start: (card) => setDragging(card),
    end: () => setDragging(null),
    accepts: (card) => Boolean(dragging && dragging.id !== card.id && dragging.lane === card.lane && card.lane !== "done"),
    drop: (target) => {
      if (!drag.accepts(target)) return;
      const order = lanes.find((l) => l.lane === target.lane).shown.map((c) => c.id);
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
      aside="Specs deste repositório por etapa. Feature e épico são opcionais; sem nenhum dos dois, a spec aparece como Avulsa.">
    <${ResourceView} resource=${{ ...board, data }}>${(d) => html`
      <div class="toolbar" data-test="filters">
        <${Select} label="Épico" value=${filters.epic} all="Todos" options=${d.epics.map((e) => [e.id, e.title])} onPick=${pick("epic")} test="filter-epic" />
        ${d.tags.length ? html`<${Select} label="Tag" value=${filters.tag} all="Todas" options=${d.tags.map((t) => [t, t])} onPick=${pick("tag")} test="filter-tag" />` : null}
        ${d.teams.length ? html`<${Select} label="Time" value=${filters.team} all="Todos" options=${d.teams.map((t) => [t, t])} onPick=${pick("team")} test="filter-team" />` : null}
        ${d.people.length ? html`<${Select} label="Pessoa" value=${filters.person} all="Todas" options=${d.people.map((p) => [p, p])} onPick=${pick("person")} test="filter-person" />` : null}
        <${SearchField} label="Filtrar por título ou #id" value=${text} onInput=${setText} test="filter-text" />
        ${d.writable ? html`<button type="button" class="btn primary" data-test="capture-open" onClick=${() => setCapturing(true)}>Nova spec</button>` : null}
        <span class="note end" data-test="shown">${open} de ${d.total} specs abertas</span>
      </div>
      <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
      ${count ? html`<div class="filter-note" role="status"><span>Mostrando <strong>${count[3]}</strong> · ${plural(open, "cartão", "cartões")}</span>
        <button type="button" class="btn btn-small" onClick=${() => setOnly("")}>Limpar filtro</button></div>` : null}
      <div class=${"lanes" + (lanes.length < 3 ? " lanes-few" : "")} data-test="board">${lanes.map((lane) => html`<section class="lane" data-test="column" data-stage=${lane.lane} key=${lane.lane}
          aria-label=${`${lane.title}: ${lane.shown.length} specs`}>
        <div class="lane-head"><span class=${"mark mark-" + lane.lane} aria-hidden="true"></span><h2>${lane.title}</h2>
          <span class="note num">${lane.count !== undefined && !q && !count ? lane.count : lane.shown.length}</span>
          ${lane.days ? html`<span class="end" title=${`concluídas nos últimos ${lane.days} dias; aparecem as ${lane.shown.length} mais novas`}>${lane.days} dias</span>` : null}</div>
        ${lane.shown.length ? html`<ol>${lane.shown.map((card, i) => html`<${Card} card=${card} key=${card.id} index=${i} count=${lane.shown.length}
            writable=${d.writable} drag=${drag} onMove=${(c, delta) => move(lane, c, delta)} />`)}</ol>` : html`<p class="lane-empty">Nenhuma spec nesta etapa.</p>`}
      </section>`)}</div>`}<//>
    ${asking ? html`<${Confirm} action="Mover" onClose=${() => setAsking(null)} onConfirm=${confirmMove}
      text=${`Mover a #${asking.card.id} para ${PLACE[asking.place]} #${asking.target.id}? Isso muda só o rank; a etapa segue a mesma.`} />` : null}
    ${capturing && data ? html`<${CaptureDialog} subjects=${data.subjects} defaultSubject=${data.default_subject} onClose=${closeCapture} onDone=${(n) => { setNotice(n); board.reload(); }} />` : null}
  <//>
  ${data ? html`<div class="board-foot" role="group" aria-label="Resumo do quadro">${COUNTS.map(([id, say, test]) => html`<button type="button"
      aria-pressed=${only === id} data-count=${id} onClick=${() => setOnly(only === id ? "" : id)}>${say(all.filter(test).length)}</button>`)}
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
