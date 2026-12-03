/* Sessões (#/sessions) e Chat (#/chat) da interface nova (membro M7 do épico 732), com o mesmo
   vocabulário do app.js: lê GET /api/sessions e conversa por POST /api/chat + polling de
   GET /api/chat/<job>?after=. Cada visão só funciona quando GET /api/config diz `sessions` ou `chat`
   ligados; desligada, mostra o motivo. O chat é somente leitura (Read, Grep, Glob) e o servidor
   impõe o teto de custo e um job por vez. Script próprio, carregado antes do ui.js; cookie do portal,
   nenhum token guardado; DOM só por h(). */
(function () {
  "use strict";
  const POLL_MS = 1500;
  const DONE = ["done", "failed", "timeout"];

  async function request(base, route, data) {
    let res, body;
    const opts = data === undefined ? { credentials: "same-origin" } : { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) };
    try {
      res = await fetch(base + "/api/" + route, opts);
      body = await res.json();
    } catch (e) {
      return { ok: false, code: "network", message: "o servidor do portal não respondeu" };
    }
    if (!res.ok && body.ok !== false) body.ok = false;
    return body;
  }

  const isWaiting = (s) => s.state === "waiting" || s.status === "waiting";
  function label(s) {
    const w = s.worktree;
    if (w && w.branch) return w.branch + (w.main ? " (checkout principal)" : "");
    return (s.cwd || "").split("/").filter(Boolean).pop() || s.sessionId;
  }
  function since(iso) {
    if (!iso) return "";
    const m = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
    return m < 1 ? "agora" : m < 60 ? m + " min atrás" : Math.floor(m / 60) + " h atrás";
  }
  function radar(h, activity) {
    const peak = Math.max(1, ...activity);
    const total = activity.reduce((a, b) => a + b, 0);
    return h("div", { class: "radar", role: "img", "aria-label": `${total} eventos nos últimos ${activity.length} minutos` },
      activity.map((n) => h("i", { class: n ? "on" : "", style: `height:${n ? Math.max(12, Math.round(100 * n / peak)) : 4}%` })));
  }
  function off(h, title, why) {
    return h("section", { class: "view wr", "aria-label": title },
      h("h2", { class: "view-title" }, title), h("p", { class: "empty" }, why));
  }

  async function sessions(route, ctx) {
    const { h, base } = ctx;
    const cfg = await request(base(), "config");
    if (!cfg.sessions) return off(h, "Sessões", "Este servidor não foi iniciado com --sessions.");
    const ss = await request(base(), "sessions");
    if (!ss.ok) return off(h, "Sessões", "As sessões ao vivo não puderam ser lidas: " + (ss.message || ss.code));
    const waiting = ss.sessions.filter(isWaiting);
    return h("section", { class: "view wr", "aria-label": "Sessões" },
      h("h2", { class: "view-title" }, "Sessões", h("span", { class: "meta" }, `últimos ${ss.windowMinutes} min · ${ss.sessions.length}`)),
      h("section", { class: "panel" + (waiting.length ? " waiting" : "") },
        h("h3", {}, "Esperando você ", h("span", { class: "count" }, String(waiting.length))),
        waiting.length ? h("ul", { class: "wr-waiting" }, waiting.map((s) => h("li", {},
          h("strong", {}, label(s)), " ", h("span", { class: "meta" }, "desde " + since(s.statusSince || s.lastEvent)),
          s.pendingTool ? h("span", { class: "chip" }, s.pendingTool) : null,
          h("blockquote", { class: "question" }, s.pendingQuestion || "(esperando, sem texto de pergunta)"))))
          : h("p", { class: "empty" }, "Nenhuma sessão esperando por você.")),
      h("section", { class: "panel" },
        h("h3", {}, "Raias"),
        ss.sessions.length ? ss.sessions.map((s) => h("div", { class: "lane" + (isWaiting(s) ? " hot" : "") },
          h("div", { class: "lanehead" }, h("strong", {}, label(s)), " ", h("span", { class: "chip" }, s.state || "?"),
            h("span", { class: "meta" }, " último evento " + (since(s.lastEvent) || "nunca"))),
          radar(h, s.activity || []),
          (s.subagents || []).map((sa) => h("p", { class: "meta" }, (sa.agentType || "sub-agente") + (sa.active ? " · ativo" : "")))))
          : h("p", { class: "empty" }, "Nenhuma sessão ao vivo nos worktrees deste repositório.")));
  }

  async function chat(route, ctx) {
    const { h, api, base } = ctx;
    const cfg = await request(base(), "config");
    if (!cfg.chat) return off(h, "Chat", "Este servidor não foi iniciado com --chat.");
    let trees = [];
    try {
      const r = await api("projects");
      const p = (r.projects || []).find((x) => x.prefix === base());
      trees = p && p.worktrees ? p.worktrees : [];
    } catch (e) { /* a one-project portal has no /api/projects: the server's own root answers */ }
    const st = { worktree: "", job: null, status: "", events: [], next: 0, cost: null, error: "" };
    const log = h("div", { id: "chat-log", "aria-live": "polite" });
    const question = h("textarea", { id: "chat-question", maxlength: 4000, required: true, rows: 5 });
    const send = h("button", { type: "submit", class: "primary" }, "Perguntar");
    const root = h("section", { class: "view wr", "aria-label": "Chat" });

    function paint() {
      const items = st.events.map((ev) =>
        ev.kind === "tool" ? h("li", { class: "chat-tool" }, "ferramenta: ", h("code", {}, ev.name))
          : ev.kind === "result" ? h("li", { class: "chat-result" + (ev.isError ? " bad" : "") }, h("strong", {}, "Resposta"), h("div", { class: "chat-text" }, ev.text || ""))
            : h("li", { class: "chat-text" }, ev.text || ""));
      const running = st.job && !DONE.includes(st.status);
      log.replaceChildren(items.length ? h("ol", { class: "chat-events" }, items) : null,
        running ? h("p", { class: "meta", role: "status" }, "rodando…") : null,
        st.status && st.status !== "running" ? h("p", { class: "meta" }, "estado: " + st.status) : null,
        st.error ? h("p", { class: "wr-off" }, st.error) : null,
        st.cost != null ? h("p", { class: "meta" }, `custo: US$ ${Number(st.cost).toFixed(4)}`) : null);
      send.disabled = !!running;
    }
    async function poll(job) {
      while (st.job === job && !DONE.includes(st.status) && root.isConnected) {
        await new Promise((r) => setTimeout(r, POLL_MS));
        if (st.job !== job || !root.isConnected) return;
        const r = await request(base(), "chat/" + encodeURIComponent(job) + "?after=" + st.next);
        if (!r.ok) { st.status = "failed"; st.error = r.message || r.code; paint(); return; }
        st.events.push(...(r.events || [])); st.next = r.next; st.status = r.status;
        st.error = r.error || ""; st.cost = r.costUsd;
        paint();
      }
    }
    const form = h("form", { class: "wr-form", on: { submit: async (ev) => {
      ev.preventDefault();
      const text = question.value.trim();
      if (!text) return;
      const body = { question: text };
      if (st.worktree) body.worktree = st.worktree;
      send.disabled = true;
      const r = await request(base(), "chat", body);
      if (!r.ok) { st.error = r.message || r.code; st.job = null; paint(); send.disabled = false; return; }
      Object.assign(st, { job: r.job, status: "running", events: [], next: 0, cost: null, error: "" });
      paint();
      poll(r.job);
    } } },
      trees.length ? h("label", { for: "chat-tree" }, "Worktree") : null,
      trees.length ? h("select", { id: "chat-tree", on: { change: (ev) => { st.worktree = ev.target.value; } } },
        trees.map((w) => h("option", { value: w.main ? "" : w.path, title: w.path }, (w.branch || "(detached)") + (w.main ? " · main" : "")))) : null,
      h("label", { for: "chat-question" }, "Pergunta"), question,
      h("div", { class: "wr-actions" }, send));
    root.append(
      h("h2", { class: "view-title" }, "Chat", h("span", { class: "meta" },
        "somente leitura (Read, Grep, Glob)" + (cfg.chatBudgetUsd != null ? ` · teto US$ ${cfg.chatBudgetUsd}` : ""))),
      form, log);
    paint();
    return root;
  }

  window.QUIViews = window.QUIViews || {};
  window.QUIViews.sessions = sessions;
  window.QUIViews.chat = chat;
})();
