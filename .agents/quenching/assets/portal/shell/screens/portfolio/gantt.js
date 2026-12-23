// O Gantt da tela Portfólio: uma linha compacta por épico e por spec, a coluna de nomes fixa à esquerda, os meses e as
// semanas no topo e a marca de hoje. Uma barra vai do início ao fim da própria spec (uma spec só com meta é um losango);
// datas nunca são derivadas aqui. A situação vai na legenda e no texto da linha, então a cor nunca a carrega sozinha.
import {
  html, useState, useResource, ResourceView, Page, Card, Kpi, Segmented, Select, plural, shortDate,
} from "/static/js/kit.js";

const DAY = 86_400_000;
const PER_DAY = { week: 46 / 7, month: 22 / 7 };
const LEFT = 320;
const MONTH = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];
const STATE = { done: "Concluída", build: "Execução e revisão", design: "Desenho e triagem", blocked: "Bloqueada" };
const FILL = { done: "ok", build: "running", design: "", blocked: "critical" };
const parse = (iso) => Date.parse(iso + "T00:00:00Z");
const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
const specHref = (id) => "#/tarefas/" + encodeURIComponent("spec:" + id);

// A escala: do início da semana da primeira data a pelo menos oito semanas depois de hoje.
function scale(bars, today, zoom) {
  const times = bars.flatMap((b) => [parse(b.start), parse(b.end)]);
  const first = Math.min(...times, parse(today)) - 7 * DAY;
  const from = first - ((new Date(first).getUTCDay() + 6) % 7) * DAY;
  const to = Math.max(...times.map((t) => t + 14 * DAY), parse(today) + 56 * DAY);
  const perDay = PER_DAY[zoom] || PER_DAY.week;
  const months = [], weeks = [];
  for (let t = from; t <= to; t += DAY) {
    const day = new Date(t);
    if (t === from || day.getUTCDate() === 1) months.push(t);
    if (day.getUTCDay() === 1) weeks.push(t);
  }
  if (months.length > 1 && ((months[1] - months[0]) / DAY) * perDay < 60) months.shift(); // o nome não cabe
  return { x: (ms) => ((ms - from) / DAY) * perDay, width: ((to - from) / DAY) * perDay, months, weeks };
}

function Bar({ bar, axis }) {
  const left = axis.x(parse(bar.start));
  const width = Math.max(8, axis.x(parse(bar.end) + DAY) - left);
  const percent = bar.tasks.total ? `${Math.round((bar.tasks.done / bar.tasks.total) * 100)}%` : "";
  const tip = `#${bar.id} ${bar.title}: ${bar.milestone ? "meta " + shortDate(bar.end) : `${shortDate(bar.start)} a ${shortDate(bar.end)}`} · ${STATE[bar.state]}${bar.critical ? " · caminho crítico" : ""}${bar.slip_days ? ` · atrasada ${bar.slip_days} dias` : ""}`;
  return html`${bar.milestone ? html`<span class="gantt-goal" title=${tip} style=${{ left: left - 7 + "px" }}></span>`
    : html`<span class=${`gantt-bar bar-${bar.state}` + (bar.critical ? " bar-critical" : "")} title=${tip} style=${{ left: left + "px", width: width + "px" }}><span>${width > 40 ? percent : ""}</span></span>`}
    ${bar.slip_days ? html`<span class="gantt-slip" style=${{ left: (bar.milestone ? left + 14 : left + width + 6) + "px" }}>+${bar.slip_days} d</span>` : null}`;
}

function SpecRow({ bar, axis }) {
  const facts = [STATE[bar.state], bar.critical ? "caminho crítico" : "", bar.person, bar.depends_on.length ? `depois de ${bar.depends_on.map((d) => "#" + d).join(", ")}` : ""];
  return html`<div class="gantt-row" data-bar=${bar.id} data-critical=${bar.critical ? "yes" : "no"} data-milestone=${bar.milestone ? "yes" : "no"}>
    <div class="gantt-left"><span class=${"dot " + (FILL[bar.state] ? "dot-" + FILL[bar.state] : "")} aria-hidden="true"></span>
      <div class="gantt-name"><a href=${specHref(bar.id)} title=${bar.title}>${bar.title}</a><span class="sub">${["#" + bar.id, ...facts].filter(Boolean).join(" · ")}</span></div></div>
    <div class="gantt-lane"><${Bar} bar=${bar} axis=${axis} /></div></div>`;
}

