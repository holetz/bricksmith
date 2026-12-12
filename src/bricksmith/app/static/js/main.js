// The monitoring workspace page: Preact components over the JSON API, no build step. Data is written only as text
// (escaped by Preact), never as markup.
import { html, render, useState, useEffect, useRef } from "./lib.js";
import { useResource } from "./ui.js";
import { Overview } from "./overview.js";
import { Detail } from "./detail.js";
import { localDateTime } from "./format.js";

const KINDS = ["stability", "model"];

// The route lives in the hash: "#/" is the overview, "#/<monitor>/<name>/<tab>" a detail.
function parse() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  return parts.length >= 2 && KINDS.includes(parts[0]) ? { kind: parts[0], name: parts[1], tab: parts[2] || "series" } : null;
}
const link = (kind, name, tab) => "#/" + [kind, name, tab].filter(Boolean).map(encodeURIComponent).join("/");

function useRoute() {
  const [route, setRoute] = useState(parse());
  useEffect(() => {
    const change = () => setRoute(parse());
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  return route;
}

function useTheme() {
  const stored = (() => { try { return localStorage.getItem("theme"); } catch { return null; } })();
  const [theme, setTheme] = useState(stored || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  useEffect(() => { document.documentElement.setAttribute("data-theme", theme); }, [theme]);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    try { localStorage.setItem("theme", next); } catch { /* a private window keeps the choice for the page only */ }
    setTheme(next);
  };
  return [theme, toggle];
}

// The periodic refresh: every `seconds` (the `?refresh=` of the URL, 60 by default), paused while the tab is hidden.
function useTick() {
  const [tick, setTick] = useState(0);
  const asked = Number(new URLSearchParams(location.search).get("refresh"));
  const seconds = asked > 0 ? asked : 60;
  useEffect(() => {
    const bump = () => { if (!document.hidden) setTick((n) => n + 1); };
    const timer = setInterval(bump, seconds * 1000);
    document.addEventListener("visibilitychange", bump);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", bump); };
  }, [seconds]);
  return [tick, () => setTick((n) => n + 1), seconds];
}

function App() {
  const route = useRoute();
  const [theme, toggle] = useTheme();
  const [tick, refresh, seconds] = useTick();
  const [notice, setNotice] = useState({ kind: "", text: "" });
  const [loaded, setLoaded] = useState("");
  const overview = useResource("/api/overview", tick);
  // The policy reloads with the page tick, and a failed read is retried once at once: a lost first read must not
  // leave the action bar unbounded until the page is reloaded.
  const policy = useResource("/api/policy", tick, (r) => r.policy);
  const retried = useRef(false);
  useEffect(() => {
    if (policy.data) retried.current = false;
    else if (policy.error && !retried.current) { retried.current = true; policy.reload(); }
  }, [policy.data, policy.error]);
  useEffect(() => { if (overview.data) setLoaded(new Date().toISOString()); }, [overview.data]);
  useEffect(() => { setNotice({ kind: "", text: "" }); }, [route && route.kind, route && route.name]);

  const onError = (text) => setNotice({ kind: "error", text: text || "" });
  const onInfo = (text) => setNotice({ kind: "info", text });
  const open = (row) => { location.hash = link(row.monitor, row.name); };

  return html`
    <header class="app-header">
      <h1>Monitoring workspace</h1><span class="scope">${route ? route.kind + " · " + route.name : "all monitors"}</span>
      <span class="spacer"></span>
      <span class="fresh" data-test="freshness">${loaded ? html`Updated <time datetime=${loaded} title=${loaded}>${localDateTime(loaded)}</time>` : "Loading…"}
        · refreshes every ${seconds} s</span>
      <button type="button" class="btn" onClick=${refresh}>Refresh</button>
      <button type="button" class="btn" onClick=${toggle} aria-pressed=${theme === "dark"} data-test="theme">
        ${theme === "dark" ? "Light theme" : "Dark theme"}</button>
    </header>
    <main class="page">
      <p class=${notice.kind === "error" ? "banner" : "hint"} role=${notice.kind === "error" ? "alert" : "status"} id="notice"
        data-test="notice">${notice.text}</p>
      ${overview.error && !overview.data ? html`<p class="banner" role="alert">${overview.error}</p>` : null}
      ${route ? html`<${Detail} kind=${route.kind} name=${route.name} tab=${route.tab} tick=${tick} policy=${policy.data} policyError=${policy.data ? "" : policy.error}
          theme=${theme} onError=${onError} onInfo=${onInfo} onDecided=${overview.reload} go=${(tab) => { location.hash = link(route.kind, route.name, tab); }}
          back=${() => { location.hash = "#/"; }} key=${route.kind + "/" + route.name} />`
        : html`<${Overview} resource=${overview} open=${open} />`}
    </main>`;
}

render(html`<${App} />`, document.getElementById("root"));
