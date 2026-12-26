// A tela "Marcos": as datas combinadas em cartões na ordem da liderança (que os botões e o arrasto mudam), o marco
// escolhido, endereçado por "#/portfolio/marcos/<id>", com motivo, o que o impede, histórico ("pronto quando", o que ele compartilha) e a tabela
// do que falta, cada story com o motivo de estar ali. As contagens são as do `cq specs milestones`; sem previsão, a
// tela não escreve previsão. "Executar o que está pronto" mostra o comando para copiar: o portal não inicia processo.
import {
  html, useState, useResource, ResourceView, Page, Card, Segmented, Select, Pill, TypeTag, Dialog, MilestoneChip,
  STEP_WORD, plural, dayMonth, EffortTotals, NotesCard, may, RoleNote,
} from "/static/js/kit.js";
import { BASE, write, specHref, milestoneHref, FormDialog } from "/static/screens/portfolio/common.js";

const STEP_TONE = { blocked: "critical", done: "ok", build: "accent", review: "accent" };
const PREVIEW = 100;

const countText = (m) => (!m.totals.total ? "sem specs" : m.totals.remaining
  ? `faltam ${m.totals.remaining} de ${plural(m.totals.total, "story", "stories")}`
  : plural(m.totals.total, "story entregue", "stories entregues"));
const share = (m) => (m.totals.total ? Math.round((m.totals.done / m.totals.total) * 100) : 0);

function Cards({ list, current, onPick, onOrder }) {
  const [dragged, setDragged] = useState("");
  const ids = list.filter((m) => m.orderable).map((m) => m.id);
  // `ids` na nova ordem, com `id` no lugar `to`.
  const move = (id, to) => {
    const next = ids.filter((x) => x !== id);
    next.splice(to, 0, id);
    onOrder(next);
  };
  return html`<div class="marco-cards" role="group" aria-label="Marcos na ordem da liderança">${list.map((m) => {
    const at = ids.indexOf(m.id);
    const movable = Boolean(onOrder && at >= 0);
    return html`<div class="marco-slot" key=${m.id} draggable=${movable}
        onDragStart=${(e) => { e.dataTransfer.setData("text/plain", m.id); e.dataTransfer.effectAllowed = "move"; setDragged(m.id); }}
        onDragEnd=${() => setDragged("")}
        onDragOver=${(e) => { if (movable && dragged && dragged !== m.id) e.preventDefault(); }}
        onDrop=${(e) => { e.preventDefault(); if (movable && dragged && dragged !== m.id) move(dragged, at); setDragged(""); }}>
      <button type="button" class="marco-card" data-marco=${m.id} aria-pressed=${m.id === current} onClick=${() => onPick(m.id)}>
        <span class="marco-top"><span class="marco-day num">${dayMonth(m.due) || "sem data"}</span>
          ${m.situation ? html`<${Pill} tone=${m.situation.tone}>${m.situation.word}<//>` : null}</span>
        <span class="marco-name">${m.order ? `${m.order}º · ` : ""}${m.name}</span>
        ${m.motive ? html`<span class="marco-motive">${m.motive}</span>` : null}
        <span class="marco-track"><span style=${{ width: share(m) + "%" }}></span></span>
        <span class="marco-count">${countText(m)}${m.impediments ? ` · ${plural(m.impediments, "impedimento", "impedimentos")}` : ""}</span></button>
      ${movable ? html`<span class="marco-moves">
        <button type="button" class="btn btn-small" data-test="milestone-up" disabled=${at === 0} title="Mover para cima"
          aria-label=${`Mover ${m.name} para cima na ordem`} onClick=${() => move(m.id, at - 1)}>↑</button>
        <button type="button" class="btn btn-small" data-test="milestone-down" disabled=${at === ids.length - 1} title="Mover para baixo"
          aria-label=${`Mover ${m.name} para baixo na ordem`} onClick=${() => move(m.id, at + 1)}>↓</button></span>` : null}</div>`;
  })}</div>`;
}

