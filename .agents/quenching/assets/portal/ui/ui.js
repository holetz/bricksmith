/* Quenching new interface (read-only). Every node is built with createElement/textContent. */
(function () {
  "use strict";

  const STAGES_FALLBACK = ["captured", "ready", "approved", "executing", "blocked", "review", "archived"];
  const STAGE_LABEL = { captured: "Capturada", ready: "Pronta", approved: "Aprovada", executing: "Em execução",
    blocked: "Bloqueada", review: "Em revisão", archived: "Arquivada" };
  const ROW = 40, CARD = 72, LROW = 48;
  const FALLBACK_MS = 30000;

  const state = { base: "", project: "", projects: [], recent: [], specs: null, stages: STAGES_FALLBACK, human: null, epics: null,
    conn: "init", cleanups: [] };
  const main = document.getElementById("main");

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v == null) continue;
      if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
      else if (k === "class") el.className = v;
      else if (k === "style") el.style.cssText = v; /* CSSOM, not the attribute: the CSP forbids inline style */
      else el.setAttribute(k, v === true ? "" : String(v));
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid);
    return el;
  }
  function svg(tag, attrs, ...kids) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, String(v));
    for (const kid of kids.flat()) if (kid != null) el.append(kid);
    return el;
  }

  /* ── api ── */
  async function api(path, base) {
    let res, data;
    try {
      res = await fetch((base === undefined ? state.base : base) + "/api/" + path, { credentials: "same-origin" });
      data = await res.json();
    } catch (e) {
      setConn("offline");
      throw { code: "network", message: "o servidor do portal não respondeu" };
    }
    if (!res.ok || data.ok === false) {
      if (res.status >= 500) setConn("offline");
      throw { code: data.code || "http-" + res.status, message: data.message || res.statusText };
    }
    setConn("live");
    return data;
  }
  function setConn(next) {
    if (state.conn === next) return;
    state.conn = next;
    const box = document.getElementById("conn");
    box.className = "conn " + next;
    document.getElementById("conn-text").textContent = { live: "ao vivo", offline: "sem conexão", init: "conectando" }[next];
  }
  /* The project list is the central server's, so it is always read from the root, never under a
     project's prefix; a single-project portal has no such route. */
  async function loadProjects() {
    const r = await api("projects", "");
    state.projects = r && Array.isArray(r.projects) ? r.projects : [];
    state.recent = r && Array.isArray(r.recent) ? r.recent : [];
    return state.projects;
  }
  async function pickProject() {
    const want = new URLSearchParams(location.search).get("p");
    try {
      const list = await loadProjects();
      if (list.length) {
        const p = list.find((x) => x.name === want) || list.find((x) => x.name === state.recent[0]) || list[0];
        state.base = p.prefix; state.project = p.name;
      }
    } catch (e) { /* a single-project portal has no /api/projects */ }
    document.getElementById("project-name").textContent = state.project;
  }
  /* Changes the open project in place: the page keeps its shell and only its data is read again.
     Recording the use is the switcher's (switcher.js), which listens for `quenching:project`. */
  function switchProject(name) {
    const p = state.projects.find((x) => x.name === name);
    if (!p || p.name === state.project) return false;
    state.base = p.prefix; state.project = p.name;
    state.specs = state.human = state.epics = null;
    document.getElementById("project-name").textContent = p.name;
    paintHumanCount(0);
    const url = new URL(location.href);
    url.searchParams.set("p", p.name);
    url.hash = "#/board";
    history.replaceState(null, "", url);
    loadHuman().catch(() => {});
    render();
    window.dispatchEvent(new CustomEvent("quenching:project", { detail: { name: p.name } }));
    return true;
  }

  /* ── data ── */
  async function loadSpecs() {
    const r = await api("specs");
    state.specs = r.specs;
    state.stages = r.stages && r.stages.length ? r.stages : STAGES_FALLBACK;
  }
  /* Heat marks what waits for the human: the counter burns only when it is above zero. */
  function paintHumanCount(n) {
    const el = document.getElementById("human-count");
    el.textContent = String(n);
    el.classList.toggle("hot", n > 0);
  }
  async function loadHuman() {
    state.human = await api("human");
    /* The server's own count, the rule of the old page: it also counts the epic members and joins a spec in two queues once. */
    paintHumanCount(state.human.count);
  }
  async function loadEpics() { state.epics = await api("epics"); }

  /* ── pieces ── */
  const stageOf = (s) => s.stage || "captured";
  function progressBar(p) {
    const pct = p && p.total ? Math.round((100 * p.checked) / p.total) : 0;
    return h("div", { class: "bar", role: "img", "aria-label": pct + "% das tarefas" }, h("i", { style: "width:" + pct + "%" }));
  }
  function stagePill(stage) { return h("span", { class: "pill stage-" + stage }, STAGE_LABEL[stage] || stage); }
  function view(title, meta) {
    return h("h2", { class: "view-title" }, title, meta ? h("span", { class: "meta" }, meta) : null);
  }
  function loading(text) { return h("p", { class: "loading", role: "status" }, text || "Carregando…"); }

  /* ── views ── */
  function viewBoard() {
    const root = h("div", { class: "view fill" });
    const board = h("div", { class: "board" });
    const by = new Map(state.stages.map((s) => [s, []]));
    for (const s of state.specs) (by.get(stageOf(s)) || by.set(stageOf(s), []).get(stageOf(s))).push(s);
    for (const [stage, items] of by) {
      if (!items.length) continue;
      const list = h("div", { class: "col-list" });
      const col = h("section", { class: "col", style: "--stage:var(--stage-" + stage + ")", "aria-label": STAGE_LABEL[stage] || stage },
        h("h3", {}, STAGE_LABEL[stage] || stage, h("span", { class: "count" }, String(items.length))), list);
      board.append(col);
      mountLater(list, { count: items.length, rowHeight: CARD + 8, render: (i) => cardOf(items[i]) });
    }
    root.append(view("Quadro", state.specs.length + " specs"), board);
    return root;
  }
  function cardOf(s) {
    return h("a", { class: "card", href: "#/spec/" + encodeURIComponent(s.id), title: s.title },
      h("span", { class: "t" }, "#" + s.id + " " + s.title),
      progressBar(s.progress));
  }
  function viewRanking() {
    const rows = state.specs.filter((s) => s.rank != null).sort((a, b) => a.rank - b.rank);
    const root = h("div", { class: "view fill" });
    const list = h("div", { class: "rank-list" });
    root.append(view("Ranking", rows.length + " specs abertas"),
      h("div", { class: "table-head", "aria-hidden": "true" }, h("span", {}, "#"), h("span", {}, "Título"), h("span", {}, "Estágio"), h("span", {}, "Tarefas"), h("span", {}, "Tamanho")),
      list);
    mountLater(list, { count: rows.length, rowHeight: ROW, render: (i) => rowOf(rows[i]),
      empty: () => h("p", { class: "empty" }, "Nenhuma spec aberta no ranking.") });
    return root;
  }
  function rowOf(s) {
    const p = s.progress || { checked: 0, total: 0 };
    return h("a", { class: "row", href: "#/spec/" + encodeURIComponent(s.id), title: s.title },
      h("span", {}, String(s.rank)), h("span", { class: "t" }, "#" + s.id + " " + s.title),
      stagePill(stageOf(s)), h("span", { class: "meta" }, p.checked + "/" + p.total), h("span", { class: "meta" }, s.complexity || "—"));
  }


  async function viewDetail(route) {
    const r = await api("specs/" + encodeURIComponent(route.arg));
    const sp = r.spec;
    const root = h("div", { class: "view fill" });
    const body = h("article", { class: "detail" });
    body.append(h("p", {}, stagePill(stageOf(sp)), " ", h("span", { class: "meta" }, sp.date || "")), progressBar(sp.progress));
    for (const sec of r.sections) {
      if (sec.state !== "filled") continue;
      body.append(h("section", {}, h("h3", {}, sec.heading), h("pre", {}, sec.body)));
    }
    if (r.tasks.length) {
      body.append(h("section", {}, h("h3", {}, "Tarefas"), h("ul", {}, r.tasks.map((t) =>
        h("li", {}, (t.checked ? "✓ " : t.blocked ? "✗ " : "· ") + t.id + " " + t.text,
          t.reason ? h("span", { class: "meta" }, " — " + t.reason) : null,
          t.commit ? h("span", { class: "meta" }, " (" + String(t.commit).slice(0, 7) + ")") : null)))));
    }
    root.append(h("a", { href: "#/board" }, "← Voltar"), view("#" + sp.id + " " + sp.title), body);
    const extra = window.QUIViews && window.QUIViews.detailActions ? await window.QUIViews.detailActions(sp, { h, api, base: () => state.base }) : null;
    if (extra) root.append(extra);
    return root;
  }

  function queue(title, items, line) {
    const list = h("div", { class: "queue-list" });
    const box = h("section", { class: "queue", "aria-label": title },
      h("h3", {}, title, " ", h("span", { class: "count" }, String(items.length))), list);
    mountLater(list, { count: items.length, rowHeight: LROW, render: (i) => line(items[i]),
      empty: () => h("p", { class: "empty" }, "Nada aqui.") });
    return box;
  }
  function lrow(item, extra) {
    const inner = [h("span", { class: "t" }, (item.id ? "#" + item.id + " " : "") + item.title),
      h("span", { class: "meta" }, extra || "")];
    return item.id
      ? h("a", { class: "lrow", href: "#/spec/" + encodeURIComponent(item.id), title: item.title }, inner)
      : h("div", { class: "lrow", title: item.title }, inner);
  }
  async function viewHuman() {
    await loadHuman();
    const hu = state.human;
    const root = h("div", { class: "view fill" }, view("Decidir", "o que espera por você"));
    root.append(h("div", { class: "queues" },
      queue("Tarefas bloqueadas", hu.blocked, (b) => lrow(b, b.reasons.map((x) => x.reason || "(sem motivo escrito)").join("; "))),
      queue("Aguardando aprovação", hu.awaitingApproval, (a) => lrow(a, STAGE_LABEL[a.stage] || a.stage)),
      queue("Membros de épicos", hu.epicMembers, (m) => lrow(m, m.label + " · " + m.status))));
    return root;
  }

  async function viewEpics() {
    await loadEpics();
    const root = h("div", { class: "view fill" }, view("Épicos", state.epics.epics.length + " composições"));
    const box = h("div", { class: "epics" });
    if (!state.epics.supported || !state.epics.epics.length) {
      box.append(h("p", { class: "empty" }, "Nenhuma spec declara membros em ## Tasks."));
    }
    for (const e of state.epics.epics) {
      box.append(h("section", { class: "panel", "aria-label": e.title },
        h("h3", {}, h("a", { href: "#/spec/" + encodeURIComponent(e.id) }, "#" + e.id + " " + e.title)),
        h("p", { class: "meta" }, e.level + " · " + e.done + "/" + e.total + " concluídos"),
        progressBar({ checked: e.done, total: e.total }),
        h("ul", {}, (e.items || []).slice(0, 200).map((i) =>
          h("li", {}, i.label + " " + i.title, h("span", { class: "meta" }, " — " + i.status))))));
    }
    root.append(box);
    return root;
  }

  const GANTT_ROW = 28, GANTT_LABEL = 220, DAY = 86400000, SCALE = 9;
  const dayOf = (iso) => Math.floor(Date.parse(iso) / DAY);
  async function viewGantt() {
    const data = await api("schedule");
    const root = h("div", { class: "view fill" }, view("Gantt", data.nodes.length + " specs · " + data.criticalPath.length + " no caminho crítico"));
    if (data.cycle) {
      root.append(h("p", { class: "err", role: "alert" }, "Ciclo de dependência: " + data.cycle.join(" → ")));
      return root;
    }
    const placed = data.nodes.filter((n) => n.earliestStart && n.earliestFinish);
    if (!placed.length) { root.append(h("p", { class: "empty" }, "Nada para agendar.")); return root; }
    const spans = placed.map((n) => { const a = dayOf(n.earliestStart); return [n, a, Math.max(dayOf(n.earliestFinish), a + 1)]; });
    const lo = Math.min(...spans.map((x) => x[1])) - 2, hi = Math.max(...spans.map((x) => x[2])) + 2;
    const width = GANTT_LABEL + (hi - lo) * SCALE + 24;
    const box = h("div", { class: "gantt-box" });
    root.append(box);
    const title = new Map((state.specs || []).map((x) => [String(x.id), x.title]));
    /* Only the rows in the viewport (plus a margin) are drawn, so 1.300 rows never become 1.300 SVG groups. */
    function paint() {
      const r = window.QVList.range({ count: spans.length, rowHeight: GANTT_ROW, scrollTop: box.scrollTop,
        viewport: box.clientHeight || 600, overscan: 8 });
      const g = svg("svg", { class: "gantt-svg", width, height: r.total + 8, role: "img",
        "aria-label": "Gantt de " + spans.length + " specs" });
      for (let i = r.start; i < r.end; i++) {
        const [n, a, b] = spans[i];
        const y = i * GANTT_ROW;
        g.append(
          svg("text", { class: "gantt-label", x: 4, y: y + 18 }, "#" + n.id + " " + (title.get(String(n.id)) || n.title || "").slice(0, 28)),
          svg("rect", { class: "gantt-bar stage-" + (n.stage || "captured") + (n.critical ? " crit" : ""),
            x: GANTT_LABEL + (a - lo) * SCALE, y: y + 5, width: (b - a) * SCALE, height: 16, rx: 3 }));
      }
      box.replaceChildren(g);
    }
    box.addEventListener("scroll", paint, { passive: true });
    pendingPaint.push(paint);
    return root;
  }
  const pendingPaint = [];

  /* A virtual list needs a laid-out element to measure; mount it once the view is in the DOM. */
  const pending = [];
  function mountLater(el, opts) { pending.push([el, opts]); }
  function flushMounts() {
    for (const [el, opts] of pending.splice(0)) window.QVList.mount(el, opts);
    for (const paint of pendingPaint.splice(0)) paint();
  }

  /* ── router ── */
  const ROUTES = { board: viewBoard, list: viewRanking, spec: viewDetail, human: viewHuman, epics: viewEpics, gantt: viewGantt };
  /* A view another script registers (window.QUIViews[name], loaded before this one) gets the
     builder, the GET reader and the project's API base; its writes stay in its own file. */
  function extraView(name) {
    const fn = window.QUIViews && Object.prototype.hasOwnProperty.call(window.QUIViews, name) ? window.QUIViews[name] : null;
    return fn ? (route) => fn(route, { h, api, base: () => state.base }) : null;
  }
  function parseRoute() {
    const [view, arg] = (location.hash.replace(/^#\/?/, "") || "board").split("/");
    return { view, arg: arg ? decodeURIComponent(arg) : "" };
  }
  /* A project whose installed major differs from the app's (`compatible: false`, D14 of epic 732) says
     so on every page, with the way out: the Módulos page updates it. `null` (never deployed) is not marked. */
  function paintCompat() {
    const old = document.getElementById("compat");
    if (old) old.remove();
    const p = state.projects.find((x) => x.name === state.project);
    if (!p || p.compatible !== false) return;
    main.prepend(h("p", { class: "compat", id: "compat", role: "alert" },
      "Projeto incompatível: usa o quenching " + (p.installedVersion || "?") + " e o app é " + (p.version || "?") +
      ". A parte maior difere, então nada é gravado nele e a leitura pode vir vazia. ",
      h("a", { href: "#/modules" }, "Atualize pela página Módulos.")));
  }

  async function render() {
    for (const fn of state.cleanups.splice(0)) fn();
    const route = parseRoute();
    document.getElementById("help").setAttribute("href", "#/guide/" + encodeURIComponent(route.view));
    for (const a of document.querySelectorAll(".menu a")) {
      if (a.dataset.view === route.view) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    }
    main.replaceChildren(loading());
    try {
      if (!state.specs) await loadSpecs();
      const fn = ROUTES[route.view] || extraView(route.view);
      main.replaceChildren(fn ? await fn(route) : h("p", { class: "empty" }, "Visão desconhecida: " + route.view));
      paintCompat();
      flushMounts();
    } catch (e) {
      main.replaceChildren(h("p", { class: "err", role: "alert" }, "Não foi possível ler: " + (e.message || e.code),
        h("button", { type: "button", class: "ghost", on: { click: render } }, "Tentar de novo")));
      paintCompat();
    }
  }
  async function refresh() {
    try { await loadSpecs(); loadHuman().catch(() => {}); } catch (e) { return; }
    render();
  }

  /* ── live: SSE with a slow fallback ── */
  function watch() {
    let timer = null;
    const fallback = () => { if (!timer) timer = setInterval(refresh, FALLBACK_MS); };
    if (typeof EventSource === "undefined") { fallback(); return; }
    /* The central server's one stream, for every project: only the open project's change refreshes. */
    const es = new EventSource("/api/events");
    es.addEventListener("hello", () => setConn("live"));
    es.addEventListener("change", (ev) => {
      let who = null;
      try { who = JSON.parse(ev.data).project; } catch (e) { /* no payload: refresh */ }
      if (!who || who === state.project) refresh();
    });
    es.onerror = () => { setConn("offline"); fallback(); };
  }

  window.QUI = { projects: () => state.projects, recent: () => state.recent, current: () => state.project,
    reloadProjects: loadProjects, switchProject };

  window.addEventListener("hashchange", render);
  /* "?" opens the guide at the current screen's section, except while typing in a field. */
  window.addEventListener("keydown", (e) => {
    const t = e.target;
    const typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
    if (e.key === "?" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) location.hash = document.getElementById("help").getAttribute("href");
  });
  (async function start() {
    if (window.QUIIcons) window.QUIIcons.decorate(document);
    await pickProject();
    loadHuman().catch(() => {});
    await render();
    watch();
  })();
})();
