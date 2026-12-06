"""Render the task graph as one self-contained, editable HTML diagram.

Tasks sit in layer columns: a task's layer is the length of its longest chain of ``data`` and ``after``
predecessors. A read no task produces (an external resource or an unresolved reference) becomes a source
node in the first column, so every edge has two ends. The page carries its data, styles and script inline:
it can be opened offline, nodes dragged and annotated, the edited page saved and the drawing exported.

The page holds a digest of its own text. :func:`write_diagram` replaces only a page whose digest still
matches, so a page someone edited and saved is never overwritten without ``force``.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.graph.model import AFTER
from bricksmith.tasks.declaration import DATA

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph.model import TaskGraph

#: The ``name`` of the meta element that carries the page digest.
MARKER = "bricksmith-diagram"
_MARKER_TAG = '<meta name="' + MARKER + '" content="sha256:{digest}">'
_MARKER_RE = re.compile(r'<meta name="' + MARKER + r'" content="sha256:([0-9a-f]{64})">')
#: Prefix of the identity of a source node: a read no task in the graph produces.
SOURCE = "source:"
_ORDERING = frozenset({DATA, AFTER})


def layers(graph: TaskGraph) -> dict[str, int]:
    """Return each task's layer: the longest chain of ``data`` and ``after`` predecessors before it.

    Temporal edges never constrain, as in :meth:`TaskGraph.order`. Tasks caught in a cycle get the layer after
    the deepest placed task, so an invalid graph can still be drawn.
    """
    ids = {node.id for node in graph.tasks}
    preds: dict[str, set[str]] = {task_id: set() for task_id in ids}
    for edge in graph.edges:
        if edge.kind in _ORDERING and edge.producer in ids and edge.producer != edge.consumer:
            preds[edge.consumer].add(edge.producer)
    depth: dict[str, int] = {}
    waiting = {task_id: set(needs) for task_id, needs in preds.items()}
    ready = sorted(task_id for task_id, needs in waiting.items() if not needs)
    while ready:
        current = ready.pop(0)
        depth[current] = max((depth[p] + 1 for p in preds[current]), default=0)
        del waiting[current]
        freed = [task_id for task_id, needs in waiting.items() if current in needs and len(needs) == 1]
        for needs in waiting.values():
            needs.discard(current)
        ready = sorted({*ready, *freed})
    stuck = max(depth.values(), default=-1) + 1
    for task_id in waiting:
        depth[task_id] = stuck
    return dict(sorted(depth.items()))


def diagram_data(graph: TaskGraph) -> dict[str, object]:
    """Return the nodes, edges and column count the page draws, every list in stable order."""
    layer = layers(graph)
    ids = set(layer)
    sources: dict[str, str] = {}
    edges: list[dict[str, object]] = []
    for edge in sorted(graph.edges, key=lambda item: item.sort_key()):
        if edge.producer in ids:
            start = edge.producer
        else:
            label = edge.target or edge.reference
            start = SOURCE + label
            sources[start] = "unresolved" if edge.target is None else edge.kind
        edges.append(
            {
                "from": start,
                "kind": edge.kind,
                "provenance": edge.provenance,
                "reference": edge.reference,
                "to": edge.consumer,
            }
        )
    shift = 1 if sources else 0
    placed: list[tuple[int, str, dict[str, object]]] = [
        (0, source_id, {"id": source_id, "kind": kind, "label": source_id[len(SOURCE) :], "source": True})
        for source_id, kind in sources.items()
    ]
    for node in graph.tasks:
        entry: dict[str, object] = {
            "enabled": node.enabled,
            "id": node.id,
            "kind": node.kind,
            "label": node.name,
            "line": node.line,
            "path": node.path,
            "scope": node.scope,
            "source": False,
        }
        placed.append((layer[node.id] + shift, node.id, entry))
    rows: dict[int, int] = {}
    nodes: list[dict[str, object]] = []
    for column, _, entry in sorted(placed, key=lambda item: (item[0], item[1])):
        entry["column"] = column
        entry["row"] = rows.get(column, 0)
        rows[column] = entry["row"] + 1
        nodes.append(entry)
    return {"columns": max(rows, default=-1) + 1, "edges": edges, "nodes": nodes}


def _script_json(value: object) -> str:
    """Return JSON safe inside a ``<script>`` element: no character can close the tag or open a comment."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _digest(text: str) -> str:
    """Return the digest of ``text`` with its marker emptied."""
    blank = _MARKER_RE.sub(_MARKER_TAG.format(digest=""), text, count=1)
    return hashlib.sha256(blank.encode("utf-8")).hexdigest()