const changed = (value) => (/^\d{4}-\d{2}-\d{2}$/.test(value) ? dayMonth(value) : value);

function Impediments({ list }) {
  return html`<div class="marco-impede" data-test="impediments"><h3>O que impede</h3>
    ${list.length ? html`<ul>${list.map((i) => html`<li key=${i.spec}><a href=${specHref(i.spec)}>${i.title || "#" + i.spec}</a>
      <span class="muted"> · ${i.why === "blocked" ? "bloqueada" : "outra spec espera por ela"}${i.waiting.length ? `, esperada por ${i.waiting.map((w) => "#" + w).join(", ")}` : ""}</span></li>`)}</ul>`
      : html`<p class="muted">Nada bloqueado nem esperado neste marco.</p>`}</div>`;
}

function History({ rows }) {
  return html`<div class="marco-history" data-test="history"><h3>Histórico</h3>
    ${rows.length ? html`<ul>${rows.map((r, n) => html`<li key=${n}><strong>${r.label}: ${changed(r.from)} → ${changed(r.to)}</strong>
      <span class="muted">${[dayMonth(r.at.slice(0, 10)), r.who ? `por ${r.who}${r.agent ? " (agente)" : ""}` : ""].filter(Boolean).join(" · ")}</span>
      ${r.why ? html`<span>${r.why}</span>` : null}</li>`)}</ul>` : html`<p class="muted">Nenhuma mudança registrada.</p>`}</div>`;
}

function Selected({ m, dates, links, onDate, onLink, onRun }) {
  const forecast = m.forecast;
  const chance = forecast && forecast.chance !== null && m.due ? ` Chance de cumprir ${dayMonth(m.due)}: ${forecast.chance}%.` : "";
  return html`<${Card} class="card marco-sel" aria-label="Marco selecionado"><div class="marco-head">
      <div class="marco-title"><h2>${m.due ? `${m.name} · ${dayMonth(m.due)}` : m.name}</h2>
        ${forecast ? html`<p data-test="forecast">Previsão: ${dayMonth(forecast.date)}, com 85% de confiança.${chance}</p>` : null}
        <span class="note">${[m.owner ? `Dono ${m.owner}` : "", m.epics ? plural(m.epics, "épico", "épicos") : ""].filter(Boolean).join(" · ")}</span>
        ${m.motive ? html`<p data-test="motive"><strong>Motivo:</strong> ${m.motive}</p>` : null}
        ${m.text ? html`<p class="muted">${m.text}</p>` : null}</div>
      <div class="page-actions">
        ${dates ? html`<button type="button" class="btn" onClick=${onDate}>Mudar data</button>` : null}
        ${links ? html`<button type="button" class="btn" onClick=${onLink}>Ligar spec</button>` : null}
        ${m.command ? html`<button type="button" class="btn run" onClick=${onRun}>Executar o que está pronto</button>` : null}</div></div>
    <div class="marco-blocks">
      ${m.done_when.length ? html`<div class="marco-when"><h3>Pronto quando</h3><ul>${m.done_when.map((r) => html`<li>
        <span aria-label=${r.done ? "feito" : "em aberto"}>${r.done ? "✓" : "○"}</span>${r.text}</li>`)}</ul></div>` : null}
      <div class="marco-shared"><h3>Compartilhado com outros marcos</h3>
        ${m.shared.length ? html`<ul>${m.shared.map((s) => html`<li><a href=${specHref(s.spec)}>${s.title}</a>
          <span class="muted"> · também serve a ${s.others.map((o) => `${o.name}${o.due ? ` (${dayMonth(o.due)})` : ""}`).join(", ")}. ${s.holds}</span></li>`)}</ul>`
          : html`<p class="muted">Nada em aberto aqui serve a outro marco.</p>`}</div>
      <${Impediments} list=${m.impediments} />
      <${History} rows=${m.history} /></div><//>`;
}

