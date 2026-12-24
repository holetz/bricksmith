// O shell do portal: a moldura (topo com marca, busca, avisos e tema; menu lateral com ícones e grupos que recolhem),
// a paleta Ctrl+K, rotas por hash "#/<painel>/<vista>", temas claro e escuro, e a tela de cada painel carregada de
// "/screens/<id>.js". A atualização ao vivo é polling de "/api/shell" com ETag.
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useMemo,
  useResource, Icon, StateBadge, Loading, Empty, ErrorState, Offline, ScreenFooter, ago, daysSince, plural, api, changed,
  refusalText,
} from "./kit.js";

// Início abre o menu sem título; Suporte fica no pé.
const SECTION_TITLES = { overview: "Início", work: "Specs", settings: "Suporte" };
const FOOT = "settings";

function parse() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  return { panel: parts[0] || "", view: parts[1] || "", item: parts[2] || "" };
}
const link = (panel, view) => "#/" + [panel, view].filter(Boolean).map(encodeURIComponent).join("/");

function useRoute() {
  const [route, setRoute] = useState(parse());
  useEffect(() => {
    const change = () => setRoute((old) => {
      const now = parse();
      return now.panel === old.panel && now.view === old.view && now.item === old.item ? old : now;
    });
    window.addEventListener("hashchange", change);
    change(); // um hash que mudou entre o primeiro render e este efeito não disparou evento que ouvimos
    return () => window.removeEventListener("hashchange", change);
  }, []);
  return route;
}

function stored(key) { try { return localStorage.getItem(key); } catch { return null; } }
function store(key, value) { try { localStorage.setItem(key, value); } catch { /* uma janela privada guarda só para a página */ } }

function useTheme() {
  const [theme, setTheme] = useState(stored("portal-theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  useLayoutEffect(() => { document.documentElement.setAttribute("data-theme", theme); }, [theme]);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    store("portal-theme", next);
    setTheme(next);
  };
  return [theme, toggle];
}

// A atualização periódica, a cada `seconds`, pausada com a aba escondida.
function useTick(seconds) {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const bump = () => { if (!document.hidden) setTick((n) => n + 1); };
    const timer = setInterval(bump, seconds * 1000);
    document.addEventListener("visibilitychange", bump);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", bump); };
  }, [seconds]);
  return [tick, () => setTick((n) => n + 1)];
}

function useOnline() {
  const [online, setOnline] = useState(navigator.onLine);
  useEffect(() => {
    const on = () => setOnline(true);
    const off = () => setOnline(false);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => { window.removeEventListener("online", on); window.removeEventListener("offline", off); };
  }, []);
  return online;
}

// O item do menu que a rota acende: um épico é do Portfólio, qualquer outra vista sem item é do primeiro do painel.
function activeLink(route, panels) {
  if (/^epics?(:|$)/.test(route.view) && panels.some((p) => p.id === "portfolio")) return "portfolio/";
  const panel = panels.find((p) => p.id === route.panel) || panels[0];
  if (!panel) return "";
  const found = panel.links.find((l) => l.view === route.view) || panel.links[0];
  return `${panel.id}/${found.view}`;
}

// ---- menu ----------------------------------------------------------------------------------------------------

function Fresh({ at, offline, seconds, refresh }) {
  const [, beat] = useState(0);
  useEffect(() => { const timer = setInterval(() => beat((n) => n + 1), 10_000); return () => clearInterval(timer); }, []);
  const age = at ? Math.max(0, Math.round((Date.now() - at) / 1000)) : 0;
  const read = age < 5 ? "agora" : age < 90 ? `há ${age} s` : `há ${Math.round(age / 60)} min`;
  return html`<button type="button" class="fresh" onClick=${refresh} data-test="refresh"
      title=${`Atualizar agora; a leitura se repete a cada ${seconds} s`}>
    <span class=${"dot " + (offline ? "dot-critical" : "dot-ok")} aria-hidden="true"></span>
    <span role="status" data-test="freshness">${offline ? "Sem conexão" : at ? `Conectado · leitura ${read}` : "Carregando…"}</span></button>`;
}