def render_html(graph: TaskGraph) -> str:
    """Return the diagram page; identical graphs give identical bytes."""
    data = diagram_data(graph)
    page = (
        _PAGE.replace("@@MARKER@@", _MARKER_TAG.format(digest=""))
        .replace("@@STYLE@@", _STYLE)
        .replace("@@GRAPH@@", _script_json(data))
        .replace("@@SCRIPT@@", _SCRIPT)
    )
    return page.replace(_MARKER_TAG.format(digest=""), _MARKER_TAG.format(digest=_digest(page)), 1)


def is_untouched(text: str) -> bool:
    """Tell whether ``text`` is a page this module rendered and nobody changed since."""
    found = _MARKER_RE.search(text)
    return found is not None and found.group(1) == _digest(text)


def write_diagram(path: Path, html: str, *, force: bool = False) -> None:
    """Write ``html`` to ``path``, refusing to replace a file that is not an untouched diagram unless ``force``."""
    if path.exists() and not force:
        current = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if not is_untouched(current):
            msg = (
                f"{path} was edited or not generated by bricksmith; pass --force to replace it "
                "(positions and notes saved in it are lost)"
            )
            raise ValidationError(msg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
@@MARKER@@
<title>Task graph</title>
<style>@@STYLE@@</style>
</head>
<body>
<header>
<strong>Task graph</strong>
<span class="hint">Drag nodes &middot; double-click a node to annotate</span>
<button type="button" data-action="save">Save</button>
<button type="button" data-action="svg">Export SVG</button>
<button type="button" data-action="json">Export JSON</button>
<button type="button" data-action="reset">Reset layout</button>
</header>
<main id="canvas"><svg id="edges" xmlns="http://www.w3.org/2000/svg"></svg></main>
<script type="application/json" id="bricksmith-graph">@@GRAPH@@</script>
<script type="application/json" id="bricksmith-state">{}</script>
<script>@@SCRIPT@@</script>
</body>
</html>
"""

_STYLE = """
body{margin:0;font:13px system-ui,sans-serif;color:#1f2933;background:#f7f8fa}
header{position:sticky;top:0;z-index:2;display:flex;gap:8px;align-items:center;padding:8px 12px;background:#fff;
border-bottom:1px solid #d9dee5}
header .hint{color:#6b7480;margin-right:auto}
button{font:inherit;padding:4px 10px;border:1px solid #b9c1cc;border-radius:4px;background:#fff;cursor:pointer}
#canvas{position:relative}
#edges{position:absolute;left:0;top:0;overflow:visible;pointer-events:none}
.node{position:absolute;width:200px;padding:6px 8px;border:1px solid #8a96a6;border-radius:6px;background:#fff;
cursor:grab;user-select:none;box-sizing:border-box}
.node.source{border-style:dashed;background:#eef1f5}
.node.unresolved{border-color:#c0392b}
.node.disabled{opacity:.55}
.node .name{font-weight:600;overflow-wrap:anywhere}
.node .meta{color:#6b7480;font-size:11px;overflow-wrap:anywhere}
.node .note{margin-top:4px;padding:3px 5px;background:#fff7d6;border-radius:3px;white-space:pre-wrap}
.edge{fill:none;stroke:#5c6b7d;stroke-width:1.4}
.edge.after{stroke-dasharray:6 4}
.edge.temporal{stroke-dasharray:2 3;stroke:#8e6bbf}
.edge.external{stroke:#9aa5b1}
"""

_SCRIPT = r"""
(function () {
  "use strict";
  var graph = JSON.parse(document.getElementById("bricksmith-graph").textContent);
  var stateBlock = document.getElementById("bricksmith-state");
  var state = JSON.parse(stateBlock.textContent || "{}");
  state.positions = state.positions || {};
  state.notes = state.notes || {};
  var canvas = document.getElementById("canvas");
  var svg = document.getElementById("edges");
  var NS = "http://www.w3.org/2000/svg";
  var W = 200, COL = 280, ROW = 96, PAD = 30;
  var boxes = {};

  function home(node) { return {x: PAD + node.column * COL, y: PAD + node.row * ROW}; }
  function at(node) { return state.positions[node.id] || home(node); }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined) { e.textContent = text; }
    return e;
  }

  function drawNode(node) {
    var cls = "node" + (node.source ? " source " + node.kind : "");
    var box = el("div", cls + (node.enabled === false ? " disabled" : ""));
    box.dataset.id = node.id;
    box.appendChild(el("div", "name", node.label));
    box.appendChild(el("div", "meta", node.source ? node.kind + " read" : node.kind + " \u00b7 " + node.scope));
    box.title = node.source ? node.label : node.id + "\n" + node.path + ":" + node.line;
    var note = el("div", "note");
    box.appendChild(note);
    canvas.appendChild(box);
    boxes[node.id] = {el: box, note: note, node: node};
    place(node.id);
    box.addEventListener("pointerdown", startDrag);
    box.addEventListener("dblclick", function () {
      var text = window.prompt("Note for " + node.label, state.notes[node.id] || "");
      if (text === null) { return; }
      if (text) { state.notes[node.id] = text; } else { delete state.notes[node.id]; }
      place(node.id);
      drawEdges();
    });
  }

  function place(id) {
    var b = boxes[id], p = at(b.node);
    b.el.style.left = p.x + "px";
    b.el.style.top = p.y + "px";
    b.note.textContent = state.notes[id] || "";
    b.note.style.display = state.notes[id] ? "block" : "none";
  }

  function anchor(id, side) {
    var b = boxes[id], p = at(b.node), h = b.el.offsetHeight || 40;
    return {x: p.x + (side === "out" ? W : 0), y: p.y + h / 2};
  }

  function edgePath(e) {
    var a = anchor(e.from, "out"), b = anchor(e.to, "in");
    if (e.from === e.to) {
      return curve(a, {x: a.x + 50, y: a.y - 50}, {x: b.x - 50, y: b.y - 50}, b);
    }
    var bend = Math.max(40, Math.abs(b.x - a.x) / 2);
    return curve(a, {x: a.x + bend, y: a.y}, {x: b.x - bend, y: b.y}, b);
  }

  function curve(a, c1, c2, b) {
    return "M" + a.x + " " + a.y + " C" + c1.x + " " + c1.y + " " + c2.x + " " + c2.y + " " + b.x + " " + b.y;
  }

  function size() {
    var w = 0, h = 0;
    Object.keys(boxes).forEach(function (id) {
      var p = at(boxes[id].node);
      w = Math.max(w, p.x + W + PAD);
      h = Math.max(h, p.y + (boxes[id].el.offsetHeight || 40) + PAD);
    });
    return {w: w, h: h};
  }

  function marker(parent) {
    var defs = document.createElementNS(NS, "defs");
    var m = document.createElementNS(NS, "marker");
    m.setAttribute("id", "arrow"); m.setAttribute("viewBox", "0 0 10 10");
    m.setAttribute("refX", "10"); m.setAttribute("refY", "5");
    m.setAttribute("markerWidth", "7"); m.setAttribute("markerHeight", "7"); m.setAttribute("orient", "auto");
    var tip = document.createElementNS(NS, "path");
    tip.setAttribute("d", "M0 0 L10 5 L0 10 z"); tip.setAttribute("fill", "#5c6b7d");
    m.appendChild(tip); defs.appendChild(m); parent.appendChild(defs);
  }

  function drawEdges() {
    while (svg.firstChild) { svg.removeChild(svg.firstChild); }
    marker(svg);
    graph.edges.forEach(function (e) {
      var path = document.createElementNS(NS, "path");
      path.setAttribute("class", "edge " + e.kind);
      path.setAttribute("d", edgePath(e));
      path.setAttribute("marker-end", "url(#arrow)");
      var title = document.createElementNS(NS, "title");
      title.textContent = e.reference + " (" + e.kind + ", " + e.provenance + ")";
      path.appendChild(title);
      svg.appendChild(path);
    });
    var s = size();
    svg.setAttribute("width", s.w); svg.setAttribute("height", s.h);
    canvas.style.width = s.w + "px"; canvas.style.height = s.h + "px";
  }

  var drag = null;
  function startDrag(ev) {
    var id = ev.currentTarget.dataset.id, p = at(boxes[id].node);
    drag = {id: id, dx: ev.clientX - p.x, dy: ev.clientY - p.y};
    ev.currentTarget.setPointerCapture(ev.pointerId);
    ev.currentTarget.addEventListener("pointermove", moveDrag);
    ev.currentTarget.addEventListener("pointerup", endDrag, {once: true});
  }
  function moveDrag(ev) {
    if (!drag) { return; }
    state.positions[drag.id] = {
      x: Math.max(0, Math.round(ev.clientX - drag.dx)),
      y: Math.max(0, Math.round(ev.clientY - drag.dy))
    };
    place(drag.id);
    drawEdges();
  }
  function endDrag(ev) {
    ev.currentTarget.removeEventListener("pointermove", moveDrag);
    drag = null;
  }

  function download(name, type, text) {
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], {type: type}));
    a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  }

  function safeJson(value) {
    return JSON.stringify(value).replace(/</g, "\\u003c").replace(/>/g, "\\u003e").replace(/&/g, "\\u0026");
  }

  function save() {
    var copy = document.documentElement.cloneNode(true);
    copy.querySelectorAll("#canvas .node").forEach(function (n) { n.remove(); });
    var edges = copy.querySelector("#edges");
    while (edges.firstChild) { edges.removeChild(edges.firstChild); }
    edges.removeAttribute("width"); edges.removeAttribute("height");
    copy.querySelector("#canvas").removeAttribute("style");
    copy.querySelector("#bricksmith-state").textContent = safeJson(state);
    var name = (location.pathname.split("/").pop() || "task-graph.html");
    download(name, "text/html", "<!DOCTYPE html>\n" + copy.outerHTML + "\n");
  }

  function escapeXml(text) {
    return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function svgText(x, y, attrs, text) {
    return '<text x="' + x + '" y="' + y + '"' + attrs + ">" + escapeXml(text) + "</text>";
  }

  function exportSvg() {
    var s = size(), out = [];
    out.push('<svg xmlns="' + NS + '" width="' + s.w + '" height="' + s.h +
      '" font-family="sans-serif" font-size="12">');
    out.push('<defs><marker id="arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7"' +
      ' orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="#5c6b7d"/></marker></defs>');
    graph.edges.forEach(function (e) {
      var dash = {after: ' stroke-dasharray="6 4"', temporal: ' stroke-dasharray="2 3"'}[e.kind] || "";
      out.push('<path d="' + edgePath(e) + '" fill="none" stroke="#5c6b7d" stroke-width="1.4"' + dash +
        ' marker-end="url(#arrow)"/>');
    });
    Object.keys(boxes).sort().forEach(function (id) {
      var b = boxes[id], p = at(b.node), h = b.el.offsetHeight || 40;
      out.push('<rect x="' + p.x + '" y="' + p.y + '" width="' + W + '" height="' + h +
        '" rx="6" fill="#fff" stroke="#8a96a6"/>');
      out.push(svgText(p.x + 8, p.y + 18, ' font-weight="bold"', b.node.label));
      if (state.notes[id]) {
        out.push(svgText(p.x + 8, p.y + 34, ' fill="#7a5d00"', state.notes[id]));
      }
    });
    out.push("</svg>");
    download("task-graph.svg", "image/svg+xml", out.join("\n") + "\n");
  }

  document.querySelector("header").addEventListener("click", function (ev) {
    var action = ev.target && ev.target.dataset ? ev.target.dataset.action : null;
    if (action === "save") { save(); }
    if (action === "svg") { exportSvg(); }
    if (action === "json") {
      download("task-graph.json", "application/json", JSON.stringify({graph: graph, state: state}, null, 2) + "\n");
    }
    if (action === "reset") { state.positions = {}; Object.keys(boxes).forEach(place); drawEdges(); }
  });

  graph.nodes.forEach(drawNode);
  drawEdges();
})();
"""