function Stories({ m }) {
  const [view, setView] = useState("missing");
  const [kind, setKind] = useState("");
  const [all, setAll] = useState(false);
  const types = [...new Map(m.rows.filter((r) => r.type).map((r) => [r.type_id, r.type]))];
  const rows = m.rows.filter((r) => (view === "all" || !r.done) && (!kind || r.type_id === kind));
  const shown = all ? rows : rows.slice(0, PREVIEW);
  const blocked = m.rows.filter((r) => r.step === "blocked").length;
  const summary = [`${m.totals.remaining} de ${plural(m.totals.total, "story", "stories")} em aberto`,
    blocked ? plural(blocked, "bloqueada", "bloqueadas") : "", m.waiting ? (m.waiting === 1 ? "1 espera você" : `${m.waiting} esperam você`) : ""].filter(Boolean).join(" · ");
  return html`<section class="card card-flush" aria-label="Stories do marco" data-test="marco-stories">
    <div class="marco-bar"><h2>${view === "all" ? "Tudo" : "O que falta"}</h2><span class="note">${summary}</span><span class="spacer"></span>
      ${types.length ? html`<${Select} label="Tipo" value=${kind} all="Todos" options=${types} onPick=${setKind} />` : null}
      <${Segmented} label="Mostrar" options=${[["missing", "O que falta"], ["all", "Tudo"]]} value=${view} onPick=${setView} /></div>
    <div class="scroll-x"><table class="table marco-table"><thead><tr><th>Story</th><th>Etapa</th><th>Quem</th><th>Por que está aqui</th><th>Também serve a</th></tr></thead>
      <tbody>${shown.map((r) => html`<tr key=${r.id} data-story=${r.id}>
        <td><span class="marco-id"><code>${r.id}</code><${TypeTag} id=${r.type_id} name=${r.type} /></span>
          <a href=${specHref(r.id)}>${r.title}</a><span class="sub">${r.place}</span></td>
        <td><${Pill} tone=${r.waits ? "strong" : STEP_TONE[r.step] || "neutral"}>${r.waits ? "Espera você" : STEP_WORD[r.step] || "Sem etapa"}<//>
          ${r.tasks.total ? html`<span class="sub">${r.tasks.done} de ${r.tasks.total} tasks</span>` : null}</td>
        <td>${r.who || ""}</td><td>${r.why}</td>
        <td><span class="marco-also">${r.also.map((a) => html`<${MilestoneChip} milestone=${a} />`)}</span></td></tr>`)}
        ${rows.length ? null : html`<tr><td colspan="5" class="muted">${m.rows.length ? "Nada em aberto neste marco." : "Nenhuma spec cita este marco."}</td></tr>`}</tbody></table></div>
    ${shown.length < rows.length ? html`<button type="button" class="more" onClick=${() => setAll(true)}>Mostrar as ${rows.length}</button>` : null}</section>`;
}