function GroupRow({ group, bars, axis, open, onToggle }) {
  const left = group.id ? axis.x(parse(group.start)) : 0;
  const width = group.id ? axis.x(parse(group.end) + DAY) - left : 0;
  const { done = 0, total = 0 } = group.progress || {};
  const share = total ? Math.round((done / total) * 100) : 0;
  return html`<div class="gantt-row of-epic" data-epic=${group.id || "none"}>
    <div class="gantt-left"><button type="button" class="fold" aria-expanded=${open} aria-label=${`${open ? "Recolher" : "Abrir"} ${group.title}`} onClick=${onToggle}>${open ? "▾" : "▸"}</button>
      ${group.position ? html`<span class="note num">${String(group.position).padStart(2, "0")}</span>` : null}
      <div class="gantt-name">${group.id ? html`<a href=${"#/tarefas/" + encodeURIComponent("epic:" + group.id)} title=${group.title}>${group.title}</a>` : html`<strong>${group.title}</strong>`}
        <span class="sub">${group.id ? `${plural(total, "spec", "specs")} · ${share}%` : ""}${group.id && bars.length < total ? ` · ${bars.length} com data` : group.id ? "" : plural(bars.length, "spec com data", "specs com data")}</span></div></div>
    <div class="gantt-lane">${group.id ? html`<span class="gantt-epic" style=${{ left: left + "px", width: width + "px" }} title=${`${group.title}: ${shortDate(group.start)} a ${shortDate(group.end)}, ${share}% concluído`}>
      <span style=${{ width: share + "%" }}></span></span>` : null}</div></div>`;
}

function Timeline({ data, closed, toggle }) {
  const axis = scale(data.bars, data.today, data.zoom);
  const byStart = (a, b) => a.start.localeCompare(b.start) || a.id.localeCompare(b.id, undefined, { numeric: true });
  const loose = data.bars.filter((b) => !data.groups.some((g) => g.id === b.epic));
  const groups = [...data.groups.map((g) => ({ ...g, bars: data.bars.filter((b) => b.epic === g.id).sort(byStart) })),
    ...(loose.length ? [{ id: "", title: "Fora de épico", bars: [...loose].sort(byStart) }] : [])];
  return html`<div class="gantt" data-test="gantt" data-zoom=${data.zoom} tabindex="0" role="region" aria-label="Linha do tempo das specs com data">
    <div class="gantt-inner" style=${{ minWidth: LEFT + axis.width + "px" }}>
      <div class="gantt-today" data-test="today-line" data-today=${data.today} style=${{ left: LEFT + axis.x(parse(data.today)) + "px" }}><span>hoje · ${shortDate(data.today)}</span></div>
      <div class="gantt-head"><div class="gantt-left">Épico e specs<span class="sub">${plural(data.groups.length, "épico", "épicos")} · ${plural(data.bars.length, "spec com data", "specs com data")}</span></div>
        <div class="gantt-lane">${axis.months.map((t) => html`<span class="gantt-month" style=${{ left: axis.x(t) + "px" }}>${MONTH[new Date(t).getUTCMonth()]} ${String(new Date(t).getUTCFullYear()).slice(2)}</span>`)}
          ${axis.weeks.map((t) => html`<span class="gantt-week" data-tick=${iso(t)} style=${{ left: axis.x(t) + "px" }}>${data.zoom === "week" ? `${iso(t).slice(8)}.${iso(t).slice(5, 7)}` : ""}</span>`)}</div></div>
      ${groups.map((g) => html`<${GroupRow} key=${"g" + g.id} group=${g} bars=${g.bars} axis=${axis} open=${!closed.includes(g.id)} onToggle=${() => toggle(g.id)} />
        ${closed.includes(g.id) ? null : g.bars.map((b) => html`<${SpecRow} key=${b.id} bar=${b} axis=${axis} />`)}`)}
    </div></div>`;
}

