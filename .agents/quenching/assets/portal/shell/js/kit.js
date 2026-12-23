// O kit comum do portal (porte de bricksmith static/js/kit.js): a base de componentes vendorizada, o cliente da API,
// o hook de carga e a biblioteca de estados. As telas importam só daqui ("/static/js/kit.js"), então toda tela parece
// e falha do mesmo jeito. Dado é escrito como texto (escapado pelo Preact), nunca como markup; um estado sempre leva
// a sua palavra, nunca só a cor.
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo,
} from "/static/vendor/htm-preact-standalone.module.js";

export { html, render, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo };

// O conjunto de ícones, por nome: um traço de 24x24 cada um, escrito para este portal.
export const ICONS = {
  home: "M4 11l8-7 8 7v9h-5v-6H9v6H4z",
  portfolio: "M3 8h18v12H3zM9 8V4h6v4M3 13h18",
  gantt: "M4 3v17h17M8 7h7M10 12h9M8 16h5",
  board: "M4 4h4v16H4zM10 4h4v9h-4zM16 4h4v6h-4z",
  settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  deploy: "M12 16V4M8 8l4-4 4 4M4 15v5h16v-5",
  help: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8v.01",
  panel: "M4 5h16v14H4zM4 10h16",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
  bell: "M6 9a6 6 0 0 1 12 0c0 6 2 8 2 8H4s2-2 2-8M10 21h4",
  sun: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 3v2M12 19v2M3 12h2M19 12h2M6 6l1 1M17 17l1 1M6 18l1-1M17 7l1-1",
  moon: "M20 14A8 8 0 0 1 10 4a8 8 0 1 0 10 10z",
  plus: "M12 5v14M5 12h14",
  chevron: "M6 9l6 6 6-6",
};

export function Icon({ name, size = 16, width = 1.8 }) {
  return html`<svg class="icon" width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width=${width} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${ICONS[name] || ICONS.panel} /></svg>`;
}

export const STATES = ["ok", "unknown", "running", "attention", "critical"];
const SYMBOL = { ok: "✓", unknown: "?", running: "↻", attention: "!", critical: "✕" };
const WORD = { ok: "ok", unknown: "desconhecido", running: "rodando", attention: "atenção", critical: "crítico" };

export class ApiError extends Error {
  constructor(message, status, offline = false, code = "", body = null) {
    super(message);
    this.status = status;
    this.offline = offline;
    this.code = code;
    this.body = body;
  }
}

// O último ETag e o dado de cada GET: um 304 do servidor devolve o dado guardado, e o polling não transfere nada
// quando nada mudou.
const validated = new Map();

