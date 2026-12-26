// The portal shell: the graphite frame (top bar with the search, notices, help and theme; side navigation with icons
// and collapsible groups), the Ctrl+K palette, hash routes "#/<panel>/<view>", light and dark themes, and each panel's
// screen loaded from "/screens/<id>.js" into the content panel, the only part of the page that scrolls.
import { whole } from "/static/app/js/address.js";
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useMemo, SECTION_TITLES, route as link, activeLink, ago, plural,
  useResource, usePendingReload, whatWaits, readInPart, isNotice, notKnown, heaviest, atLeast, askAgain, READ_AGAIN, PICKED, Icon, PageHead, Loading, Empty, ErrorState,
  Offline, StateView, StateBadge, ScreenFooter,
} from "./kit.js";
import { Assistant } from "./assistant.js";

// The group that opens the navigation without a title, and the one that stays at its foot.
const LEAD = "overview";
const FOOT = "support";

function stored(key) { try { return localStorage.getItem(key); } catch { return null; } }
function store(key, value) { try { localStorage.setItem(key, value); } catch { /* a private window keeps it for the page only */ } }

// A part typed by hand may be no valid encoding ("%", half a character): it is kept as it stands.
const decoded = (part) => { try { return decodeURIComponent(part); } catch { return part; } };

function parse() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decoded);
  return { panel: parts[0] || "", view: parts[1] || "" };
}

function useRoute() {
  const [route, setRoute] = useState(parse());
  useEffect(() => {
    const change = () => setRoute((old) => {
      const now = parse();
      return now.panel === old.panel && now.view === old.view ? old : now;
    });
    // a screen that picked something on itself wrote the address: the content stays where it is
    const picked = () => setRoute({ ...parse(), inPlace: true });
    window.addEventListener("hashchange", change);
    window.addEventListener(PICKED, picked);
    change(); // a hash changed between the first render and this effect fired no event we heard
    return () => {
      window.removeEventListener("hashchange", change);
      window.removeEventListener(PICKED, picked);
    };
  }, []);
  return route;
}

function useTheme() {
  const [theme, setTheme] = useState(stored("portal-theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  useLayoutEffect(() => { document.documentElement.setAttribute("data-theme", theme); }, [theme]);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    store("portal-theme", next);
    setTheme(next);
  };
  return [theme, toggle];
}

// The periodic refresh, every `seconds`, paused while the tab is hidden; and the refresh a person asks for, which every
// read of the screen passes on so the server reads the sources again.
function useTick(seconds) {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const bump = () => { if (!document.hidden) setTick((n) => n + 1); };
    const timer = setInterval(bump, seconds * 1000);
    document.addEventListener("visibilitychange", bump);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", bump); };
  }, [seconds]);
  const refresh = () => { askAgain(tick + 1); setTick(tick + 1); };
  useEffect(() => {
    window.addEventListener(READ_AGAIN, refresh);
    return () => window.removeEventListener(READ_AGAIN, refresh);
  }, [tick]);
  return [tick, refresh];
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

// ---- navigation ------------------------------------------------------------------------------------------------

// The state of the connection to the portal server and the age of the last read; pressing it reads again.
function Fresh({ at, offline, seconds, refresh }) {
  const [, beat] = useState(0);
  useEffect(() => { const timer = setInterval(() => beat((n) => n + 1), 10_000); return () => clearInterval(timer); }, []);
  return html`<button type="button" class="fresh" onClick=${refresh} data-test="refresh"
      title=${`Read again now; the portal reads every ${seconds} s`}>
    <span class=${"dot " + (offline ? "dot-critical" : "dot-ok")} aria-hidden="true"></span>
    <span role="status" data-test="freshness">${offline ? "Offline" : "Connected"}${at ? ` · read ${ago(at)}` : ""}</span></button>`;
}