function Nav({ data, active, status }) {
  const [closed, setClosed] = useState((stored("portal-nav-closed") || "").split(",").filter(Boolean));
  const toggle = (id) => {
    const next = closed.includes(id) ? closed.filter((c) => c !== id) : [...closed, id];
    store("portal-nav-closed", next.join(","));
    setClosed(next);
  };
  const awaited = new Set(data.inbox.map((i) => i.panel));
  const capture = data.panels.some((p) => p.writes.includes("capture")) && !data.read_only;
  const groups = data.sections.map((id) => {
    const items = data.panels.filter((p) => p.section === id).flatMap((p) => p.links.map((l, i) => ({
      ...l, key: `${p.id}/${l.view}`, panel: p.id, waiting: i ? 0 : p.summary.waiting, overlap: i ? 0 : p.summary.overlap || 0, hot: awaited.has(p.id),
      down: p.summary.state === "unknown" && p.summary.reason,
    })));
    return { id, items, open: id === "overview" || !closed.includes(id) || items.some((i) => i.key === active) };
  }).filter((g) => g.items.length);
  const badge = (n, hot) => html`<span class=${"count" + (hot ? " count-hot" : "")} role="img"
    aria-label=${plural(n, "item pede atenção", "itens pedem atenção")}>${n}</span>`;
  const group = (g) => {
    const sum = g.items.reduce((n, i) => n + i.waiting - i.overlap, 0);
    return html`<div class="nav-group" data-section=${g.id} key=${g.id}>
      ${g.id === "overview" ? null : html`<button type="button" class="nav-label" aria-expanded=${g.open} onClick=${() => toggle(g.id)}>
        <span>${SECTION_TITLES[g.id] || g.id}</span><span class="nav-fold">${!g.open && sum ? badge(sum, false) : null}
        <${Icon} name="chevron" size=${12} width=${2.4} /></span></button>`}
      ${g.open ? html`${g.id === "work" && capture ? html`<a class="nav-new" href="#/tarefas/new" data-test="nav-new"><${Icon} name="plus" width=${2.4} />Nova story</a>` : null}
        <ul>${g.items.map((i) => html`<li key=${i.key}><a href=${link(i.panel, i.view)} data-panel=${i.panel} data-view=${i.view}
          aria-current=${i.key === active ? "page" : undefined} title=${i.down ? "Indisponível: " + i.down : undefined}>
          <${Icon} name=${i.icon} /><span class="nav-title">${i.title}</span>${i.down ? html`<span class="nav-down" role="img" aria-label="indisponível">!</span>` : null}
          ${i.waiting ? badge(i.waiting, i.hot) : null}</a></li>`)}</ul>` : null}</div>`;
  };
  return html`<nav class="side" aria-label="Navegação principal">
    ${groups.filter((g) => g.id !== FOOT).map(group)}
    <div class="spacer"></div>
    ${groups.filter((g) => g.id === FOOT).map(group)}
    <div class="nav-foot">
      <div><span>Projeto</span><strong title=${data.root}>${data.project}</strong></div>
      ${data.store ? html`<div><span>Store</span><strong>${data.store}</strong></div>` : null}
      <div><span>Escritas</span><strong data-test=${data.read_only ? "read-only" : undefined}>${data.read_only ? "só leitura" : "ligadas"}</strong></div>
      ${status}
    </div>
  </nav>`;
}

// ---- topo ----------------------------------------------------------------------------------------------------

function Brand({ data }) {
  const [broken, setBroken] = useState(false);
  const brand = (data && data.brand) || { name: "Portal do projeto", logo: "" };
  return html`<a class="brand" href="#/" title="Volta ao Início">${brand.logo && !broken
    ? html`<img src=${brand.logo} alt=${brand.name} data-test="logo" onError=${() => setBroken(true)} />`
    : html`<span data-test="brand-name">${brand.name}</span>`}</a>`;
}

const DOT = { critical: "dot-critical", attention: "dot-accent", ok: "dot-ok" };

function Notices({ items }) {
  const [open, setOpen] = useState(false);
  const box = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => { if (box.current && !box.current.contains(event.target)) setOpen(false); };
    const keys = (event) => { if (event.key === "Escape") { setOpen(false); box.current.querySelector("button").focus(); } };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", keys);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", keys); };
  }, [open]);
  const shown = items.slice(0, 6);
  return html`<div class="notices" ref=${box}>
    <button type="button" class="top-btn" aria-expanded=${open} onClick=${() => setOpen(!open)} data-test="notices"
      aria-label=${items.length ? `Avisos: ${plural(items.length, "item espera por você", "itens esperam por você")}` : "Avisos: nada espera por você"}>
      <${Icon} name="bell" size=${18} />${items.length ? html`<span class="top-count">${items.length > 99 ? "99+" : items.length}</span>` : null}</button>
    ${open ? html`<div class="top-menu" data-test="notices-menu"><strong class="menu-title">Avisos</strong>
      ${shown.length ? shown.map((i) => html`<a href=${i.href || link(i.panel)} onClick=${() => setOpen(false)}>
        <span class=${"dot " + (DOT[i.state] || "")} aria-hidden="true"></span>
        <span class="menu-text"><strong>${i.title}</strong><span>${i.text}</span></span>
        <span class="menu-age">${ago(daysSince(i.since))}</span></a>`) : html`<p>Nada espera por você.</p>`}
      ${items.length ? html`<a class="menu-all" href="#/tarefas/decide" onClick=${() => setOpen(false)}>Ver tudo o que espera (${items.length})</a>` : null}
    </div>` : null}</div>`;
}