// GET (ou POST com corpo JSON) de um caminho da API; uma recusa lança a sua mensagem, um servidor inalcançável lança
// offline.
export async function api(path, { method = "GET", body } = {}) {
  const headers = { accept: "application/json" };
  if (body !== undefined) headers["content-type"] = "application/json";
  const held = method === "GET" ? validated.get(path) : undefined;
  if (held) headers["if-none-match"] = held.etag;
  let reply;
  try {
    reply = await fetch(path, {
      method, credentials: "same-origin", cache: "no-store", headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("O servidor do portal não responde.", 0, true);
  }
  if (reply.status === 304 && held) return held.data;
  const text = await reply.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!reply.ok) {
    const message = reply.status === 401 ? "A sessão terminou: abra o portal de novo pelo link que `cq portal serve` imprimiu."
      : (data && (data.message || data.error)) || `O servidor respondeu ${reply.status}.`;
    throw new ApiError(message, reply.status, false, (data && data.code) || "", data);
  }
  const etag = reply.headers.get("etag");
  if (method === "GET" && etag) validated.set(path, { etag, data });
  return data;
}

// Um recurso: carrega quando `path` muda, recarrega em silêncio quando `tick` anda e mantém o dado na tela enquanto isso.
// `stamp` é a hora da última resposta: anda também quando um 304 devolve o mesmo dado.
export function useResource(path, tick) {
  const [state, setState] = useState({ data: null, error: null, loading: Boolean(path), stamp: 0 });
  const seq = useRef(0);
  const load = useCallback(async (silent) => {
    if (!path) return;
    const mine = ++seq.current;
    if (!silent) setState({ data: null, error: null, loading: true, stamp: 0 });
    try {
      const data = await api(path);
      if (mine === seq.current) setState({ data, error: null, loading: false, stamp: Date.now() });
    } catch (error) {
      if (mine === seq.current) setState((old) => ({ data: silent ? old.data : null, error, loading: false, stamp: old.stamp }));
    }
  }, [path]);
  useEffect(() => { load(false); }, [path]);
  useEffect(() => { if (tick) load(true); }, [tick]);
  return { ...state, reload: () => load(true) };
}

// ---- datas e idades -------------------------------------------------------------------------------------------

const two = (n) => String(n).padStart(2, "0");
// "18.12" (o ano só quando não é o corrente) de uma data ISO; o texto original quando não é uma data.
export function shortDate(iso) {
  const found = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
  if (!found) return iso || "";
  const year = Number(found[1]) === new Date().getFullYear() ? "" : `.${found[1]}`;
  return `${found[3]}.${found[2]}${year}`;
}
export function longDate(when) { return `${two(when.getDate())}.${two(when.getMonth() + 1)}.${when.getFullYear()}`; }
export function clock(iso) {
  const when = new Date(iso);
  return Number.isNaN(when.getTime()) ? "" : `${two(when.getHours())}:${two(when.getMinutes())}`;
}
export function ago(days) {
  if (days === null || days === undefined) return "";
  if (days < 1) return "hoje";
  if (days < 14) return `há ${days} d`;
  if (days < 61) return `há ${Math.floor(days / 7)} sem`;
  return `há ${Math.floor(days / 30)} meses`;
}
export const daysSince = (iso) => {
  const found = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
  return found ? Math.max(0, Math.floor((Date.now() - new Date(+found[1], found[2] - 1, +found[3])) / 86_400_000)) : null;
};
// "Onda 2 · Telas"; só "Onda 2" quando a onda não tem outro nome.
export const waveName = (wave) => (wave.wave && !/^Onda \d+$/.test(wave.title) ? `Onda ${wave.wave} · ${wave.title}` : wave.title);
export const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

// ---- componentes ---------------------------------------------------------------------------------------------

// A página de uma tela: a trilha, o título com o texto ao lado ou embaixo, as ações à direita e os blocos.
export function Page({ crumbs = [], title, aside, lead, actions, badges, children }) {
  return html`<div class="page">
    <nav class="crumbs" aria-label="Trilha">${crumbs.map((c, i) => {
      const last = i === crumbs.length - 1;
      return html`${i ? html`<span class="crumb-sep" aria-hidden="true">›</span>` : null}
        ${last ? html`<strong aria-current="page">${c.text}</strong>` : c.href ? html`<a href=${c.href}>${c.text}</a>` : html`<span>${c.text}</span>`}`;
    })}</nav>
    <div class="page-body">
      ${title ? html`<header class="page-head">
        <div class="page-title">${badges ? html`<div class="badges">${badges}</div>` : null}
          <h1>${title}</h1>${aside ? html`<span class="page-aside">${aside}</span>` : null}
          ${lead ? html`<p>${lead}</p>` : null}</div>
        ${actions ? html`<div class="page-actions">${actions}</div>` : null}</header>` : null}
      ${children}
    </div></div>`;
}

// Um cartão com título e, à direita, uma linha de apoio; `flush` tira o respiro para uma tabela ou lista encostar.
export function Card({ title, note, flush, tone, children, ...rest }) {
  return html`<section class=${"card" + (flush ? " card-flush" : "") + (tone ? " card-" + tone : "")} ...${rest}>
    ${title ? html`<header class="card-head"><h2>${title}</h2>${note ? html`<span class="note">${note}</span>` : null}</header>` : null}
    ${children}</section>`;
}

// Um número com o seu rótulo e a linha que o explica.
export function Kpi({ label, value, unit, text, source, bar, waits, href }) {
  const body = html`<span class="kpi-label">${label}</span>
    <span class="kpi-line"><span class="kpi-value">${value}</span>${unit ? html`<span class="kpi-unit">${unit}</span>` : null}</span>
    ${bar && bar.some(([, n]) => n > 0) ? html`<${SegBar} parts=${bar} thin />` : null}
    ${text ? html`<span class="kpi-text">${text}</span>` : null}
    ${source ? html`<span class="kpi-text">fonte: ${source}</span>` : null}`;
  const name = "kpi" + (waits ? " kpi-waits" : "");
  return href ? html`<a class=${name} href=${href} data-test="kpi">${body}</a>` : html`<div class=${name} data-test="kpi">${body}</div>`;
}

export const SEGMENT_WORD = {
  done: "concluídas", build: "em execução e revisão", design: "em desenho e triagem", blocked: "bloqueadas",
};

// Uma barra de partes proporcionais: `[[estado, quantidade]]`. As quantidades vão no rótulo, nunca só na cor.
export function SegBar({ parts, thin, label }) {
  const shown = parts.filter(([, n]) => n > 0);
  const text = label || shown.map(([name, n]) => `${n} ${SEGMENT_WORD[name] || WORD[name] || name}`).join(", ") || "nada ainda";
  return html`<span class=${"segbar" + (thin ? " segbar-thin" : "")} role="img" aria-label=${text} title=${text}>
    ${shown.map(([name, n]) => html`<span class=${"seg seg-" + name} style=${{ flexGrow: n }}></span>`)}</span>`;
}

// O avanço de uma spec: a barra fina e "3/7".
export function Progress({ done, total, tone = "build", unit = "" }) {
  return html`<span class="progress"><span class="track"><span class=${"fill seg-" + tone}
    style=${{ width: (total ? Math.round((done / total) * 100) : 0) + "%" }}></span></span>
    <span class="num">${done}/${total}${unit ? " " + unit : ""}</span></span>`;
}

export function Pill({ tone = "neutral", children, ...rest }) {
  return html`<span class=${"pill tone-" + tone} ...${rest}>${children}</span>`;
}
export function Tag({ tone = "neutral", children, ...rest }) {
  return html`<span class=${"tag tone-" + tone} ...${rest}>${children}</span>`;
}

// Alternar entre poucas opções: `[[valor, texto, contagem?]]`.
export function Segmented({ label, options, value, onPick, test }) {
  return html`<span class="segmented" role="group" aria-label=${label} data-test=${test}>${options.map(([id, text, n]) => html`<button
    type="button" aria-pressed=${value === id} data-value=${id} onClick=${() => onPick(id)}>${text}${n === undefined ? null
      : html` <span class="count-soft">${n}</span>`}</button>`)}</span>`;
}

export function Select({ label, value, onPick, all, options, test }) {
  return html`<label class="field">${label} <select value=${value} data-test=${test} onChange=${(e) => onPick(e.target.value)}>
    ${all === undefined ? null : html`<option value="">${all}</option>`}
    ${options.map(([id, text]) => html`<option value=${id}>${text}</option>`)}</select></label>`;
}

export function SearchField({ label, value, onInput, test }) {
  return html`<label class="search"><${Icon} name="search" size=${15} width=${2} /><input type="search" aria-label=${label}
    placeholder=${label} value=${value} data-test=${test} onInput=${(e) => onInput(e.target.value)} /></label>`;
}

export const STEP_WORD = {
  triage: "Triagem", design: "Desenho", build: "Execução", review: "Revisão", done: "Concluída", blocked: "Bloqueada",
};
const STEP_TONE = { build: "accent", review: "accent", done: "ok", blocked: "critical" };
export function StepPill({ step, prefix = "" }) {
  return html`<${Pill} tone=${STEP_TONE[step] || "neutral"} data-step=${step}>${prefix}${STEP_WORD[step] || "Sem spec"}<//>`;
}

export function StateBadge({ state }) {
  const word = STATES.includes(state) ? state : "unknown";
  return html`<span class=${"state state-" + word} data-state=${word}>
    <span aria-hidden="true">${SYMBOL[word]}</span> ${WORD[word]}</span>`;
}

// ---- estados -------------------------------------------------------------------------------------------------

export function Loading({ text = "Carregando…" }) {
  return html`<div class="skeleton" role="status" data-test="loading"><span class="sr-only">${text}</span>
    <span class="bone bone-title"></span><span class="bone-row"><span class="bone"></span><span class="bone"></span><span class="bone"></span></span>
    <span class="bone bone-block"></span></div>`;
}

export function Empty({ text = "Nada aqui ainda." }) {
  return html`<div class="state-view empty" data-test="empty">${text}</div>`;
}

// O que fazer diante de cada recusa que a pessoa pode resolver.
const REMEDY = {
  401: ["Sessão encerrada", ""],
  403: ["Sem permissão", "Peça a alguém com o papel certo, ou abra o portal sem `--read-only`."],
  404: ["Não encontrado", "Confira o endereço ou volte ao Board."],
  409: ["O store mudou", "Recarregue para ver a versão atual e tente de novo."],
};

export function ErrorState({ error, retry }) {
  const text = typeof error === "string" ? error : (error && error.message) || "Algo deu errado.";
  const [title, remedy] = REMEDY[error && error.status] || ["Erro", retry ? "Tente de novo; se continuar, veja o terminal do `cq portal serve`." : ""];
  return html`<div class="state-view error" role="alert" data-test="error"><span class="state-text"><strong>${title}</strong>
    <span>${text}</span>${remedy ? html`<span class="note">${remedy}</span>` : null}</span>
    ${retry ? html`<button type="button" class="btn" onClick=${retry}>Tentar de novo</button>` : null}</div>`;
}

export function Offline({ retry }) {
  return html`<div class="state-view offline" role="alert" data-test="offline"><span class="state-text"><strong>Sem conexão</strong>
    <span>O servidor do portal não responde; o que aparece pode estar desatualizado.</span>
    <span class="note">Confira se o \`cq portal serve\` ainda roda no terminal.</span></span>
    ${retry ? html`<button type="button" class="btn" onClick=${retry}>Tentar de novo</button>` : null}</div>`;
}

// Escolhe o estado de um recurso: carregando, offline, erro, vazio, ou os filhos (uma função do dado).
export function ResourceView({ resource, isEmpty, empty, children }) {
  if (resource.loading && !resource.data) return html`<${Loading} />`;
  if (resource.error && !resource.data) {
    return resource.error.offline ? html`<${Offline} retry=${resource.reload} />`
      : html`<${ErrorState} error=${resource.error} retry=${resource.reload} />`;
  }
  if (resource.data === null || (isEmpty && isEmpty(resource.data))) return html`<${Empty} text=${empty} />`;
  return typeof children === "function" ? children(resource.data) : children;
}

// De onde vem o dado de uma tela e o comando que responde a mesma pergunta; o shell põe isso em toda tela.
export function ScreenFooter({ panel }) {
  return html`<footer class="screen-footer" data-test="screen-footer">
    <span>Fonte: <strong data-test="source">${panel.source || "não declarada"}</strong></span>
    ${panel.cli ? html`<span>CLI: <code data-test="cli">${panel.cli}</code></span>` : null}
  </footer>`;
}