function BarTable({ bars }) {
  return html`<details class="card" data-test="gantt-table"><summary>As mesmas barras em tabela</summary><div class="scroll-x"><table class="table">
    <thead><tr><th>Spec</th><th>Início</th><th>Fim</th><th>Situação</th><th>Caminho</th><th>Atraso</th></tr></thead>
    <tbody>${bars.map((b) => html`<tr data-bar-row=${b.id}><td>#${b.id} ${b.title}</td><td class="num">${b.milestone ? "só a meta" : shortDate(b.start)}</td><td class="num">${shortDate(b.end)}</td>
      <td>${STATE[b.state]}</td><td>${b.critical ? "crítico" : "fora do crítico"}</td><td>${b.slip_days ? plural(b.slip_days, "dia", "dias") : "nenhum"}</td></tr>`)}</tbody></table></div></details>`;
}

export function GanttView({ base, tick }) {
  const [epic, setEpic] = useState("");
  const [zoom, setZoom] = useState("week");
  const [closed, setClosed] = useState([]);
  const res = useResource(`${base}/gantt?${new URLSearchParams(epic ? { epic, zoom } : { zoom })}`, tick);
  const toggle = (id) => setClosed(closed.includes(id) ? closed.filter((c) => c !== id) : [...closed, id]);
  return html`<${Page} crumbs=${[{ text: "Specs" }, { text: "Gantt" }]} title="Gantt"
      lead="Specs no tempo, por épico, com as datas que o store guarda. Uma spec sem data aparece no fim da página e nunca na linha do tempo.">
    <${ResourceView} resource=${res}>${(d) => {
      const late = d.bars.filter((b) => b.slip_days > 0), blocked = d.bars.filter((b) => b.state === "blocked");
      const names = (list) => list.slice(0, 3).map((b) => b.title).join(", ");
      return html`
      <div class="toolbar">
        <${Segmented} label="Escala" options=${[["week", "Semanas"], ["month", "Meses"]]} value=${zoom} onPick=${setZoom} test="gantt-zoom" />
        <${Select} label="Épico" value=${epic} all="Todos" options=${d.epics.map((e) => [e.id, e.title])} onPick=${setEpic} test="gantt-epic" />
        <button type="button" class="btn" onClick=${() => setClosed([])}>Expandir tudo</button>
        <button type="button" class="btn" onClick=${() => setClosed(["", ...d.groups.map((g) => g.id)])}>Recolher tudo</button>
        <a class="btn primary" href="#/portfolio">Priorizar no Portfólio</a></div>
      ${d.bars.length ? html`<section class="card card-flush" aria-label="Linha do tempo"><${Timeline} data=${d} closed=${closed} toggle=${toggle} />
        <div class="legend"><span><span class="swatch-epic"></span>Épico (cor de destaque = concluído)</span><span><span class="swatch seg-done"></span>Concluída</span>
          <span><span class="swatch seg-build"></span>Execução e revisão</span><span><span class="swatch seg-design"></span>Desenho e triagem</span>
          <span><span class="swatch seg-blocked"></span>Bloqueada</span><span><span class="swatch-goal"></span>Só a meta</span><span><span class="swatch swatch-critical"></span>Caminho crítico</span></div></section>
        <div class="kpis"><${Kpi} label="Specs em atraso" value=${late.length} text=${names(late) || "nenhuma passa da sua data"} />
          <${Kpi} label="Itens bloqueados" value=${blocked.length} text=${names(blocked) || "nenhum com data"} />
          <${Kpi} label="Sem data" value=${d.undated.length} text="specs abertas fora da linha do tempo" /></div>
        <p class="note" data-test="critical-path">${d.critical_path.length ? `Caminho crítico: ${d.critical_path.map((i) => "#" + i).join(" → ")}` : "Sem caminho crítico."}</p>
        <${BarTable} bars=${d.bars} />`
        : html`<${Card}><p data-test="gantt-empty">Nada para desenhar: ${d.reason}.</p><//>`}
      <details class="card" data-test="undated"><summary>Sem data (${d.undated.length})</summary>
        ${d.undated.length ? html`<ul class="rows">${d.undated.map((u) => html`<li data-undated=${u.id}><code>${u.id}</code><a href=${specHref(u.id)}>${u.title}</a></li>`)}</ul>`
          : html`<p class="muted">Toda spec desta vista tem data.</p>`}</details>`;
    }}<//><//>`;
}
