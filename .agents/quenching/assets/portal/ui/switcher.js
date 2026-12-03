/* Seletor de projetos da interface nova (Ctrl+K / ⌘K, ou o botão da lateral): busca por nome, caminho
   ou branch, recentes primeiro, worktrees agrupados sob o repositório e o campo "Adicionar pasta".
   Troca o projeto por window.QUI.switchProject (ui.js, só leitura) e é o único arquivo que escreve
   aqui, em duas rotas do servidor central: POST /api/recent (marca o uso) e POST /api/projects
   (registra a pasta). Monta o DOM só por h() e não guarda token: o cookie do portal vai com
   credentials same-origin. */
(function (root) {
  "use strict";

  /* The rows the list shows for a query: projects whose name, path or any worktree branch/path
     contains it (case-insensitive), the recent ones first in recent order, the rest by name. */
  function order(projects, recent, query) {
    const q = String(query || "").trim().toLowerCase();
    const rank = new Map((recent || []).map((name, i) => [name, i]));
    const hit = (p) => !q || [p.name, p.path].concat((p.worktrees || []).flatMap((w) => [w.branch, w.path]))
      .some((v) => v && String(v).toLowerCase().includes(q));
    return (projects || []).filter(hit).sort((a, b) => {
      const ra = rank.has(a.name) ? rank.get(a.name) : Infinity;
      const rb = rank.has(b.name) ? rank.get(b.name) : Infinity;
      return ra !== rb ? ra - rb : a.name.localeCompare(b.name);
    });
  }

  if (typeof module !== "undefined" && module.exports) module.exports = { order };
  if (typeof document === "undefined") return;

  const QUI = () => root.QUI;
  let box = null, input = null, list = null, note = null, folder = null, opener = null;
  let rows = [], active = 0;

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v == null) continue;
      if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
      else if (k === "class") el.className = v;
      else el.setAttribute(k, v === true ? "" : String(v));
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid);
    return el;
  }

  async function post(route, data) {
    let res, body;
    try {
      res = await fetch("/api/" + route, { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
      body = await res.json();
    } catch (e) {
      return { ok: false, code: "network", message: "o servidor do portal não respondeu" };
    }
    if (!res.ok && body.ok !== false) body.ok = false;
    return body;
  }

  function say(text) { note.textContent = text || ""; }

  function worktreeLine(w) {
    const where = w.branch || w.path.split(/[\\/]/).pop();
    return h("li", { class: "sw-tree" }, where,
      w.main ? h("span", { class: "sw-chip" }, "principal") : null,
      w.slot ? h("span", { class: "sw-chip" }, w.locked ? "slot em uso" : "slot livre") : null);
  }

  function paint() {
    const ui = QUI();
    rows = order(ui.projects(), ui.recent(), input.value);
    active = Math.min(active, Math.max(0, rows.length - 1));
    const recent = new Set(ui.recent());
    const items = rows.map((p, i) => {
      const trees = (p.worktrees || []).filter((w) => !w.main);
      return h("li", { role: "option", id: "sw-opt-" + i, class: "sw-item", "aria-selected": String(i === active),
        on: { click: () => choose(p.name), mousemove: () => { if (active !== i) { active = i; mark(); } } } },
        h("span", { class: "sw-name" }, p.name,
          p.name === ui.current() ? h("span", { class: "sw-chip" }, "aberto") : null,
          recent.has(p.name) ? h("span", { class: "sw-chip" }, "recente") : null,
          p.compatible === false ? h("span", { class: "sw-chip sw-bad", title: "A parte maior da versão difere da do app; atualize pela página Módulos" },
            "incompatível " + (p.installedVersion || "")) : null),
        h("span", { class: "sw-path" }, p.path),
        trees.length ? h("ul", { class: "sw-trees", "aria-label": "Worktrees de " + p.name }, trees.map(worktreeLine)) : null);
    });
    list.replaceChildren(...(items.length ? items : [h("li", { class: "sw-empty", role: "presentation" }, "Nenhum projeto corresponde.")]));
    input.setAttribute("aria-activedescendant", rows.length ? "sw-opt-" + active : "");
  }

  function mark() {
    list.querySelectorAll("[role=option]").forEach((el, i) => el.setAttribute("aria-selected", String(i === active)));
    input.setAttribute("aria-activedescendant", rows.length ? "sw-opt-" + active : "");
    const el = document.getElementById("sw-opt-" + active);
    if (el && el.scrollIntoView) el.scrollIntoView({ block: "nearest" });
  }

  function choose(name) {
    close();
    QUI().switchProject(name);
  }

  async function addFolder() {
    const path = folder.value.trim();
    if (!path) { say("Informe o caminho de uma pasta dentro do repositório."); return; }
    say("Registrando…");
    const r = await post("projects", { path });
    if (!r.ok) { say((r.message || r.code || "não foi possível registrar") + (r.code ? " (" + r.code + ")" : "")); return; }
    await QUI().reloadProjects().catch(() => {});
    folder.value = "";
    close();
    QUI().switchProject(r.project.name);
  }

  function build() {
    input = h("input", { type: "search", class: "sw-input", role: "combobox", "aria-expanded": "true",
      "aria-controls": "sw-list", "aria-label": "Buscar projeto", placeholder: "Buscar projeto, pasta ou branch",
      autocomplete: "off", spellcheck: "false", on: { input: () => { active = 0; paint(); } } });
    list = h("ul", { id: "sw-list", class: "sw-list", role: "listbox", "aria-label": "Projetos" });
    note = h("p", { class: "sw-note", role: "status" });
    folder = h("input", { type: "text", class: "sw-folder", "aria-label": "Caminho da pasta a adicionar",
      placeholder: "/caminho/da/pasta", autocomplete: "off", spellcheck: "false",
      on: { keydown: (e) => { if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); addFolder(); } } } });
    const add = h("form", { class: "sw-add", on: { submit: (e) => { e.preventDefault(); addFolder(); } } },
      folder, h("button", { type: "submit", class: "ghost" }, "Adicionar pasta"));
    const dialog = h("div", { class: "sw-dialog", role: "dialog", "aria-modal": "true", "aria-label": "Trocar de projeto" },
      h("h2", { class: "sw-title" }, "Trocar de projeto"), input, list, add, note);
    box = h("div", { class: "sw-overlay", hidden: true,
      on: { mousedown: (e) => { if (e.target === box) close(); }, keydown: onKey } }, dialog);
    document.body.append(box);
  }

  function focusables() {
    return [...box.querySelectorAll("input, button")].filter((el) => !el.disabled);
  }

  function onKey(e) {
    if (e.key === "Escape") { e.preventDefault(); close(); return; }
    if (e.key === "Tab") {
      const els = focusables(), first = els[0], last = els[els.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      return;
    }
    if (e.target !== input) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (rows.length) active = (active + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length;
      mark();
    } else if (e.key === "Enter" && rows[active]) {
      e.preventDefault();
      choose(rows[active].name);
    }
  }

  async function open() {
    if (!box) build();
    if (!box.hidden) return;
    opener = document.activeElement;
    box.hidden = false;
    say("");
    input.value = "";
    active = 0;
    paint();
    input.focus();
    try { await QUI().reloadProjects(); paint(); } catch (e) { /* keeps the list it has */ }
  }

  function close() {
    if (!box || box.hidden) return;
    box.hidden = true;
    if (opener && opener.focus) opener.focus();
  }

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (box && !box.hidden) close(); else open();
    }
  });
  const button = document.getElementById("switcher-open");
  if (button) button.addEventListener("click", open);

  /* ui.js announces every change of project; the use is recorded here, then the order is read again. */
  root.addEventListener("quenching:project", async (e) => {
    const r = await post("recent", { project: e.detail.name });
    if (r.ok) QUI().reloadProjects().catch(() => {});
  });
})(typeof window !== "undefined" ? window : globalThis);
