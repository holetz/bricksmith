"""An axe-like accessibility check for the portal's pages, run inside the page, and a harness over every built-in panel.

The check is one JavaScript function (:data:`CHECK`) returning violations as text: a missing document language, not one
``main`` landmark, not one ``h1`` per screen, duplicate ids, controls and links without an accessible name, images
without text alternatives, ``aria-labelledby``/``aria-describedby``/``aria-activedescendant`` pointing at nothing, and
text below 4.5:1, large text included (a disabled control is the one exception, as in WCAG). It covers the rules the portal's design promises; it is not the axe-core library.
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

CHECK = """
() => {
  const out = [];
  const visible = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length) &&
    getComputedStyle(el).visibility !== "hidden";
  const label = (el) => `${el.tagName.toLowerCase()}${el.id ? "#" + el.id : ""}${el.className && typeof el.className === "string" ? "." + el.className.trim().split(/\\s+/)[0] : ""}`;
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
  const checked = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node.parentElement;
    if (!el || checked.has(el) || !node.nodeValue.trim() || !visible(el)) continue;
    if (el.closest("[disabled], [aria-disabled=true], script, style, .sr-only, .skip-link")) continue;
    checked.add(el);
    const style = getComputedStyle(el);
    const bg = background(el);
    const fg = over(rgba(style.color).map((v, i) => (i === 3 ? v * (parseFloat(style.opacity) || 1) : v)), bg);
    const [hi, lo] = [lum(fg), lum(bg)].sort((x, y) => y - x);
    const ratio = (hi + 0.05) / (lo + 0.05);
    // one limit for every size: the portal's design asks more of large text than the 3:1 of WCAG AA
    if (ratio < 4.5) out.push(`low contrast ${ratio.toFixed(2)} on ${label(el)}: "${node.nodeValue.trim().slice(0, 30)}"`);
  }
  return out;
}
"""


def violations(page: Any) -> list[str]:  # noqa: ANN401 - a Playwright page
    """Run the check in ``page`` and return what it found (an empty list is a pass)."""
    return list(page.evaluate(CHECK))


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
