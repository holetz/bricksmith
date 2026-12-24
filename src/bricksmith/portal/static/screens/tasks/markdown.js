// A small markdown subset turned straight into Preact elements, for spec sections. There is no HTML sink: every piece
// of text becomes a text node, so raw HTML in a body is shown as text and never parsed. Links keep only http(s),
// "#" and relative targets; anything else ("javascript:", "data:") is shown as plain text.
import { html } from "/static/js/kit.js";

// C0 controls, DEL and whitespace are dropped the way a browser's URL parser drops them, so "\u0001javascript:" and
// "java\tscript:" are judged as the "javascript:" they resolve to; backslashes count as slashes.
const STRIP = /[\u0000-\u0020\u007f-\u009f]/g;

export function safeHref(url) {
  const target = String(url || "").replace(STRIP, "").replaceAll("\\", "/");
  if (!target) return "";
  if (target.startsWith("#")) return target;
  let parsed;
  try {
    parsed = new URL(target, "http://same-origin.invalid/");
  } catch {
    return "";
  }
  if (/^https?:\/\//i.test(target)) return /^https?:$/.test(parsed.protocol) ? target : "";
  // Relative only: the parser kept the placeholder origin, so no scheme and no "//host" took the link off site.
  if (parsed.origin !== "http://same-origin.invalid" || target.startsWith("//")) return "";
  return target;
}

// An underscore inside a word ("num_loss_value") is part of a name, never emphasis.
const INLINE = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\[[^\]]+\]\([^)\s]+\))|(\*[^*\s][^*]*\*)|((?<![\p{L}\p{N}_])_[^_\s][^_]*_(?![\p{L}\p{N}_]))/gu;

// Inline text: code spans, bold, italic and links; everything else stays a string (escaped by Preact).
export function inline(text, depth = 0) {
  const out = [];
  let last = 0;
  for (const match of String(text).matchAll(INLINE)) {
    if (match.index > last) out.push(text.slice(last, match.index));
    const [token] = match;
    if (match[1]) out.push(html`<code>${token.slice(1, -1)}</code>`);
    else if (match[2]) out.push(html`<strong>${depth ? token.slice(2, -2) : inline(token.slice(2, -2), 1)}</strong>`);
    else if (match[3]) {
      const split = token.indexOf("](");
      const label = token.slice(1, split);
      const href = safeHref(token.slice(split + 2, -1));
      const external = /^https?:/i.test(href);
      out.push(href ? html`<a href=${href} target=${external ? "_blank" : undefined}
        rel=${external ? "noopener noreferrer" : undefined}>${label}</a>` : token);
    } else out.push(html`<em>${token.slice(1, -1)}</em>`);
    last = match.index + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const TASK = /^\[([ xX])\]\s+(.*)$/;

function listItem(text) {
  const task = TASK.exec(text);
  if (!task) return html`<li>${inline(text)}</li>`;
  const done = task[1] !== " ";
  return html`<li class="md-task"><input type="checkbox" checked=${done} disabled aria-label=${done ? "done" : "open"} />
    ${" "}${inline(task[2])}</li>`;
}

// Block structure: fenced code, headings (nested under the section's own heading), lists, quotes, tables and paragraphs.
export function Markdown({ text, level = 3 }) {
  const lines = String(text || "").replace(/\r\n/g, "\n").split("\n");
  const blocks = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim() || /^<!--.*-->\s*$/.test(line)) { i += 1; continue; }
    if (line.startsWith("```")) {
      const body = [];
      i += 1;
      while (i < lines.length && !lines[i].startsWith("```")) body.push(lines[i++]);
      i += 1;
      blocks.push(html`<pre class="md-code"><code>${body.join("\n")}</code></pre>`);
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      const tag = `h${Math.min(6, level + heading[1].length - 1)}`;
      blocks.push(html`<${tag} class="md-heading">${inline(heading[2])}<//>`);
      i += 1;
      continue;
    }
    if (LIST.test(line)) {
      const ordered = /^\s*\d/.test(line);
      const items = [];
      while (i < lines.length && (LIST.test(lines[i]) || (lines[i].startsWith("  ") && lines[i].trim() && items.length))) {
        const item = LIST.exec(lines[i]);
        if (item) items.push(item[3]);
        else items[items.length - 1] += " " + lines[i].trim();
        i += 1;
      }
      blocks.push(ordered ? html`<ol>${items.map(listItem)}</ol>` : html`<ul>${items.map(listItem)}</ul>`);
      continue;
    }
    if (line.startsWith(">")) {
      const quote = [];
      while (i < lines.length && lines[i].startsWith(">")) quote.push(lines[i++].replace(/^>\s?/, ""));
      blocks.push(html`<blockquote>${inline(quote.join(" "))}</blockquote>`);
      continue;
    }
    if (line.trimStart().startsWith("|")) {
      const rows = [];
      while (i < lines.length && lines[i].trimStart().startsWith("|")) rows.push(lines[i++]);
      blocks.push(html`<pre class="md-table">${rows.join("\n")}</pre>`);
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|>|\s*\|)/.test(lines[i]) && !LIST.test(lines[i])) {
      para.push(lines[i++].trim());
    }
    blocks.push(html`<p>${inline(para.join(" "))}</p>`);
  }
  return html`<div class="md" data-test="markdown">${blocks}</div>`;
}
