// Um subconjunto de markdown transformado direto em elementos Preact, para as seções da spec (porte de bricksmith
// static/screens/tasks/markdown.js). Não há sink de HTML: todo pedaço de texto vira um nó de texto, então HTML cru num
// corpo aparece como texto e nunca é interpretado. Links mantêm só http(s), "#" e alvos relativos; qualquer outro
// ("javascript:", "data:") aparece como texto puro.
import { html } from "/static/js/kit.js";

// Controles C0, DEL e espaço caem como o parser de URL do navegador os derruba, então "\u0001javascript:" e
// "java\tscript:" são julgados como o "javascript:" que resolvem; barras invertidas contam como barras.
const STRIP = /[\u0000- \u007f-\u009f]/g;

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
  // Só relativo: o parser manteve a origem de mentira, então nenhum esquema e nenhum "//host" levou o link para fora.
  if (parsed.origin !== "http://same-origin.invalid" || target.startsWith("//")) return "";
  return target;
}

const INLINE = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\[[^\]]+\]\([^)\s]+\))|(\*[^*\s][^*]*\*)|((?<!\w)_[^_\s][^_]*_(?!\w))/g;

// Texto em linha: code spans, negrito, itálico e links; o resto fica string (escapada pelo Preact).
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
const TASK = /^\[([ xX!~])\]\s+(.*)$/;

function listItem(text) {
  const task = TASK.exec(text);
  if (!task) return html`<li>${inline(text)}</li>`;
  const done = task[1] === "x" || task[1] === "X";
  const word = done ? "feita" : task[1] === "!" ? "bloqueada" : task[1] === "~" ? "fora do escopo" : "aberta";
  return html`<li class="md-task"><input type="checkbox" checked=${done} disabled aria-label=${word} />
    ${" "}${inline(task[2])}</li>`;
}

const cells = (row) => row.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((cell) => cell.trim().replaceAll("\\|", "|"));

// Uma tabela com cabeçalho; ela rola sozinha quando é larga, e a página não.
function Table({ rows }) {
  const ruled = rows.length > 1 && /^[\s|:-]+$/.test(rows[1]);
  const body = ruled ? rows.slice(2) : rows;
  return html`<div class="md-table scroll-x"><table class="table">
    ${ruled ? html`<thead><tr>${cells(rows[0]).map((c) => html`<th>${inline(c)}</th>`)}</tr></thead>` : null}
    <tbody>${body.map((row) => html`<tr>${cells(row).map((c) => html`<td>${inline(c)}</td>`)}</tr>`)}</tbody></table></div>`;
}

// Estrutura de blocos: código cercado, títulos (aninhados sob o título da seção), listas, citações, tabelas e parágrafos.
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
      blocks.push(html`<${Table} rows=${rows} />`);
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
