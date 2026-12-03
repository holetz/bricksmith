/* Virtual list: only the rows near the viewport exist in the DOM.
   `range` is pure (testable without a browser); `mount` wires it to a scrollable element. */
(function (root) {
  "use strict";

  function range({ count, rowHeight, scrollTop, viewport, overscan }) {
    const total = Math.max(0, count) * rowHeight;
    if (count <= 0 || rowHeight <= 0) return { start: 0, end: 0, offset: 0, total: 0 };
    const first = Math.floor(Math.max(0, scrollTop) / rowHeight);
    const last = Math.ceil((Math.max(0, scrollTop) + Math.max(0, viewport)) / rowHeight);
    const start = Math.min(count - 1, Math.max(0, first - overscan));
    const end = Math.min(count, Math.max(start + 1, last + overscan));
    return { start, end, offset: start * rowHeight, total };
  }

  function mount(el, { count, rowHeight, render, overscan = 6, empty }) {
    el.classList.add("vlist");
    const spacer = document.createElement("div");
    spacer.className = "vlist-spacer";
    const win = document.createElement("div");
    win.className = "vlist-window";
    spacer.append(win);
    el.replaceChildren(spacer);
    let shown = "";
    function paint() {
      if (count <= 0) {
        spacer.style.height = "0px";
        win.replaceChildren(...(empty ? [empty()] : []));
        return;
      }
      const r = range({ count, rowHeight, scrollTop: el.scrollTop, viewport: el.clientHeight || 600, overscan });
      spacer.style.height = r.total + "px";
      const key = r.start + ":" + r.end;
      if (key === shown) return;
      shown = key;
      win.style.transform = "translateY(" + r.offset + "px)";
      const rows = [];
      for (let i = r.start; i < r.end; i++) rows.push(render(i));
      win.replaceChildren(...rows);
    }
    el.addEventListener("scroll", paint, { passive: true });
    paint();
    return {
      refresh(next) { if (next !== undefined) count = next; shown = ""; paint(); },
      scrollToIndex(i) { el.scrollTop = Math.max(0, Math.min(count - 1, i)) * rowHeight; paint(); },
      get rendered() { return win.childElementCount; },
    };
  }

  const api = { range, mount };
  root.QVList = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