function Nav({ data, current, view, open, status }) {
  const [closed, setClosed] = useState((stored("portal-nav-closed") || "").split(",").filter(Boolean));
  const toggle = (id) => {
    const next = closed.includes(id) ? closed.filter((c) => c !== id) : [...closed, id];
    store("portal-nav-closed", next.join(","));
    setClosed(next);
  };
  const lit = current ? activeLink(current, view).view : null;
  // no number where nothing was counted over what was not read: a floor of zero proves nothing
  const badge = (n, hot, floor) => {
    const words = n ? atLeast(n, floor) + " waiting for a person" : "how many wait for a person is not known";
    return html`<span class=${"count" + (hot && n ? " count-hot" : "")} role="img" aria-label=${words}
      title=${n ? "waiting for a person" : words}>${n ? n + (floor ? "+" : "") : "?"}</span>`;
  };
  const entry = (panel, item, first) => {
    const { summary } = panel;
    if (item.create) {
      return data.read_only || summary.reason ? null : html`<li key=${panel.id + "/" + item.view}><a class="nav-new" href=${link(panel.id, item.view)}
        data-test="nav-new"><${Icon} name=${item.icon} width=${2.4} />${item.title}</a></li>`;
    }
    const here = current && current.id === panel.id && item.view === lit;
    return html`<li key=${panel.id + "/" + item.view}><a href=${link(panel.id, item.view)} data-panel=${panel.id} data-view=${item.view}
        aria-current=${here ? "page" : undefined} title=${summary.reason ? "Unavailable: " + summary.reason : undefined}>
      <${Icon} name=${item.icon || panel.icon} /><span class="nav-title">${item.title}</span>
      ${first ? html`<span class="sr-only" data-state=${summary.state}>${summary.state}</span>` : null}
      ${first && (summary.waiting || notKnown(summary)) ? badge(summary.waiting, summary.state === "attention" || summary.state === "critical", summary.partial) : null}</a></li>`;
  };
  const group = (id) => {
    const panels = data.panels.filter((p) => p.section === id);
    if (!panels.length) return null;
    const unfolded = id === LEAD || !closed.includes(id) || panels.includes(current);
    const sum = panels.reduce((n, p) => n + p.summary.waiting, 0);
    const gap = panels.some((p) => notKnown(p.summary));
    const title = SECTION_TITLES[id] || id;
    return html`<div class="nav-group" data-section=${id} key=${id}>
      ${id === LEAD ? html`<h2 class="sr-only">${title}</h2>` : html`<h2><button type="button" class="nav-label" aria-expanded=${unfolded}
        onClick=${() => toggle(id)}><span>${title}</span><span class="nav-fold">${!unfolded && (sum || gap) ? badge(sum, false, panels.some((p) => p.summary.partial || p.summary.unread)) : null}
        <${Icon} name="chevron" size=${12} width=${2.4} /></span></button></h2>`}
      ${unfolded ? html`<ul>${panels.flatMap((p) => {
        const main = p.links.find((l) => !l.create);
        return p.links.map((l) => entry(p, l, l === main));
      })}</ul>` : null}</div>`;
  };
  const { profile, warehouse, profile_state: state } = data.connection;
  // a profile this machine does not have is told by its state: the text of it may be anything
  const asked = { wrong: "wrong setting", unread: "not checked" }[state] || "not set";
  return html`<nav class="side" id="portal-nav" data-open=${open} aria-label="Panels">
    <div class="nav-scroll">
      ${data.sections.filter((id) => id !== FOOT).map(group)}
      <div class="spacer"></div>
      ${group(FOOT)}
    </div>
    <div class="nav-foot" data-test="connection">
      <div><span>CLI profile</span><strong title=${profile || undefined}>${profile || asked}</strong></div>
      <div><span>Warehouse</span><strong title=${warehouse || undefined}>${warehouse || "not set"}</strong></div>
      ${data.read_only ? html`<div><span>Writes</span><strong>read-only</strong></div>` : null}
      ${status}
    </div>
  </nav>`;
}

// ---- top bar ---------------------------------------------------------------------------------------------------

// The project's mark and name (`[portal.brand]`). The logo is a picture beside the name, so it needs no text of its own.
function Brand({ brand }) {
  const name = brand ? brand.name : "Project portal";
  return html`<a class="brand" href="#/" title=${brand ? name : undefined}>
    ${brand && brand.logo ? html`<img class="brand-logo" src=${brand.logo} alt="" data-test="brand-logo" />
      <span class="brand-rule" aria-hidden="true"></span>` : null}
    <span class="brand-name">${name}</span></a>`;
}

const DOT = { critical: "dot-critical", attention: "dot-accent", running: "dot-accent", ok: "dot-ok" };

// An open menu of the top bar closes on a press outside it and on Escape, which gives the focus back to its button.
function useDismiss(open, setOpen) {
  const box = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => { if (box.current && !box.current.contains(event.target)) setOpen(false); };
    const keys = (event) => { if (event.key === "Escape") { setOpen(false); box.current.querySelector("button").focus(); } };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", keys);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", keys); };
  }, [open]);
  return box;
}

