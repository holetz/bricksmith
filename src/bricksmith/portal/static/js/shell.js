// The portal shell: side navigation by section, the top bar with the refresh state, the Ctrl+K palette, hash routes
// "#/<panel>/<view>", light and dark themes, and each panel's screen loaded from "/screens/<id>.js".
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useMemo,
  useResource, usePendingReload, StateBadge, Loading, Empty, ErrorState, Offline, ScreenFooter,
} from "./kit.js";
import { Assistant } from "./assistant.js";

const SECTION_TITLES = {
  overview: "Overview", work: "Work", engineering: "Engineering", data: "Data", ai: "AI", support: "Support",
};

function parse() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  return { panel: parts[0] || "", view: parts[1] || "" };
}
const link = (panel, view) => "#/" + [panel, view].filter(Boolean).map(encodeURIComponent).join("/");

function useRoute() {
  const [route, setRoute] = useState(parse());
  useEffect(() => {
    const change = () => setRoute((old) => {
      const now = parse();
      return now.panel === old.panel && now.view === old.view ? old : now;
    });
    window.addEventListener("hashchange", change);
    change(); // a hash changed between the first render and this effect fired no event we heard
    return () => window.removeEventListener("hashchange", change);
  }, []);
  return route;
}

function useTheme() {
  const stored = (() => { try { return localStorage.getItem("portal-theme"); } catch { return null; } })();
  const [theme, setTheme] = useState(stored || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  useEffect(() => { document.documentElement.setAttribute("data-theme", theme); }, [theme]);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    try { localStorage.setItem("portal-theme", next); } catch { /* a private window keeps it for the page only */ }
    setTheme(next);
  };
  return [theme, toggle];
}

// The periodic refresh, every `seconds`, paused while the tab is hidden.
function useTick(seconds) {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const bump = () => { if (!document.hidden) setTick((n) => n + 1); };
    const timer = setInterval(bump, seconds * 1000);
    document.addEventListener("visibilitychange", bump);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", bump); };
  }, [seconds]);
  return [tick, () => setTick((n) => n + 1)];
}

function useOnline() {
  const [online, setOnline] = useState(navigator.onLine);
  useEffect(() => {
    const on = () => setOnline(true);
    const off = () => setOnline(false);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => { window.removeEventListener("online", on); window.removeEventListener("offline", off); };
  }, []);
  return online;
}

function Nav({ panels, sections, current }) {
  const groups = sections.map((s) => [s, panels.filter((p) => p.section === s)]).filter(([, list]) => list.length);
  return html`<nav class="side" aria-label="Panels">
    ${groups.map(([section, list]) => html`<div class="nav-group" data-section=${section}>
      <h2>${SECTION_TITLES[section] || section}</h2>
      <ul>${list.map((p) => html`<li>
        <a href=${link(p.id)} aria-current=${p.id === current ? "page" : undefined} data-panel=${p.id}>
          <span class="nav-title">${p.title}</span>
          <${StateBadge} state=${p.summary.state} />
          ${p.summary.waiting ? html`<span class="count" role="img" aria-label=${p.summary.waiting + " waiting for a person"}
            title="waiting for a person">${p.summary.waiting}</span>` : null}
        </a></li>`)}</ul></div>`)}
  </nav>`;
}

