// The portal's shared kit: the vendored component base, the API client, the loading hook and the states library.
// Screens import from here only ("/static/js/kit.js"), so every screen looks and fails the same way. Data is written
// as text (escaped by Preact), never as markup; a state always carries its word, never colour alone.
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo,
} from "/static/vendor/htm-preact-standalone.module.js";

export { html, render, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo };

const sheets = new Map();

// Load one stylesheet once and resolve when it applies, so a screen never draws unstyled. A screen module awaits it at
// its top level: `await stylesheet("/static/screens/<id>.css")`. A sheet that fails to load never blocks the screen.
export function stylesheet(href) {
  if (!sheets.has(href)) {
    sheets.set(href, new Promise((resolve) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = href;
      link.addEventListener("load", resolve);
      link.addEventListener("error", resolve);
      document.head.appendChild(link);
    }));
  }
  return sheets.get(href);
}

export const STATES = ["ok", "unknown", "running", "attention", "critical"];
const SYMBOL = { ok: "✓", unknown: "?", running: "↻", attention: "!", critical: "✕" };

export class ApiError extends Error {
  constructor(message, status, offline = false) {
    super(message);
    this.status = status;
    this.offline = offline;
  }
}

// GET (or POST with a JSON body) one API path; a refusal throws its message, an unreachable server throws offline.
export async function api(path, { method = "GET", body } = {}) {
  let reply;
  try {
    reply = await fetch(path, {
      method,
      credentials: "same-origin",
      headers: body === undefined ? { accept: "application/json" } : { accept: "application/json", "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("The portal server cannot be reached.", 0, true);
  }
  const text = await reply.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!reply.ok) {
    const message = reply.status === 401 ? "The session ended: open the portal again through its link."
      : (data && data.error) || `The server answered ${reply.status}.`;
    throw new ApiError(message, reply.status);
  }
  return data;
}

// One resource: loads when `path` changes, reloads silently when `tick` moves and keeps its data on screen meanwhile.
export function useResource(path, tick) {
  const [state, setState] = useState({ data: null, error: null, loading: Boolean(path) });
  const seq = useRef(0);
  const load = useCallback(async (silent) => {
    if (!path) return;
    const mine = ++seq.current;
    if (!silent) setState({ data: null, error: null, loading: true });
    try {
      const data = await api(path);
      if (mine === seq.current) setState({ data, error: null, loading: false });
    } catch (error) {
      if (mine === seq.current) setState((old) => ({ data: silent ? old.data : null, error, loading: false }));
    }
  }, [path]);
  useEffect(() => { load(false); }, [path]);
  useEffect(() => { if (tick) load(true); }, [tick]);
  return { ...state, reload: () => load(true) };
}

// While the panel list holds a summary the server has not computed yet ("pending"), re-read it silently every
// `seconds`: a cold load fills in as the summaries land instead of waiting for the periodic refresh.
export function usePendingReload(resource, seconds = 2) {
  const waiting = Boolean(resource.data && (resource.data.panels || []).some((p) => p.summary && p.summary.pending));
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = setTimeout(resource.reload, seconds * 1000);
    return () => clearTimeout(timer);
  }, [resource.data, waiting]);
}

export function StateBadge({ state }) {
  const word = STATES.includes(state) ? state : "unknown";
  return html`<span class=${"state state-" + word} data-state=${word}>
    <span aria-hidden="true">${SYMBOL[word]}</span> ${word}</span>`;
}

export function Loading({ text = "Loading…" }) {
  return html`<div class="state-view loading" role="status" data-test="loading"><span class="spinner" aria-hidden="true"></span>${text}</div>`;
}

export function Empty({ text = "Nothing here yet." }) {
  return html`<div class="state-view empty" data-test="empty">${text}</div>`;
}

export function ErrorState({ error, retry }) {
  const text = typeof error === "string" ? error : (error && error.message) || "Something went wrong.";
  return html`<div class="state-view error" role="alert" data-test="error">
    <strong>Error</strong> ${text}
    ${retry ? html` <button type="button" class="btn" onClick=${retry}>Retry</button>` : null}</div>`;
}

export function Offline({ retry }) {
  return html`<div class="state-view offline" role="alert" data-test="offline">
    <strong>Offline</strong> The portal server cannot be reached; what is shown may be out of date.
    ${retry ? html` <button type="button" class="btn" onClick=${retry}>Retry</button>` : null}</div>`;
}

// Pick the state of a resource: loading, offline, error, empty, or the children (a function of the data).
export function ResourceView({ resource, isEmpty, empty, children }) {
  if (resource.loading && !resource.data) return html`<${Loading} />`;
  if (resource.error && !resource.data) {
    return resource.error.offline ? html`<${Offline} retry=${resource.reload} />`
      : html`<${ErrorState} error=${resource.error} retry=${resource.reload} />`;
  }
  if (resource.data === null || (isEmpty && isEmpty(resource.data))) return html`<${Empty} text=${empty} />`;
  return typeof children === "function" ? children(resource.data) : children;
}

// Where a screen's data comes from and the command that answers the same question; the shell adds it to every screen.
export function ScreenFooter({ panel }) {
  return html`<footer class="screen-footer" data-test="screen-footer">
    <span>Source: <strong data-test="source">${panel.source || "not declared"}</strong></span>
    ${panel.cli ? html`<span>CLI: <code data-test="cli">${panel.cli}</code></span>` : null}
  </footer>`;
}
