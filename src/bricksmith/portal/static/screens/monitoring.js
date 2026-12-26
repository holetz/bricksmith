// The monitoring screens of the portal: the monitoring app's own pages (overview, detail with series, alerts, runs,
// marks, parameters and replay) over the API the portal mounts at /api/monitoring. Nothing here forks a page: the app's
// modules are imported from /static/app and its stylesheet, over the same design tokens, is scoped to one element. The
// pages draw their own breadcrumb and head, so both screens export `ownsHead`.
import { html, useState, useEffect, useMemo } from "/static/app/js/lib.js";
import { setApiBase, setPressOf } from "/static/app/js/api.js";
import { useResource } from "/static/app/js/ui.js";
import { SECTION_TITLES, pressOf } from "/static/js/kit.js";
import { Overview, entities } from "/static/app/js/overview.js";
import { Detail } from "/static/app/js/detail.js";
import { encoded } from "/static/app/js/address.js";

setApiBase("/api/monitoring");
setPressOf(pressOf);

const STYLE_ID = "monitoring-app-css";

// The app's stylesheet, scoped to .mon by the server and linked (a strict content security policy allows no inline style).
function loadStyle() {
  const existing = document.getElementById(STYLE_ID);
  if (existing && existing.dataset.loaded) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const link = existing || document.createElement("link");
    link.addEventListener("load", () => { link.dataset.loaded = "1"; resolve(); });
    link.addEventListener("error", () => reject(new Error("The monitoring stylesheet could not be loaded.")));
    if (!existing) {
      link.id = STYLE_ID;
      link.rel = "stylesheet";
      link.href = "/api/monitoring/app.css";
      document.head.appendChild(link);
    }
  });
}

function useTheme() {
  const read = () => document.documentElement.getAttribute("data-theme") || "light";
  const [theme, setTheme] = useState(read());
  useEffect(() => {
    const watch = new MutationObserver(() => setTheme(read()));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => watch.disconnect();
  }, []);
  return theme;
}

// The view segment is "<name>~<tab>"; a bare "<name>" opens the series tab, none the overview, "~alerts" its queue and
// "~domain:<domain>" the overview with the datasets of one domain.
const DOMAIN = "~domain:";
export function parseView(view) {
  if (!view) return null;
  if (view.startsWith(DOMAIN)) return { name: "", tab: "", domain: view.slice(DOMAIN.length).trim() };
  const cut = view.lastIndexOf("~");
  return cut < 0 ? { name: view, tab: "series" } : { name: view.slice(0, cut), tab: view.slice(cut + 1) || "series" };
}
const link = (panel, name, tab) => "#/" + [panel, encoded(name || "") + (tab ? "~" + tab : "")].filter(Boolean).join("/");

export function MonitoringScreen({ kind, panel, view, tick }) {
  const [styled, setStyled] = useState(false);
  const [failure, setFailure] = useState("");
  const [notice, setNotice] = useState({ kind: "", text: "" });
  const theme = useTheme();
  useEffect(() => { loadStyle().then(() => setStyled(true)).catch((error) => setFailure(error.message)); }, []);
  const overview = useResource("/api/overview", tick);
  const policy = useResource("/api/policy", 0, (r) => r.policy);
  const route = parseView(view);
  useEffect(() => { setNotice({ kind: "", text: "" }); }, [view]);

  const title = panel.title;
  const nav = {
    title, cli: panel.cli, crumbs: [{ text: SECTION_TITLES[panel.section] || panel.section }, { text: title }],
    href: (name, tab) => link(panel.id, name, name ? tab || "series" : tab),
  };
  const known = overview.data && route && route.name ? entities(overview.data.monitors).filter((r) => r.monitor === kind && r.name === route.name) : [];
  const mine = useMemo(() => ({ ...overview, data: overview.data && { monitors: { [kind]: overview.data.monitors[kind] || [] } } }),
    [overview.data, overview.loading, overview.error]);
  const onError = (text) => setNotice({ kind: "error", text: text || "" });
  const onInfo = (text) => setNotice({ kind: "info", text });
  if (failure) return html`<p class="state-view error" role="alert">${failure}</p>`;
  if (!styled) return html`<p class="state-view" role="status">Loading…</p>`;
  return html`<div class="mon" data-monitoring-root data-theme=${theme} data-test="monitoring" data-kind=${kind}>
    <p class=${notice.kind === "error" ? "banner" : "hint"} role=${notice.kind === "error" ? "alert" : "status"}
      data-test="notice">${notice.text}</p>
    ${route && route.name ? html`<${Detail} kind=${kind} name=${route.name} tab=${route.tab} tick=${tick} policy=${policy.data} policyError=${policy.data ? "" : policy.error}
        theme=${theme} onError=${onError} onInfo=${onInfo} onDecided=${overview.reload}
        nav=${nav} overview=${overview} rows=${known} key=${kind + "/" + route.name} />`
      : html`<${Overview} kind=${kind} resource=${mine} nav=${nav} tick=${tick} tab=${route ? route.tab : ""} domain=${route ? route.domain : ""} theme=${theme} policy=${policy.data}
          policyError=${policy.data ? "" : policy.error} onError=${onError} />`}
  </div>`;
}