function NoticesMenu({ inbox, waits, close }) {
  const { unread, cut, partial } = waits;
  const items = inbox.data ? inbox.data.items : [];
  const waiting = items.filter((i) => !isNotice(i));
  // every notice keeps its row, however many items wait
  const rows = [...waiting.slice(0, 6), ...items.filter(isNotice)];
  return html`<div class="top-menu" data-test="notices-menu"><strong class="menu-title">Notices</strong>
    ${!inbox.data ? html`<p role="status">${inbox.error ? inbox.error.message : "Reading what waits…"}</p>`
      : items.length ? rows.map((i) => html`<a href=${i.href || link(i.panel)} onClick=${close} key=${i.panel + "/" + i.id}>
        <span class=${"dot " + (DOT[i.state] || "")} aria-hidden="true"></span>
        <span class="menu-text"><strong>${i.title}</strong><span>${isNotice(i) ? "not read" : i.kind ? i.kind.replaceAll("-", " ") : i.state}</span></span>
        <span class="menu-age">${ago(i.since)}</span></a>`) : partial ? null : html`<p>Nothing waits for you.</p>`}
    ${inbox.data && inbox.error ? html`<p role="status">The last read failed, so this list may be out of date.</p>` : null}
    ${unread.map((u) => html`<p key=${u.panel} data-test="notices-unread"><strong>${u.title}</strong> could not be read: ${u.reason}</p>`)}
    ${cut.length ? html`<p>${readInPart(cut)}</p>` : null}
    ${items.length ? html`<a class="menu-all" href="#/" onClick=${close}>${partial ? "See everything that was read" : "See everything that waits"}${waiting.length ? ` (${waiting.length})` : ""}</a>` : null}</div>`;
}

// Home only merges the other panels, so its state is the heaviest of theirs. It is not known while a panel has not
// answered or none of the project is set up, and it is never `ok` over what was not wholly read.
function honest(data, waits, inbox) {
  if (!data) return data;
  const others = data.panels.filter((p) => p.id !== "home");
  const rated = others.filter((p) => !p.summary.unset);
  let state = heaviest(rated.map((p) => p.summary.state));
  const whole = !waits.partial && !(inbox && !inbox.data) && !others.some((p) => p.summary.unread);
  const unanswered = others.some((p) => p.summary.pending) || !rated.some((p) => !p.of_portal);
  if (unanswered || (state === "ok" && !whole)) state = "unknown";
  return { ...data, panels: data.panels.map((p) => (p.id === "home" ? { ...p, summary: { ...p.summary, state } } : p)) };
}

// What waits, read while somebody looks at it (`wanted`: Home or the open menu). Elsewhere nobody asks the platform for
// it, unless the last answer named something the summaries do not know: then it is read until that is answered.
function useInbox(wanted, panels, tick) {
  const [held, setHeld] = useState(false);
  const live = wanted || held;
  const inbox = useResource(live ? "/api/inbox" : "", tick);
  const known = (id) => panels.some((p) => p.id === id && p.summary.unread);
  const gap = Boolean(inbox.error || (inbox.data && inbox.data.unread.some((u) => !known(u.panel))));
  useEffect(() => { if (!inbox.loading) setHeld(gap); }, [gap, inbox.loading]);
  return live ? inbox : null;
}

// The items are read when the menu opens; until then the bell knows what the panels' summaries say.
function Notices({ inbox, waits, open, setOpen }) {
  const { words, count } = waits;
  const box = useDismiss(open, setOpen);
  const press = () => {
    if (!open && inbox) inbox.reload(); // it is read already: show the newest
    setOpen(!open);
  };
  return html`<div class="notices" ref=${box}>
    <button type="button" class="top-btn" aria-expanded=${open} onClick=${press} data-test="notices"
      aria-label=${"Notices: " + words}>
      <${Icon} name="bell" size=${18} />${count ? html`<span class="top-count">${count}</span>` : null}</button>
    ${open && inbox ? html`<${NoticesMenu} inbox=${inbox} waits=${waits} close=${() => setOpen(false)} />` : null}</div>`;
}

// ---- account ---------------------------------------------------------------------------------------------------