// ---- paleta --------------------------------------------------------------------------------------------------

const plain = (text) => String(text).toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
const MAX_FOUND = 12;

function Palette({ data, close }) {
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const input = useRef(null);
  const board = useResource(data.panels.some((p) => p.id === "tarefas" && !p.summary.reason) ? "/api/panels/tarefas/board" : "", 0);
  // antes do paint: nenhuma tecla se perde; ao fechar, o foco volta para onde estava
  useLayoutEffect(() => {
    const before = document.activeElement;
    if (input.current) input.current.focus();
    return () => { if (before && before.isConnected && typeof before.focus === "function") before.focus(); };
  }, []);
  const entries = useMemo(() => {
    const pages = data.panels.flatMap((p) => p.links.map((l) => ({
      id: `${p.id}-${l.view || "home"}`, title: l.title, text: l.view === p.links[0].view ? p.summary.text : "", group: SECTION_TITLES[p.section] || p.section,
      href: link(p.id, l.view),
    })));
    const cards = board.data ? board.data.columns.flatMap((c) => c.cards) : [];
    const epics = board.data ? board.data.epics : [];
    return { pages, specs: [
      ...epics.map((e) => ({ id: "epic-" + e.id, title: e.title, text: "#" + e.id, group: "Épico", href: link("tarefas", "epic:" + e.id) })),
      ...cards.map((c) => ({ id: "spec-" + c.id, title: c.title, text: "#" + c.id, group: "Spec", href: link("tarefas", "spec:" + c.id) })),
    ] };
  }, [data, board.data]);
  const found = useMemo(() => {
    const q = plain(query.trim());
    if (!q) return entries.pages;
    return [...entries.pages, ...entries.specs].filter((e) => plain(`${e.title} ${e.text} ${e.group}`).includes(q)).slice(0, MAX_FOUND);
  }, [query, entries]);
  const go = (entry) => { if (entry) { location.hash = entry.href; close(); } };
  const keys = (event) => {
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "ArrowDown") { event.preventDefault(); setIndex((i) => Math.min(i + 1, found.length - 1)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setIndex((i) => Math.max(i - 1, 0)); }
    else if (event.key === "Enter") { event.preventDefault(); go(found[index]); }
    else if (event.key === "Tab") { event.preventDefault(); } // o input é a única parada: o diálogo prende o foco
  };
  const domId = (entry) => "palette-" + entry.id.replace(/[^\w-]/g, "-");
  return html`<div class="palette-backdrop" onClick=${(e) => { if (e.target === e.currentTarget) close(); }}>
    <div class="palette" role="dialog" aria-modal="true" aria-label="Buscar telas e specs" data-test="palette">
      <input ref=${input} type="search" placeholder="Buscar telas e specs…" aria-label="Buscar telas e specs" value=${query}
        role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list"
        aria-activedescendant=${found[index] ? domId(found[index]) : undefined}
        onInput=${(e) => { setQuery(e.target.value); setIndex(0); }} onKeyDown=${keys} />
      <ul role="listbox" id="palette-list" aria-label="Resultados da busca">
        ${found.length ? found.map((e, i) => html`<li role="option" id=${domId(e)} aria-selected=${i === index} key=${e.id}
            class=${i === index ? "active" : ""} onClick=${() => go(e)} onMouseEnter=${() => setIndex(i)}>
            <span class="menu-text"><strong>${e.title}</strong>${e.text ? html`<span>${e.text}</span>` : null}</span><span class="menu-age">${e.group}</span></li>`)
          : html`<li class="none" role="option" aria-disabled="true">${board.loading ? "Buscando…" : `Nada encontrado para “${query}”.`}</li>`}
      </ul>
    </div></div>`;
}

// ---- tela ----------------------------------------------------------------------------------------------------

const modules = new Map();

