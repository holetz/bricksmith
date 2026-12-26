// The monitoring workspace page: Preact components over the JSON API, no build step. Data is written only as text
// (escaped by Preact), never as markup.
import { encoded } from "./address.js";
import { html, render, useState, useEffect, useRef } from "./lib.js";
import { useResource } from "./ui.js";
import { Overview, entities } from "./overview.js";
import { Detail } from "./detail.js";
import { localDateTime } from "./format.js";

const KINDS = { stability: "Stability", model: "Model monitoring" };

// The route lives in the hash: "#/" is the first monitor's overview, "#/<monitor>" another's, "#/<monitor>/~alerts" its queue and
// "#/<monitor>/<name>/<tab>" a detail.
const QUEUE = "~alerts";
// A part typed by hand may be no valid encoding ("%", half a character): it is kept as it stands.
const decoded = (part) => { try { return decodeURIComponent(part); } catch { return part; } };
function parse() {
  const [kind, name, tab] = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decoded);
  if (Object.hasOwn(KINDS, kind || "") && name === QUEUE) return { kind, name: "", tab: "alerts" };
  return Object.hasOwn(KINDS, kind || "") ? { kind, name: name || "", tab: name ? tab || "series" : "" } : { kind: "", name: "", tab: "" };
}
const link = (kind, name, tab) => "#/" + [kind, name, tab].filter(Boolean).map(encoded).join("/");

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
  useEffect(() => { setNotice({ kind: "", text: "" }); }, [route.kind, route.name, route.name ? "" : route.tab]);

  const onError = (text) => setNotice({ kind: "error", text: text || "" });
  const onInfo = (text) => setNotice({ kind: "info", text });
  const served = overview.data ? Object.keys(KINDS).filter((k) => k in overview.data.monitors) : Object.keys(KINDS);
  const kind = route.kind || served[0] || "stability";
  const nav = {
    title: KINDS[kind], crumbs: [{ text: "Monitoring" }, { text: KINDS[kind] }],
    href: (name, tab) => (name ? link(kind, name, tab) : tab === "alerts" ? link(kind, QUEUE) : kind === served[0] ? "#/" : link(kind)),
  };
  const known = overview.data && route.name ? entities(overview.data.monitors).filter((r) => r.monitor === kind && r.name === route.name) : [];
  const main = useRef(null);
  useEffect(() => { if (main.current) main.current.scrollTop = 0; }, [kind, route.name]);

  return html`
    <header class="app-header">
      <strong>Monitoring workspace</strong>
      <nav class="app-nav" aria-label="Monitors">${served.map((k) => html`<a href=${k === served[0] ? "#/" : link(k)}
        aria-current=${k === kind ? "page" : null}>${KINDS[k]}</a>`)}</nav>
      <span class="spacer"></span>
      <span class="fresh" data-test="freshness">${loaded ? html`Updated <time datetime=${loaded} title=${loaded}>${localDateTime(loaded)}</time>` : "Loading…"} · refreshes every ${seconds} s</span>
      <button type="button" class="bar-btn" onClick=${refresh}>Refresh</button>
      <button type="button" class="bar-btn" onClick=${toggle} aria-pressed=${theme === "dark"} data-test="theme">
        ${theme === "dark" ? "Light theme" : "Dark theme"}</button>
    </header>
    <main class="page" ref=${main}>
      <p class=${notice.kind === "error" ? "banner" : "hint"} role=${notice.kind === "error" ? "alert" : "status"} id="notice"
        data-test="notice">${notice.text}</p>
      ${route.name ? html`<${Detail} kind=${kind} name=${route.name} tab=${route.tab} tick=${tick} policy=${policy.data} policyError=${policy.data ? "" : policy.error}
          theme=${theme} onError=${onError} onInfo=${onInfo} onDecided=${overview.reload} nav=${nav} overview=${overview} rows=${known} key=${kind + "/" + route.name} />`
        : html`<${Overview} kind=${kind} resource=${overview} nav=${nav} tick=${tick} tab=${route.tab} theme=${theme} policy=${policy.data}
          policyError=${policy.data ? "" : policy.error} onError=${onError} key=${kind} />`}
    </main>`;
}

render(html`<${App} />`, document.getElementById("root"));