// The first letter of the first and of the last word of the name, or of the login before its "@"; "" when neither has a
// letter or a digit.
function initials(name, login) {
  const words = (name || login.split("@")[0]).split(/[\s._-]+/).map((w) => w.match(/[\p{L}\p{N}]/u)).filter(Boolean)
    .map((found) => found[0]);
  return [words[0], words.length > 1 ? words[words.length - 1] : ""].join("").toUpperCase();
}

// Who is signed in, the CLI profile and how the portal reads. The login is shown here alone, to the person it names.
function Account() {
  const [open, setOpen] = useState(false);
  const box = useDismiss(open, setOpen);
  const found = useResource("/api/account", 0);
  const data = found.data;
  const name = data ? data.name.trim() : "";
  const who = data ? name || data.login.trim() || "Name not known" : "";
  const letters = data ? initials(name, data.login) : "";
  const profile = data && data.profile;
  const press = () => { if (!open && found.error) found.reload(); setOpen(!open); };
  return html`<div class="account" ref=${box}>
    <button type="button" class="account-btn" aria-expanded=${open} onClick=${press} data-test="account" title="Your account"
      aria-label=${who ? "Account of " + who : "Account"}>${letters || html`<${Icon} name="user" size=${16} width=${2} />`}</button>
    ${open ? html`<div class="top-menu account-menu" data-test="account-menu">
      ${data ? html`<strong class="menu-title" data-test="account-name"><bdi>${who}</bdi></strong>
        <dl><dt>CLI profile</dt><dd data-test="account-profile">${profile.state === "set" ? html`<bdi>${profile.name}</bdi>`
          : profile.state === "wrong" ? "A wrong setting: check [portal] profile"
          : profile.state === "unread" ? "Not checked: the Databricks configuration file could not be read" : "Not set"}</dd>
        <dt>Portal reads</dt><dd data-test="account-reads">${data.on_behalf_of
          ? "On your behalf where a screen supports it; other screens use the portal's own identity" : "With its own identity"}</dd></dl>`
        : html`<p role="status">${found.error ? "Your account could not be read." : "Reading your account…"}</p>`}
    </div>` : null}</div>`;
}

// ---- palette ---------------------------------------------------------------------------------------------------

// How many results one kind shows; the line under the list says how many more there are.
const PER_KIND = 8;

// The kinds /api/find answers, by the words for them and where one of their results opens.
const KINDS = {
  specs: {
    title: "Open specs", noun: "open specs", href: (i) => link("tasks", "spec:" + i.id), side: (i) => "#" + i.id,
    also: (i, q) => q === String(i.id) || q === "#" + i.id,
  },
  jobs: { title: "Jobs", noun: "jobs", href: (i) => i.href, side: () => "" },
  datasets: {
    title: "Monitored datasets", noun: "datasets", side: (i) => i.note,
    // a name with half a character in it has no address: its stand-in keeps the link from failing
    href: (i) => (i.name ? link("stability", whole(i.name) + "~series") : link("stability")),
  },
};

// Names are compared as they are read: without the spaces around them, one space where there are more, in either case.
const words = (text) => String(text).normalize("NFC").replace(/\s+/g, " ").trim().toLowerCase();

// What the line under the list says of one kind that was not read whole, or "".
function notRead(kind) {
  const { noun } = KINDS[kind.kind];
  const Noun = noun[0].toUpperCase() + noun.slice(1);
  if (kind.read === "no") return `${Noun} were not read yet.`;
  if (kind.read === "failed") return `${Noun} could not be read.`;
  if (kind.read === "unset") return `${Noun} are not set up in this project.`;
  if (kind.read === "wrong") return `${Noun} were not read: a setting is wrong.`;
  return [kind.behind ? `The last read of ${noun} failed, so they may be out of date.` : "",
    kind.cap ? `Only the first ${kind.cap} ${noun} were read.` : ""].filter(Boolean).join(" ");
}