function Screen({ panel, view, item, tick, data }) {
  const [loaded, setLoaded] = useState({ id: "", component: null, error: null });
  useEffect(() => {
    if (!panel.screen) return undefined;
    let live = true;
    const load = modules.get(panel.id) || import(panel.screen);
    modules.set(panel.id, load);
    load.then((m) => { if (live) setLoaded({ id: panel.id, component: m.default, error: null }); })
      .catch((error) => { modules.delete(panel.id); if (live) setLoaded({ id: panel.id, component: null, error }); });
    return () => { live = false; };
  }, [panel.id]);
  const summary = panel.summary;
  let body;
  if (summary.state === "unknown" && summary.reason) {
    body = html`<div class="alone"><div class="state-view unavailable" role="status" data-test="unavailable">
      <${StateBadge} state="unknown" /> ${panel.title} está indisponível: ${summary.reason}</div></div>`;
  } else if (!panel.screen) {
    body = html`<div class="alone"><${Empty} text="Este painel não tem tela." /></div>`;
  } else if (loaded.id !== panel.id) {
    body = html`<div class="alone"><${Loading} /></div>`;
  } else if (loaded.error || typeof loaded.component !== "function") {
    body = html`<div class="alone"><${ErrorState} error=${"A tela não carregou: " + (loaded.error ? loaded.error.message : "sem export default")} /></div>`;
  } else {
    const Component = loaded.component;
    body = html`<${Component} panel=${panel} view=${view} item=${item} tick=${tick} project=${data.project} />`;
  }
  return html`<article class="screen" data-test="screen" data-panel=${panel.id}>
    ${body}
    <${ScreenFooter} panel=${panel} />
  </article>`;
}

// Numa troca de rota (não no primeiro render) a página volta ao topo, o foco vai para o landmark principal e a tela
// nova é anunciada.
function useRouteFocus(route, title, main) {
  const [message, setMessage] = useState("");
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    window.scrollTo(0, 0);
    if (main.current) main.current.focus({ preventScroll: true });
    setMessage(title ? `Aberto: ${title}` : "");
  }, [route.panel, route.view]);
  return message;
}

// As escritas que só este clone tem. Enquanto o servidor envia, o shell é lido de novo a cada segundo; o primeiro envio
// só aparece se demorar; depois, o que falhou ou ficou para trás.
function Unsent({ state, stamp, main }) {
  const [error, setError] = useState("");
  const sending = Boolean(state && state.sending);
  const shown = Boolean(state && (!state.sending || state.code || state.slow));
  useEffect(() => {
    if (!sending) return undefined;
    const timer = setTimeout(changed, 1000);
    return () => clearTimeout(timer);
  }, [sending, stamp]);
  // o aviso some depois de "Tentar enviar": o foco vai para o conteúdo, não para o `body`
  const asked = useRef(false);
  useEffect(() => {
    if (shown || !asked.current) return;
    asked.current = false;
    if (main.current && document.activeElement === document.body) main.current.focus({ preventScroll: true });
  }, [shown]);
  if (!shown) return null;
  const retry = async () => {
    if (sending) return;
    asked.current = true;
    setError("");
    try { await api("/api/send", { method: "POST", body: {} }); } catch (e) { setError(e.message); }
  };
  // o motivo vem do `code`: o texto do remoto não vai para a tela
  const why = state.sending && state.slow ? "Enviando ao remoto…"
    : state.code === "sp-git-stale-write"
    ? "A mesma spec mudou aqui e no remoto. `--drop <id>` apaga o que você gravou nesta spec e não foi enviado; copie antes o texto que `cq specs push` indica."
    : state.code ? refusalText(state.code, "") || "O envio falhou; veja o motivo com `cq specs push` no terminal." : "O envio não foi feito.";
  return html`<div class="notice notice-unsent" role="status" data-test="unsent">
    <p><strong>${state.code === "sp-git-pending-unclosed" ? "Envio não fechado:" : "Escritas só neste clone:"}</strong> ${state.code === "sp-git-pending-unclosed"
      ? plural(state.writes, "escrita segue marcada como pendente.", "escritas seguem marcadas como pendentes.")
      : plural(state.writes, "escrita ainda não chegou ao remoto.", "escritas ainda não chegaram ao remoto.")} <span data-test="unsent-why">${error || why}</span></p>
    <button type="button" class="btn btn-small" aria-disabled=${sending} data-test="unsent-retry"
      onClick=${retry}>${sending ? "Enviando…" : "Tentar enviar"}</button></div>`;
}