export function MarcosView({ tick, item: id }) {
  const [error, setError] = useState("");
  const pick = (next) => { location.hash = milestoneHref(next); };
  const [asking, setAsking] = useState("");
  const [was, setWas] = useState("");   // the date on screen when the dialog opened: what the write expects
  const res = useResource(`${BASE}/marcos${id ? "?id=" + encodeURIComponent(id) : ""}`, tick);
  const [held, setHeld] = useState(null);
  const data = res.data || (res.loading ? held : null);
  if (res.data && res.data !== held) setHeld(res.data);
  const m = data && data.selected;
  const save = (name) => async (values) => {
    const done = await write(name, values).catch((e) => { res.reload(); throw e; });
    if (done.milestone && name === "milestone-new") pick(done.milestone);
    res.reload();
  };
  const reorder = async (order) => {
    setError("");
    try {
      await write("milestone-order", { order, version: data.version });
    } catch (e) {
      setError(e.message);
    }
    res.reload();
  };
  const actions = html`<a class="btn" href="#/portfolio/gantt">Ver no Gantt</a>
    ${data && data.writable && may(data, "portfolio/milestone-new") ? html`<button type="button" class="btn primary" onClick=${() => setAsking("new")}>Novo marco</button>` : null}`;
  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: "Marcos" }]} title="Marcos" actions=${actions}
      lead="Datas de entrega combinadas e o que falta para cada uma. Uma story pode servir a vários marcos, de épicos diferentes. As dependências entram sozinhas.">
    <${ResourceView} resource=${{ ...res, data }}>${(d) => html`${d.writable ? html`<${RoleNote} data=${d} writes=${[["portfolio/milestone-new", "criar marco"],
        ["portfolio/milestone-order", "mudar a ordem"], ["portfolio/milestone-date", "mudar a data"], ["portfolio/milestone-link", "ligar spec"]]} />` : null}${d.milestones.length ? html`
      ${error ? html`<p class="notice notice-error" role="alert">${error}</p>` : null}
      <${Cards} list=${d.milestones} current=${m && m.id} onPick=${pick} onOrder=${d.writable && may(d, "portfolio/milestone-order") ? reorder : null} />
      ${m ? html`<${Selected} m=${m} dates=${d.writable && may(d, "portfolio/milestone-date")}
        links=${d.writable && may(d, "portfolio/milestone-link")} onDate=${() => { setWas(m.due || ""); setAsking("date"); }} onLink=${() => setAsking("link")} onRun=${() => setAsking("run")} />
        <${EffortTotals} path=${`${BASE}/effort-milestone?id=${encodeURIComponent(m.id)}`} tick=${tick} key=${"effort-" + m.id} />
        <${Stories} m=${m} key=${m.id} />
        <${NotesCard} kind="milestone" id=${m.id} tick=${tick} key=${"notes-" + m.id} />` : null}`
      : html`<${Card} data-test="no-milestone"><h2>Nenhum marco declarado</h2>
          <p>Um marco é uma data de entrega combinada, com o que precisa estar pronto até ela. Ligue specs, features ou épicos a ele: as dependências entram sozinhas.</p>
          ${d.writable && may(d, "portfolio/milestone-new") ? html`<p class="sub-head"><button type="button" class="btn primary" onClick=${() => setAsking("new")}>Criar o primeiro marco</button></p>` : null}<//>`}`}<//>
    ${asking === "new" ? html`<${FormDialog} title="Novo marco" action="Criar" onClose=${() => setAsking("")} onSubmit=${save("milestone-new")}
      fields=${[{ name: "name", label: "Nome" }, { name: "due", label: "Data", type: "date" }]} />` : null}
    ${asking === "date" && m ? html`<${FormDialog} title=${`Mudar a data de ${m.name}`} action="Mudar data" onClose=${() => setAsking("")}
      onSubmit=${(v) => save("milestone-date")({ milestone: m.id, was, ...v })} fields=${[{ name: "due", label: "Nova data", type: "date", value: m.due || "" },
        { name: "why", label: "Motivo da mudança" }]}
      note="As stories compartilhadas passam a valer pelo marco mais próximo." />` : null}
    ${asking === "link" && m ? html`<${FormDialog} title=${`Ligar uma spec a ${m.name}`} action="Ligar" onClose=${() => setAsking("")}
      onSubmit=${(v) => save("milestone-link")({ milestone: m.id, ...v })} fields=${[{ name: "spec", label: "Spec",
        options: data.specs.map((s) => [s.id, `#${s.id} ${s.title}`]) }]} />` : null}
    ${asking === "run" && m ? html`<${Dialog} title="Executar o que está pronto" onClose=${() => setAsking("")} test="run">
      <p>Copie o comando e rode no agente; o portal não inicia processo.</p><code class="command">${m.command}</code>
      <div class="dialog-actions"><button type="button" class="btn primary" onClick=${() => setAsking("")}>Fechar</button></div><//>` : null}<//>`;
}