function Palette({ panels, readOnly, read, close }) {
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const input = useRef(null);
  const box = useRef(null);
  // What the server keeps of the specs, jobs and datasets: asked when the palette opens and when the panel list moved,
  // never for a keystroke. Typing filters what arrived.
  const kept = useResource("/api/find", 0);
  const seen = useRef(read);
  useEffect(() => { if (seen.current !== read) { seen.current = read; kept.reload(); } }, [read]);
  // before paint: no keystroke is lost; on close the focus goes back to where it was
  useLayoutEffect(() => {
    const before = document.activeElement;
    if (input.current) input.current.focus();
    return () => { if (before && before.isConnected && typeof before.focus === "function") before.focus(); };
  }, []);
  const q = words(query);
  const kinds = kept.data ? kept.data.kinds.filter((k) => KINDS[k.kind]) : [];
  const screens = useMemo(() => panels.flatMap((p) => p.links.filter((l) => !(l.create && (readOnly || p.summary.reason))).map((l) => ({
    panel: p.id, title: l.title, text: l.view ? "" : p.summary.reason || p.summary.text, side: SECTION_TITLES[p.section] || p.section,
    href: link(p.id, l.view), words: words(`${l.title} ${SECTION_TITLES[p.section] || p.section} ${p.title} ${p.id} ${p.section}`),
  }))), [panels, readOnly]);
  const groups = [{ kind: "screens", title: "Screens", matches: screens.filter((e) => !q || e.words.includes(q)), cap: 0 }];
  if (q) {
    for (const k of kinds.filter((k) => k.read === "yes")) {
      const about = KINDS[k.kind];
      groups.push({
        kind: k.kind, title: about.title, noun: about.noun, cap: k.cap,
        matches: k.items.filter((i) => words(i.name).includes(q) || Boolean(about.also && about.also(i, q))).map((i) => ({
          panel: k.panel, title: i.name.trim() || "(no name)", text: "", side: about.side(i), href: about.href(i),
        })),
      });
    }
  }
  // the screens with nothing typed are the whole of the navigation, never cut
  const shown = groups.map((g) => ({ ...g, shown: q ? g.matches.slice(0, PER_KIND) : g.matches })).filter((g) => g.shown.length);
  const found = shown.flatMap((g) => g.shown);
  const at = Math.min(index, found.length - 1);
  useEffect(() => {
    const active = document.getElementById("palette-" + at);
    if (active) active.scrollIntoView({ block: "nearest" });
  }, [at]);
  const more = shown.filter((g) => g.matches.length > g.shown.length);
  const unread = kinds.map((k) => ({ ...k, note: notRead(k) })).filter((k) => k.note);
  const whole = Boolean(kept.data) && !kept.error && !unread.length;
  const go = (entry) => { if (entry) { location.hash = entry.href; close(); } };
  // Tab goes round the field and the links under the list: the dialog traps focus.
  const tab = (event) => {
    const stops = [input.current, ...box.current.querySelectorAll("a[href]")];
    const next = stops[(stops.indexOf(document.activeElement) + (event.shiftKey ? -1 : 1) + stops.length) % stops.length];
    event.preventDefault();
    next.focus();
  };
  const keys = (event) => {
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "Tab") tab(event);
    else if (event.target !== input.current) return;
    else if (event.key === "ArrowDown") { event.preventDefault(); setIndex(Math.max(Math.min(at + 1, found.length - 1), 0)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setIndex(Math.max(at - 1, 0)); }
    else if (event.key === "Enter") { event.preventDefault(); go(found[at]); }
  };
  let n = -1;
  const option = (e) => {
    n += 1;
    const i = n;
    return html`<li role="option" id=${"palette-" + i} aria-selected=${i === at} data-panel=${e.panel} key=${e.href + i}
        class=${i === at ? "active" : ""} onClick=${() => go(e)} onMouseEnter=${() => setIndex(i)}>
      <span class="menu-text"><strong><bdi>${e.title}</bdi></strong>${e.text ? html`<span>${e.text}</span>` : null}</span>
      <span class="menu-age"><bdi>${e.side}</bdi></span></li>`;
  };
  return html`<div class="palette-backdrop" onClick=${(e) => { if (e.target === e.currentTarget) close(); }}>
    <div class="palette" role="dialog" aria-modal="true" aria-label="Search" data-test="palette" ref=${box} onKeyDown=${keys}>
      <input ref=${input} type="search" placeholder="Search screens, specs, jobs and datasets…" aria-label="Search" value=${query}
        role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list"
        aria-activedescendant=${found[at] ? "palette-" + at : undefined}
        onInput=${(e) => { setQuery(e.target.value); setIndex(0); }} />
      <div class="palette-list" role="listbox" id="palette-list" aria-label="Results">
        ${shown.map((g) => html`<div role="group" aria-label=${g.title} data-kind=${g.kind} key=${g.kind}>
          <div class="palette-head" aria-hidden="true">${g.title}</div><ul role="presentation">${g.shown.map(option)}</ul></div>`)}
        ${found.length ? null : html`<ul role="presentation"><li class="none" role="option" aria-disabled="true">${
          whole ? "Nothing matches." : "Nothing matches in what was searched."}</li></ul>`}
      </div>
      <div class="palette-notes" role="status">
        ${more.map((g) => html`<p key=${"more-" + g.kind} data-test="palette-more">${g.cap ? "At least " : ""}${g.matches.length} ${g.noun || "screens"} match; the first ${g.shown.length} are shown.</p>`)}
        ${unread.map((k) => html`<p key=${k.kind} data-test="palette-note" data-kind=${k.kind}>${k.note}${" "}
          <a href=${link(k.panel)} onClick=${close}>Open ${k.title}</a></p>`)}
        ${kept.data ? null : html`<p data-test="palette-pending">${kept.error
          ? "Specs, jobs and datasets could not be searched." : "Looking up specs, jobs and datasets…"}</p>`}
        ${kept.data && kept.error ? html`<p data-test="palette-behind">The last search read failed, so results may be out of date.</p>` : null}
      </div>
    </div></div>`;
}