function Palette({ panels, close }) {
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const input = useRef(null);
  // before paint: no keystroke is lost; on close the focus goes back to where it was
  useLayoutEffect(() => {
    const before = document.activeElement;
    if (input.current) input.current.focus();
    return () => { if (before && before.isConnected && typeof before.focus === "function") before.focus(); };
  }, []);
  const found = useMemo(() => {
    const q = query.trim().toLowerCase();
    return panels.filter((p) => !q || p.title.toLowerCase().includes(q) || p.id.includes(q) || p.section.includes(q));
  }, [query, panels]);
  const go = (p) => { if (p) { location.hash = link(p.id); close(); } };
  const keys = (event) => {
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "ArrowDown") { event.preventDefault(); setIndex((i) => Math.min(i + 1, found.length - 1)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setIndex((i) => Math.max(i - 1, 0)); }
    else if (event.key === "Enter") { event.preventDefault(); go(found[index]); }
    else if (event.key === "Tab") { event.preventDefault(); } // the input is the only stop: the dialog traps focus
  };
  return html`<div class="palette-backdrop" onClick=${(e) => { if (e.target === e.currentTarget) close(); }}>
    <div class="palette" role="dialog" aria-modal="true" aria-label="Go to a panel" data-test="palette">
      <input ref=${input} type="search" placeholder="Go to a panel…" aria-label="Go to a panel" value=${query}
        role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list"
        aria-activedescendant=${found[index] ? "palette-" + found[index].id : undefined}
        onInput=${(e) => { setQuery(e.target.value); setIndex(0); }} onKeyDown=${keys} />
      <ul role="listbox" id="palette-list" aria-label="Panels">
        ${found.length ? found.map((p, i) => html`<li role="option" id=${"palette-" + p.id} aria-selected=${i === index} data-panel=${p.id}
            class=${i === index ? "active" : ""} onClick=${() => go(p)} onMouseEnter=${() => setIndex(i)}>
            <span>${p.title}</span><span class="muted">${SECTION_TITLES[p.section] || p.section}</span>
            <${StateBadge} state=${p.summary.state} /></li>`)
          : html`<li class="muted" role="option" aria-disabled="true">No panel matches.</li>`}
      </ul>
    </div></div>`;
}

const modules = new Map();

function Screen({ panel, view, tick }) {
  const [loaded, setLoaded] = useState({ id: "", component: null, error: null });
  useEffect(() => {
    if (!panel.screen) return;
    let live = true;
    const load = modules.get(panel.id) || import(panel.screen);
    modules.set(panel.id, load);
    load.then((m) => { if (live) setLoaded({ id: panel.id, component: m.default, error: null }); })
      .catch((error) => { modules.delete(panel.id); if (live) setLoaded({ id: panel.id, component: null, error }); });
    return () => { live = false; };
  }, [panel.id]);
  const summary = panel.summary;
  let body;
  if (summary.state === "unknown" && summary.reason) {
    body = html`<div class="state-view unavailable" role="status" data-test="unavailable">
      <${StateBadge} state="unknown" /> Unavailable: ${summary.reason}</div>`;
  } else if (!panel.screen) {
    body = html`<${Empty} text="This panel has no screen." />`;
  } else if (loaded.id !== panel.id) {
    body = html`<${Loading} />`;
  } else if (loaded.error || typeof loaded.component !== "function") {
    body = html`<${ErrorState} error=${"The screen could not be loaded: " + (loaded.error ? loaded.error.message : "no default export")} />`;
  } else {
    const Component = loaded.component;
    body = html`<${Component} panel=${panel} view=${view} tick=${tick} />`;
  }
  return html`<article class="screen" data-test="screen" data-panel=${panel.id}>
    <header class="screen-head"><h1>${panel.title}</h1><${StateBadge} state=${summary.state} />
      ${summary.text ? html`<span class="muted" data-test="summary-text">${summary.text}</span>` : null}</header>
    ${body}
    <${ScreenFooter} panel=${panel} />
  </article>`;
}

// On a route change (not the first render) the focus moves to the main landmark and the new screen is announced.
function useRouteFocus(route, title, main) {
  const [message, setMessage] = useState("");
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    if (main.current) main.current.focus({ preventScroll: false });
    setMessage(title ? `Opened ${title}` : "");
  }, [route.panel, route.view]);
  return message;
}

function isTyping(target) {
  return target instanceof Element && (target.closest("input, textarea, select, [contenteditable=\"true\"]") !== null);
}

