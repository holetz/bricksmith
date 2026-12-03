/* Ícones do menu da interface nova: o conjunto único do design-system (16 px, traço 1,5, pontas
   redondas, currentColor), com os mesmos caminhos de ICONS em design-system/build.py. Desenhados
   por createElementNS, nunca por HTML em texto, para a CSP seguir intacta. Script próprio, carregado
   antes do ui.js, que chama window.QUIIcons.decorate(document) sobre todo elemento com data-icon. */
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    board: "M2.5 2.5h3v11h-3zM6.5 2.5h3v7h-3zM10.5 2.5h3v9h-3z",
    list: "M3 13.5v-4h3v4M6.5 13.5v-11h3v11M10 13.5v-7h3v7",
    human: "M8 13.5v-5L3.5 5.5M8 8.5l4.5-3M3.5 2.5v3h3M12.5 2.5v3h-3",
    epics: "M8 2l6 3-6 3-6-3 6-3ZM2 8l6 3 6-3M2 11l6 3 6-3",
    gantt: "M2.5 3.5h6M5.5 8h6M8.5 12.5h5",
    plus: "M8 3v10M3 8h10",
    reorder: "M5 13V3M2.5 5.5 5 3l2.5 2.5M11 3v10M8.5 10.5 11 13l2.5-2.5",
    push: "M8 10V2.5M4.8 5.5 8 2.5l3.2 3M2.5 10v3.5h11V10",
    sessions: "M2.5 3h11v10h-11zM5 6l2.5 2L5 10M8.5 10.5H11",
    chat: "M2.5 3h11v8H7l-3 2.5V11H2.5z",
    modules: "M2.5 2.5h4.5v4.5h-4.5zM9 2.5h4.5v4.5H9zM2.5 9h4.5v4.5h-4.5zM9 9h4.5v4.5H9z",
    docs: "M4 2.5h6l2.5 2.5v8.5H4zM10 2.5V5h2.5M6 8h4.5M6 10.5h4.5",
    settings: "M2.5 4.5h11M2.5 8h11M2.5 11.5h11M5.5 3v3M10.5 6.5v3M6.5 10v3",
    search: "M7 12A5 5 0 1 0 7 2a5 5 0 0 0 0 10Zm7 2-3.5-3.5",
  };

  function icon(name) {
    const el = document.createElementNS(NS, "svg");
    el.setAttribute("class", "i");
    el.setAttribute("viewBox", "0 0 16 16");
    el.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", ICONS[name] || "");
    el.append(path);
    return el;
  }

  /* Puts the icon first inside every element that names one; a second call changes nothing. */
  function decorate(root) {
    for (const el of root.querySelectorAll("[data-icon]")) {
      if (el.querySelector(":scope > svg.i") || !ICONS[el.dataset.icon]) continue;
      el.prepend(icon(el.dataset.icon));
    }
  }

  window.QUIIcons = { ICONS, icon, decorate };
})();
