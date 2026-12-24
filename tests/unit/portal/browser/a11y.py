"""An axe-like accessibility check for the portal's pages, run inside the page, and a harness over every built-in panel.

:func:`violations` returns what it found as text: a missing document language, not one ``main`` landmark, not one ``h1``
per screen, duplicate ids, controls and links without an accessible name, images without text alternatives,
``aria-labelledby``/``aria-describedby``/``aria-activedescendant`` pointing at nothing, and text below 4.5:1, large text
included. The *Skip to content* link stays above the window until the keyboard reaches it, so it is never measured
there: the check moves the focus to it with the Tab key, measures it where a person sees it and puts the focus back. It
covers the rules the portal's design promises; it is not the axe-core library.

The contrast check leaves out these texts, and no other:

- a disabled control (``disabled`` or ``aria-disabled=true``, the palette's *No panel matches* line among them): WCAG asks
  no contrast of what nobody can use;
- ``.sr-only`` text: it is there for screen readers and never drawn. The class alone is no excuse: a text that carries it
  and takes more than its one clipped pixel is measured;
- text the page does not draw at that moment (``display: none``, ``visibility: hidden``, the options of a closed list, the
  tooltip of a drawing, a script, a style sheet): there is nothing to see until a test opens the state that draws it;
- the labels of an SVG drawing, what a field holds and its placeholder: their colour is not the ``color`` of a text on
  the page, so ``INK`` in ``fidelity.py`` measures them, on every built-in route;
- what a chart draws on its canvas (axes, legends, cells): ``CHARTS`` in ``fidelity.py`` measures the colours given to
  the chart against its background;
- what an image draws (a project's logo): pixels, which no check reads.

The opacity of the text's element and of each of its ancestors counts. An opacity of 0 counts as 1, so a control that
shows only under the pointer is measured as it looks when shown.
"""

# ruff: noqa: E501 - the embedded JavaScript keeps its own line lengths

from __future__ import annotations

import socket
import threading
from typing import TYPE_CHECKING, Any

import uvicorn

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness

if TYPE_CHECKING:
    from pathlib import Path

#: What every contrast check shares: the name of an element, the colour behind it and the ratio of an ink over it, faded
#: by the opacity of the element and of each of its ancestors.
CONTRAST = """
  const label = (el) => `${el.tagName.toLowerCase()}${el.id ? "#" + el.id : ""}${el.className && typeof el.className === "string" ? "." + el.className.trim().split(/\\s+/)[0] : ""}`;
  const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  const rgba = (css) => {
    const m = css.match(/rgba?\\(([^)]+)\\)/);
    let parts;
    if (m) parts = m[1].split(/[\\s,/]+/).filter(Boolean);
    else { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = css; canvas.fillRect(0, 0, 1, 1); const d = canvas.getImageData(0, 0, 1, 1).data; parts = [d[0], d[1], d[2], d[3] / 255]; }
    const n = parts.map((p, i) => (String(p).endsWith("%") ? parseFloat(p) / (i === 3 ? 100 : 1) : parseFloat(p)));
    return [n[0], n[1], n[2], n.length > 3 ? n[3] : 1];
  };
  const over = (top, bottom) => {
    const a = top[3] + bottom[3] * (1 - top[3]);
    return a === 0 ? [255, 255, 255, 1] : [0, 1, 2].map((i) => (top[i] * top[3] + bottom[i] * bottom[3] * (1 - top[3])) / a).concat(a);
  };
  const background = (el) => {
    const stack = [];
    for (let n = el; n; n = n.parentElement) stack.push(rgba(getComputedStyle(n).backgroundColor));
    let color = [255, 255, 255, 1];
    for (const layer of stack.reverse()) color = over(layer, color);
    return color;
  };
  const lum = (c) => {
    const [r, g, b] = c.slice(0, 3).map((v) => { const s = v / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (el, ink, under) => {
    let fg = over(ink, under), bg = under;
    // an element with an opacity fades its text and its own background together into what lies behind it
    for (let n = el; n; n = n.parentElement) {
      const opacity = parseFloat(getComputedStyle(n).opacity);
      if (!(opacity > 0 && opacity < 1)) continue;
      const behind = n.parentElement ? background(n.parentElement) : [255, 255, 255, 1];
      [fg, bg] = [fg, bg].map((c) => c.map((v, i) => (i === 3 ? 1 : v * opacity + behind[i] * (1 - opacity))));
    }
    const [hi, lo] = [lum(fg), lum(bg)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const contrast = (el) => ratio(el, rgba(getComputedStyle(el).color), background(el));
"""