function App() {
  const route = useRoute();
  const mainRef = useRef(null);
  const [theme, toggle] = useTheme();
  const online = useOnline();
  const [seconds, setSeconds] = useState(60);
  const [tick, refresh] = useTick(seconds);
  const [palette, setPalette] = useState(false);
  const [assistant, setAssistant] = useState(false);
  const [updated, setUpdated] = useState("");
  const panels = useResource("/api/panels", tick);
  usePendingReload(panels);
  const data = panels.data;
  useEffect(() => {
    if (!data) return;
    setUpdated(new Date().toLocaleTimeString());
    if (data.refresh_seconds && data.refresh_seconds !== seconds) setSeconds(data.refresh_seconds);
    document.title = `${data.project} · Project portal`;
  }, [data]);
  useEffect(() => {
    const keys = (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setPalette((open) => !open); return; }
      if (event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target) || document.querySelector("[data-test=palette]")) return;
      if (event.key === "/") { event.preventDefault(); setPalette(true); }
      else if (event.key === "?") { event.preventDefault(); location.hash = "#/help"; }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);
  const list = data ? data.panels : [];
  const current = list.find((p) => p.id === route.panel) || list[0];
  const announced = useRouteFocus(route, current ? current.title : "", mainRef);
  const offline = !online || (panels.error && panels.error.offline);

  let main;
  if (!data) {
    main = panels.loading ? html`<${Loading} text="Loading the portal…" />`
      : offline ? html`<${Offline} retry=${panels.reload} />`
      : html`<${ErrorState} error=${panels.error} retry=${panels.reload} />`;
  } else if (!current) {
    main = html`<${Empty} text="No panel is enabled for this project." />`;
  } else if (route.panel && route.panel !== current.id) {
    main = html`<${ErrorState} error=${`No panel named "${route.panel}".`} />`;
  } else {
    main = html`<${Screen} panel=${current} view=${route.view} tick=${tick} key=${current.id} />`;
  }

  return html`
    <a class="skip-link" href="#main-content" data-test="skip-link"
      onClick=${(event) => { event.preventDefault(); if (mainRef.current) mainRef.current.focus(); }}>Skip to content</a>
    <div class="sr-only" role="status" aria-live="polite" data-test="announce">${announced}</div>
    <header class="top">
      <a class="brand" href="#/">${data ? data.project : "Project portal"}</a>
      <span class="spacer"></span>
      <span class="fresh" data-test="freshness" role="status">
        ${offline ? "Offline" : updated ? `Updated ${updated}` : "Loading…"} · refreshes every ${seconds} s</span>
      <button type="button" class="btn" onClick=${refresh} data-test="refresh">Refresh</button>
      <button type="button" class="btn" onClick=${() => setPalette(true)} data-test="open-palette"
        aria-keyshortcuts="Control+K Slash">Go to… <kbd>Ctrl K</kbd></button>
      <button type="button" class="btn" onClick=${() => setAssistant((open) => !open)} aria-pressed=${assistant}
        aria-controls="assistant-drawer" data-test="assistant-open">Assistant</button>
      <button type="button" class="btn" onClick=${toggle} aria-pressed=${theme === "dark"} data-test="theme">
        ${theme === "dark" ? "Light theme" : "Dark theme"}</button>
    </header>
    <div class="layout">
      ${data ? html`<${Nav} panels=${list} sections=${data.sections} current=${current && current.id} />` : null}
      <main class="content" id="main-content" tabindex="-1" ref=${mainRef}>
        ${data && offline ? html`<${Offline} retry=${panels.reload} />` : null}
        ${main}
      </main>
    </div>
    ${assistant && data ? html`<${Assistant} panel=${current} view=${route.view} close=${() => setAssistant(false)} />` : null}
    ${palette && data ? html`<${Palette} panels=${list} close=${() => setPalette(false)} />` : null}`;
}

const root = document.getElementById("root");
root.textContent = "";
render(html`<${App} />`, root);