// ---- screen ----------------------------------------------------------------------------------------------------

const modules = new Map();

function Screen({ panel, view, tick, inbox, waits }) {
  const [loaded, setLoaded] = useState({ id: "", component: null, ownsHead: false, error: null });
  useEffect(() => {
    if (!panel.screen) return;
    let live = true;
    const load = modules.get(panel.id) || import(panel.screen);
    modules.set(panel.id, load);
    load.then((m) => { if (live) setLoaded({ id: panel.id, component: m.default, ownsHead: Boolean(m.ownsHead), error: null }); })
      .catch((error) => { modules.delete(panel.id); if (live) setLoaded({ id: panel.id, component: null, error }); });
    return () => { live = false; };
  }, [panel.id]);
  const summary = panel.summary;
  let body;
  let head = true;
  if (summary.state === "unknown" && summary.reason) {
    body = html`<${StateView} tone="unavailable" role="status" data-test="unavailable" kicker=${html`<${StateBadge} state="unknown" />`}
      title=${panel.title + " is unavailable"} text=${"Unavailable: " + summary.reason} />`;
  } else if (!panel.screen) {
    body = html`<${Empty} text="This panel has no screen." />`;
  } else if (loaded.id !== panel.id) {
    body = html`<${Loading} />`;
  } else if (loaded.error || typeof loaded.component !== "function") {
    body = html`<${ErrorState} error=${"The screen could not be loaded: " + (loaded.error ? loaded.error.message : "no default export")} />`;
  } else {
    const Component = loaded.component;
    head = !loaded.ownsHead;
    body = html`<${Component} panel=${panel} view=${view} tick=${tick} inbox=${inbox} waits=${waits} />`;
  }
  return html`<article class="screen" data-test="screen" data-panel=${panel.id}>
    ${head ? html`<${PageHead} panel=${panel} view=${view} />` : null}
    ${body}
    <${ScreenFooter} panel=${panel} />
  </article>`;
}