function isTyping(target) {
  return target instanceof Element && (target.closest("input, textarea, select, [contenteditable=\"true\"]") !== null);
}

function App() {
  const route = useRoute();
  const mainRef = useRef(null);
  const [theme, toggle] = useTheme();
  const online = useOnline();
  const [seconds, setSeconds] = useState(30);
  const [tick, refresh] = useTick(seconds);
  const [palette, setPalette] = useState(false);
  const [updated, setUpdated] = useState(0);
  const shell = useResource("/api/shell", tick);
  const data = shell.data;
  // Uma tela que gravou pede a leitura agora, sem esperar o próximo ciclo.
  useEffect(() => {
    window.addEventListener("portal:changed", shell.reload);
    return () => window.removeEventListener("portal:changed", shell.reload);
  }, []);
  useEffect(() => {
    if (!data) return;
    if (data.refresh_seconds && data.refresh_seconds !== seconds) setSeconds(data.refresh_seconds);
    document.title = `${data.brand.name} · Portal do projeto`;
  }, [data]);
  useEffect(() => { if (data && !shell.error) setUpdated(Date.now()); }, [shell.stamp]);
  useEffect(() => {
    const keys = (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setPalette((open) => !open); return; }
      if (event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target) || document.querySelector("[aria-modal=true]")) return;
      if (event.key === "/") { event.preventDefault(); setPalette(true); }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);
  const list = data ? data.panels : [];
  const current = list.find((p) => p.id === route.panel) || list[0];
  const active = data ? activeLink(route, list) : "";
  const shownTitle = list.flatMap((p) => p.links.map((l) => [`${p.id}/${l.view}`, l.title])).find(([key]) => key === active);
  const announced = useRouteFocus(route, shownTitle ? shownTitle[1] : "", mainRef);
  const offline = !online || Boolean(shell.error && shell.error.offline);

  let main;
  if (!data) {
    main = html`<div class="alone">${shell.loading ? html`<${Loading} text="Carregando o portal…" />`
      : offline ? html`<${Offline} retry=${shell.reload} />`
      : html`<${ErrorState} error=${shell.error} retry=${shell.reload} />`}</div>`;
  } else if (!current) {
    main = html`<div class="alone"><${Empty} text="Nenhum painel está ligado neste projeto." /></div>`;
  } else if (route.panel && route.panel !== current.id) {
    main = html`<div class="alone"><${ErrorState} error=${`Não há painel chamado "${route.panel}".`} /></div>`;
  } else {
    main = html`<${Screen} panel=${current} view=${route.view} item=${route.item} tick=${tick} data=${data} key=${current.id} />`;
  }

  return html`
    <a class="skip-link" href="#main-content" data-test="skip-link"
      onClick=${(event) => { event.preventDefault(); if (mainRef.current) mainRef.current.focus(); }}>Pular para o conteúdo</a>
    <div class="sr-only" role="status" aria-live="polite" data-test="announce">${announced}</div>
    <header class="top">
      <${Brand} data=${data} />
      <div class="top-search"><button type="button" class="top-field" onClick=${() => setPalette(true)} data-test="open-palette"
        aria-keyshortcuts="Control+K Slash"><${Icon} name="search" size=${15} width=${2} /><span>Buscar telas e specs…</span><kbd>CTRL + K</kbd></button></div>
      <${Notices} items=${data ? data.inbox : []} />
      <button type="button" class="top-btn" onClick=${toggle} data-test="theme" title=${theme === "dark" ? "Tema claro" : "Tema escuro"}
        aria-label=${theme === "dark" ? "Usar o tema claro" : "Usar o tema escuro"}><${Icon} name=${theme === "dark" ? "sun" : "moon"} size=${18} /></button>
    </header>
    <div class="layout">
      ${data ? html`<${Nav} data=${data} active=${active} status=${html`<${Fresh} at=${updated} offline=${offline} seconds=${seconds} refresh=${refresh} />`} />`
        : html`<div class="side"></div>`}
      <main class="content" id="main-content" tabindex="-1" ref=${mainRef}>
        ${data && offline ? html`<div class="alone"><${Offline} retry=${shell.reload} /></div>` : null}
        ${data ? html`<${Unsent} state=${data.unsent} stamp=${shell.stamp} main=${mainRef} />` : null}
        ${main}
      </main>
    </div>
    ${palette && data ? html`<${Palette} data=${data} close=${() => setPalette(false)} />` : null}`;
}

const root = document.getElementById("root");
root.textContent = "";
render(html`<${App} />`, root);