_CHECK = (
    "() => {"
    + CONTRAST
    + """
  const out = [];
  const visible = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length) &&
    getComputedStyle(el).visibility !== "hidden";
  if (!document.documentElement.lang) out.push("html has no lang");
  const mains = document.querySelectorAll("main, [role=main]").length;
  if (mains !== 1) out.push(`expected one main landmark, found ${mains}`);
  const h1 = [...document.querySelectorAll("h1")].filter(visible).length;
  if (h1 !== 1) out.push(`expected one visible h1, found ${h1}`);
  const seen = new Set();
  for (const el of document.querySelectorAll("[id]")) {
    if (seen.has(el.id)) out.push(`duplicate id ${el.id}`);
    seen.add(el.id);
  }
  const textOf = (el) => (el.textContent || "").trim();
  const named = (el) => {
    if ((el.getAttribute("aria-label") || "").trim()) return true;
    const by = el.getAttribute("aria-labelledby");
    if (by && by.split(/\\s+/).some((id) => { const t = document.getElementById(id); return t && textOf(t); })) return true;
    if (el.labels && [...el.labels].some((l) => textOf(l))) return true;
    if ((el.getAttribute("title") || "").trim()) return true;
    if (el.tagName === "INPUT" && ["submit", "button", "reset"].includes(el.type) && el.value) return true;
    if (el.tagName === "SELECT" || el.tagName === "INPUT" || el.tagName === "TEXTAREA") return false;
    if (textOf(el)) return true;
    return !!el.querySelector("img[alt]:not([alt=''])");
  };
  const controls = "button, a[href], input:not([type=hidden]), select, textarea, [role=button], [role=link], [role=option], [role=combobox], summary";
  for (const el of document.querySelectorAll(controls)) {
    if (visible(el) && !named(el)) out.push(`control without an accessible name: ${label(el)}`);
  }
  for (const img of document.querySelectorAll("img")) {
    if (!img.hasAttribute("alt") && img.getAttribute("role") !== "presentation") out.push(`img without alt: ${label(img)}`);
  }
  for (const attr of ["aria-labelledby", "aria-describedby", "aria-activedescendant"]) {
    for (const el of document.querySelectorAll(`[${attr}]`)) {
      for (const id of el.getAttribute(attr).split(/\\s+/).filter(Boolean)) {
        if (!document.getElementById(id)) out.push(`${attr} points at a missing id ${id} on ${label(el)}`);
      }
    }
  }
  for (const el of document.querySelectorAll("[aria-expanded=true][aria-controls]")) {
    if (!document.getElementById(el.getAttribute("aria-controls"))) out.push(`aria-controls points at nothing on ${label(el)}`);
  }
  const checked = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node.parentElement;
    if (!el || checked.has(el) || !node.nodeValue.trim() || !visible(el)) continue;
    if (el.closest("[disabled], [aria-disabled=true], .skip-link")) continue; // the link: measured with the focus, below
    const unseen = el.closest(".sr-only");
    if (unseen && unseen.offsetWidth <= 1 && unseen.offsetHeight <= 1) continue;
    checked.add(el);
    const found = contrast(el);
    // one limit for every size: the portal's design asks more of large text than the 3:1 of WCAG AA
    if (found < 4.5) out.push(`low contrast ${found.toFixed(2)} on ${label(el)}: "${node.nodeValue.trim().slice(0, 30)}"`);
  }
  return out;
}
"""
)


#: The skip link while it has the keyboard's focus: it is inside the window, and its text reads at 4.5:1.
_SKIP_LINK = (
    "(el) => {"
    + CONTRAST
    + """
  if (!el.matches(":focus-visible")) return [`the keyboard does not reach ${label(el)}`];
  const out = [], at = el.getBoundingClientRect(), found = contrast(el);
  if (at.left < 0 || at.top < 0 || at.right > innerWidth || at.bottom > innerHeight) out.push(`${label(el)} is out of sight with the focus on it`);
  if (found < 4.5) out.push(`low contrast ${found.toFixed(2)} on the focused ${label(el)}: "${el.textContent.trim().slice(0, 30)}"`);
  return out;
}
"""
)


def _skip_links(page: Any) -> list[str]:  # noqa: ANN401 - a Playwright page
    """Reach each skip link of ``page`` with the Tab key, measure it there and give the focus back."""
    found: list[str] = []
    for link in page.query_selector_all(".skip-link"):
        before = page.evaluate_handle("() => document.activeElement")
        # one step past the link and one back, so the browser itself gives it the focus a keyboard gives
        link.focus()
        page.keyboard.press("Tab")
        page.keyboard.press("Shift+Tab")
        found += link.evaluate(_SKIP_LINK)
        link.evaluate(
            "(el, before) => { el.blur(); if (before && before !== document.body) before.focus({ preventScroll: true }); }",
            before,
        )
    return found


#: Resolves once the effects that wait for the paint have run. Preact runs the effects of a render in a timer after the
#: next frame, so a frame and then a timer come after every effect already waiting; the second round is for the effects
#: of what the first ones rendered.
_PAINTED = """() => new Promise((done) => {
  const round = (left) => (left ? requestAnimationFrame(() => setTimeout(() => round(left - 1))) : done());
  round(2);
})"""


def violations(page: Any) -> list[str]:  # noqa: ANN401 - a Playwright page
    """Run the check in ``page`` and return what it found (an empty list is a pass).

    The shell gives the focus to the content of a new screen in an effect after the paint, so the effects still waiting
    run first: one that ran between two keys of the check would take the focus from the skip link.
    """
    page.evaluate(_PAINTED)
    return [*page.evaluate(_CHECK), *_skip_links(page)]


class AllPanels(Harness):
    """The portal over every built-in panel, in a project directory that holds a ``bricksmith.toml``."""

    def __init__(self, root: Path) -> None:
        """Build the registry from the built-ins only (no entry points) and bind a free port."""
        project = root / "demo-project"
        project.mkdir()
        (project / "bricksmith.toml").write_text('[portal]\nprofile = "free"\n', encoding="utf-8")
        registry = Registry.load(plugins=[])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.registry = registry
        self.app = create_portal(
            registry, project=project, config=PortalConfig(profile="free", refresh_seconds=600), allowed_hosts=hosts,
            session=self.session,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)