// On a route change (not the first render) the content returns to its top, the focus moves to the main landmark and the
// new screen is announced.
function useRouteFocus(route, title, main) {
  const [message, setMessage] = useState("");
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    if (route.inPlace) return;
    if (main.current) { main.current.scrollTop = 0; main.current.focus({ preventScroll: true }); }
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
  const [menu, setMenu] = useState(false);
  const [updated, setUpdated] = useState(0);
  const panels = useResource("/api/panels", tick);
  usePendingReload(panels);
  const [notices, setNotices] = useState(false);
  const summed = panels.data ? panels.data.panels : [];
  const shown = summed.find((p) => p.id === route.panel) || summed[0];
  const inbox = useInbox(notices || Boolean(shown && shown.id === "home"), summed, tick);
  const waits = whatWaits(summed, inbox, panels.error ? "the last read failed" : panels.data ? "" : "not read yet");
  const data = honest(panels.data, waits, inbox);
  useEffect(() => {
    if (!data) return;
    setUpdated(Date.now());
    if (data.refresh_seconds && data.refresh_seconds !== seconds) setSeconds(data.refresh_seconds);
    document.title = `${data.brand.name} · Project portal`;
  }, [panels.data]);
  useEffect(() => {
    const keys = (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setPalette((open) => !open); return; }
      if (event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target) || document.querySelector("[aria-modal=true]")) return;
      if (event.key === "/") { event.preventDefault(); setPalette(true); }
      else if (event.key === "?") { event.preventDefault(); location.hash = "#/help"; }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);
  const list = data ? data.panels : [];
  const current = list.find((p) => p.id === route.panel) || list[0];
  const announced = useRouteFocus(route, current ? activeLink(current, route.view).title : "", mainRef);
  useEffect(() => { setMenu(false); }, [route.panel, route.view]);
  const offline = !online || (panels.error && panels.error.offline);

  let main;
  const alone = (body) => html`<div class="alone">${body}</div>`;
  if (!data) {
    main = alone(panels.loading ? html`<${Loading} text="Loading the portal…" />`
      : offline ? html`<${Offline} retry=${panels.again} />`
      : html`<${ErrorState} error=${panels.error} retry=${panels.again} />`);
  } else if (!current) {
    main = alone(html`<${Empty} text="No panel is enabled for this project." />`);
  } else if (route.panel && route.panel !== current.id) {
    main = alone(html`<${ErrorState} error=${`No panel named "${route.panel}".`} />`);
  } else {
    main = html`<${Screen} panel=${current} view=${route.view} tick=${tick} inbox=${inbox} waits=${waits} key=${current.id} />`;
  }

  return html`
    <a class="skip-link" href="#main-content" data-test="skip-link"
      onClick=${(event) => { event.preventDefault(); if (mainRef.current) mainRef.current.focus(); }}>Skip to content</a>
    <div class="sr-only" role="status" aria-live="polite" data-test="announce">${announced}</div>
    <header class="top">
      <button type="button" class="top-btn nav-toggle" aria-expanded=${menu} aria-controls="portal-nav" aria-label="Navigation"
        onClick=${() => setMenu(!menu)}><${Icon} name="menu" size=${18} /></button>
      <${Brand} brand=${data ? data.brand : null} />
      <div class="top-search"><button type="button" class="top-field" onClick=${() => setPalette(true)} data-test="open-palette"
        aria-keyshortcuts="Control+K Slash"><${Icon} name="search" size=${15} width=${2} /><span>Search screens, specs, jobs and datasets…</span><kbd>CTRL + K</kbd></button></div>
      <${Notices} inbox=${inbox} waits=${waits} open=${notices} setOpen=${setNotices} />
      ${list.some((p) => p.id === "help") ? html`<a class="top-btn" href="#/help" aria-label="Help" title="Help and shortcuts"><${Icon} name="help" size=${18} /></a>` : null}
      <button type="button" class="top-btn" onClick=${toggle} data-test="theme" title=${theme === "dark" ? "Light theme" : "Dark theme"}
        aria-label=${theme === "dark" ? "Use the light theme" : "Use the dark theme"}><${Icon} name=${theme === "dark" ? "sun" : "moon"} size=${18} /></button>
      <${Account} />
    </header>
    <div class="layout">
      ${data ? html`<${Nav} data=${data} current=${current} view=${route.view} open=${menu}
        status=${html`<${Fresh} at=${updated} offline=${offline} seconds=${seconds} refresh=${refresh} />`} />` : html`<div class="side"></div>`}
      <main class="content" id="main-content" tabindex="-1" ref=${mainRef}>
        ${data && offline ? html`<div class="alone"><${Offline} retry=${refresh} /></div>` : null}
        ${main}
      </main>
    </div>
    ${data ? html`<button type="button" class="assistant-fab" onClick=${() => setAssistant((open) => !open)} aria-expanded=${assistant}
      aria-controls="assistant-drawer" data-test="assistant-open" aria-label=${assistant ? "Close the assistant" : "Open the assistant"}
      title="Assistant: ask about this screen"><${Icon} name=${assistant ? "chevron" : "chat"} size=${24} width=${2} /></button>` : null}
    ${assistant && data ? html`<${Assistant} panel=${current} view=${route.view} close=${() => setAssistant(false)} />` : null}
    ${palette && data ? html`<${Palette} panels=${list} readOnly=${data.read_only} read=${panels.data} close=${() => setPalette(false)} />` : null}`;
}

const root = document.getElementById("root");
root.textContent = "";
render(html`<${App} />`, root);
