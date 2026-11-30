// Keyboard shortcuts of the queue and their help dialog. One listener on the document, never active while the focus
// is in a field and never with a modifier held, so typing and the browser's own shortcuts are left alone.
import { html, useEffect, useRef } from "./lib.js";

export const SHORTCUTS = [
  ["j / k", "Move down / up the queue"],
  ["x", "Select or unselect the focused alert"],
  ["i", "Ignore (then type the reason)"],
  ["s", "Snooze (then type the reason)"],
  ["c", "Close with a resolution (then type the reason)"],
  ["a", "Mark as under analysis (then type the reason)"],
  ["/", "Search the messages"],
  ["?", "Show or hide this help"],
  ["Esc", "Close the panel or the help"],
];

const typing = (target) => {
  if (!target || !target.tagName) return false;
  const tag = target.tagName.toLowerCase();
  if (tag === "input") return !["checkbox", "radio", "button", "submit", "reset"].includes((target.type || "").toLowerCase());
  return tag === "select" || tag === "textarea" || target.isContentEditable;
};

// `handlers` maps a key to a function; the latest map is used on every key, so callers pass fresh closures.
export function useShortcuts(handlers) {
  const latest = useRef(handlers);
  latest.current = handlers;
  useEffect(() => {
    const onKey = (event) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (typing(event.target) && event.key !== "Escape") return;
      const handler = latest.current[event.key];
      if (!handler) return;
      event.preventDefault();
      handler(event);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
}

export function Help({ onClose }) {
  const close = useRef(null);
  useEffect(() => { if (close.current) close.current.focus(); }, []);
  return html`<div class="overlay" data-test="help" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts"
      onClick=${onClose}>
    <div class="dialog" onClick=${(e) => e.stopPropagation()}>
      <header><h3>Keyboard shortcuts</h3>
        <button type="button" class="btn" ref=${close} onClick=${onClose}>Close</button></header>
      <table><tbody>${SHORTCUTS.map(([keys, what]) => html`<tr><th scope="row"><kbd>${keys}</kbd></th><td>${what}</td></tr>`)}</tbody></table>
      <p class="hint">Shortcuts are off while you type in a field.</p>
    </div>
  </div>`;
}
