// The "home" screen: a greeting with what waits, the key figures of the panels with something to say, "My queue" (the
// merge of every panel's inbox, one primary action per row), what started and ended today, the latest failures, the health
// of each domain and the next runs. The last blocks show the answers the panels gave last and start no read of a source.
// Data is text, never markup.
import {
  html, useResource, usePendingReload, useEffect, useState, ResourceView, Breadcrumb, Card, Split, KpiRow, Kpi, StateBadge, Tag,
  Segmented, Select, Table, Empty, Loading, Behind, Unread, api, readAgain, readInPart, isNotice, ago, atLeast, plural, route, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/home.css");

export const ownsHead = true;

const ROLES = ["viewer", "operator", "approver"];
const FAILURE_KINDS = ["failed-run", "stuck-task"];
const FIGURES = 5;
const FAILURES = 6;
const EVENTS = 8;
const DOMAINS = 8;
// The order of "something to say": the heaviest state first, then what waits, then the navigation order. What nobody could
// read comes before what is well.
const RANK = { critical: 0, attention: 1, running: 2, unknown: 3, ok: 4 };
const TONES = { critical: "critical", attention: "attention" };

const when = (iso) => (iso ? iso.replace("T", " ").replace("+00:00", " UTC") : "");
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// The time for an item of today, else its day; an item without a moment shows nothing.
function moment(iso) {
  if (!iso) return "";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const today = at.toDateString() === new Date().toDateString();
  return today && iso.includes("T") ? at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
    : at.toLocaleDateString("en-GB", { day: "2-digit", month: "short", timeZone: iso.includes("T") ? undefined : "UTC" });
}

// How many items wait, from a read of everything (`partial` false) or of a part: a part never says that nothing waits.
function line({ waiting, partial }) {
  if (!waiting) return partial ? " · what waits for you could not be read in full" : " · nothing waits for you";
  return ` · ${atLeast(waiting, partial)} ${waiting === 1 ? "item waits" : "items wait"} for you`;
}

function Head({ person, waits, role, onRole }) {
  const now = new Date();
  const hour = now.getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const day = now.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  return html`<${Breadcrumb} items=${[{ text: "Home" }]} />
    <header class="page-head">
      <div class="page-title"><h1 data-test="greeting">${person ? `${greeting}, ${person}` : greeting}</h1><p data-test="greeting-line">${day}${waits ? line(waits) : ""}</p></div>
      <${Segmented} label="Filter the queue by role" data-test="filter-role" value=${role} onPick=${onRole}
        options=${[["", "Any role"], ...ROLES.map((r) => [r, capital(r)])]} />
    </header>`;
}

// The panels with no figure of their own, counted by state, each a link to its screen.
function Others({ panels }) {
  if (!panels.length) return null;
  const states = Object.keys(RANK).map((state) => [state, panels.filter((p) => p.summary.state === state)]).filter(([, found]) => found.length);
  return html`<div class="others" data-test="others"><strong>${plural(panels.length, "more panel")}</strong>
    ${states.map(([state, found]) => html`<span key=${state} data-others=${state}>${found.length} <${StateBadge} state=${state} /> ${found.map((p, i) => html`${i ? ", " : ""}<a
      href=${route(p.id)}>${p.title}${p.summary.waiting ? ` (${atLeast(p.summary.waiting, p.summary.partial)} waiting)` : ""}</a>`)}</span>`)}</div>`;
}

function Figures({ panels }) {
  const ranked = panels.map((p, at) => [p, at])
    .sort(([a, i], [b, j]) => RANK[a.summary.state] - RANK[b.summary.state] || b.summary.waiting - a.summary.waiting || i - j)
    .map(([p]) => p);
  const shown = ranked.slice(0, FIGURES);
  if (!shown.length) return null;
  return html`<section aria-labelledby="figures-title"><h2 id="figures-title" class="sr-only">Key figures</h2>
    <${KpiRow} data-test="cards">${shown.map((p) => {
      const { state, waiting, partial, reason, text, source } = p.summary;
      return html`<${Kpi} key=${p.id} data-card=${p.id} href=${"#/" + encodeURIComponent(p.id)} label=${p.title}
        value=${waiting ? html`<span data-test="waiting">${atLeast(waiting, partial)}</span>` : html`<${StateBadge} state=${state} />`}
        unit=${waiting ? html`waiting <${StateBadge} state=${state} />` : null} tone=${TONES[state]}
        text=${reason ? "Unavailable: " + reason : text} source=${source || p.source || "not declared"} />`;
    })}<//><${Others} panels=${ranked.slice(FIGURES)} /></section>`;
}

function Item({ item, titles, readOnly, done }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const action = item.action && item.action.write ? item.action : null;
  const href = item.href || "#/" + item.panel;
  const run = async () => {
    setBusy(true);
    setError("");
    try {
      await api(`/api/panels/${encodeURIComponent(item.panel)}/${encodeURIComponent(action.write)}`, { method: "POST", body: action.body || {} });
      done();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const context = [titles[item.panel] || item.panel, item.state, item.role && item.role !== "viewer" ? "needs " + item.role : ""];
  return html`<li data-item=${item.id} data-panel-of=${item.panel}>
    <${Tag} kind tone=${TONES[item.state] || "neutral"}>${isNotice(item) ? "Not read" : capital((item.kind || item.state).replaceAll("-", " "))}<//>
    <div class="row-text"><a class="title" href=${href}>${item.title}</a>
      <span class="context">${context.filter(Boolean).join(" · ")}</span></div>
    <span class="age" title=${when(item.since)}>${ago(item.since)}</span>
    ${action ? html`<button type="button" class="btn btn-small act" data-test="item-action" disabled=${busy || readOnly}
        title=${readOnly ? "The portal is read-only." : ""} onClick=${run}>${action.label || action.write}</button>`
      : html`<a class="btn btn-small act" data-test="item-open" href=${href} aria-label=${"Open " + item.title}>Open</a>`}
    ${error ? html`<span class="action-error" role="alert" data-test="action-error">${error}</span>` : null}
  </li>`;
}

function Queue({ titles, inbox, waits, readOnly, role }) {
  const [panel, setPanel] = useState("");
  const { unread, cut, partial } = waits;
  const items = inbox.data ? inbox.data.items : [];
  const shown = items.filter((i) => (!panel || i.panel === panel) && (!role || (i.role || "viewer") === role));
  const named = [...new Set(items.map((i) => i.panel))];
  // the notices are listed with the rest and are out of both counts
  const [counted, seen] = [items, shown].map((list) => list.filter((i) => !isNotice(i)).length);
  return html`<${Card} flush title="My queue" data-test="queue"
    note=${inbox.data ? html`${counted || !partial ? html`<span data-test="queue-count">${seen} of ${counted} ${partial ? "read" : "waiting"}</span> · ` : null}most severe first` : null}
    actions=${html`<${Select} label="Panel" data-test="filter-panel" value=${panel} onPick=${setPanel} all="All panels"
      options=${named.map((id) => [id, titles[id] || id])} />`}>
    <${Behind} resources=${[inbox]} />
    <${Unread} items=${unread.map((u) => ({ ...u, href: route(u.panel) }))} what="panel" retry=${readAgain} />
    ${cut.length ? html`<div class="notice" role="status" data-test="read-in-part">${readInPart(cut)}</div>` : null}
    <${ResourceView} resource=${inbox} isEmpty=${(d) => !d.items.length && !partial} empty="Nothing waits for you.">${() => shown.length
      ? html`<ul class="queue">${shown.map((i) => html`<${Item} key=${i.panel + "/" + i.id} item=${i} titles=${titles} readOnly=${readOnly} done=${inbox.reload} />`)}</ul>`
      : html`<${Empty} text=${!items.length ? "No item was read." : partial ? "No item that was read matches the filters." : "No item matches the filters."} />`}<//>
  <//>`;
}

function Failures({ inbox, partial, titles }) {
  if (!inbox.data) return inbox.error ? html`<${Empty} text="The failures could not be read." />` : html`<${Loading} cards=${0} />`;
  const latest = inbox.data.items.filter((i) => FAILURE_KINDS.includes(i.kind))
    .sort((a, b) => (b.since || "").localeCompare(a.since || "")).slice(0, FAILURES);
  const missing = partial ? html`<p class="note" data-test="failures-partial">Not everything could be read, so a failure may be missing here.</p>` : null;
  if (!latest.length) return missing || html`<${Empty} text="No failures reported." />`;
  return html`${missing}<ul class="failures" data-test="failures">${latest.map((i) => html`<li data-item=${i.id}>
    <span class="at" title=${when(i.since)}>${moment(i.since)}</span>
    <span class=${"dot dot-" + i.state} aria-hidden="true"></span>
    <span class="row-text"><a class="title" href=${i.href || "#/" + i.panel}>${i.title}</a>
      <span class="context">${titles[i.panel] || i.panel} · ${i.state}</span></span></li>`)}</ul>`;
}

// ---- what the panels answered last ------------------------------------------------------------------------------------

const clock = (at) => at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
const dayStart = (days = 0) => { const at = new Date(); at.setHours(0, 0, 0, 0); at.setDate(at.getDate() + days); return at; };

// A moment in the person's own time zone: the time alone today, else with its day.
function told(at, { today = "" } = {}) {
  if (at >= dayStart() && at < dayStart(1)) return today + clock(at);
  if (at >= dayStart(1) && at < dayStart(2)) return `tomorrow ${clock(at)}`;
  const near = at >= dayStart(-6) && at < dayStart(7);
  return `${at.toLocaleDateString("en-GB", near ? { weekday: "short" } : { day: "numeric", month: "short" })} ${clock(at)}`;
}

// What the job's own time zone calls that moment, or "" when its clock and the person's show the same.
function inZone(at, timeZone) {
  const face = (zone) => new Intl.DateTimeFormat("en-GB", { timeZone: zone, weekday: "short", hour: "2-digit", minute: "2-digit" }).formatToParts(at);
  const text = (parts, type) => (parts.find((p) => p.type === type) || {}).value;
  try {
    const [own, mine] = [face(timeZone), face(undefined)];
    const time = `${text(own, "hour")}:${text(own, "minute")}`;
    if (text(own, "weekday") !== text(mine, "weekday")) return `${text(own, "weekday")} ${time} in ${timeZone}`;
    return time === `${text(mine, "hour")}:${text(mine, "minute")}` ? "" : `${time} in ${timeZone}`;
  } catch {
    return `set in ${timeZone}`; // a zone this browser does not know
  }
}

// What Home holds of one panel: its `part` when it was read, else in `gap` why there is none. `null` without the panel.
function heldOf(panels, now, id) {
  const panel = panels.find((p) => p.id === id);
  if (!panel) return null;
  const { title, summary } = panel;
  const part = now.data && now.data[id];
  if (summary.unset && summary.reason) return { title, unset: true, gap: `${title} is not set up in this project.` };
  if (part && part.read === "yes") return { title, part, gap: "" };
  if (!part) return now.error ? { title, gap: `The last answer of ${title} could not be loaded.` } : { title, loading: true, gap: "" };
  // a wrong setting is never asked, so no read of it ends
  const failed = part.read === "failed" || (summary.unread && !summary.pending);
  return { title, gap: failed ? `${title} could not be read.` : `${title} has not been read yet.` };
}

const behind = ({ title, part }) => (part.behind ? `The last read of ${title} failed. This is what it said ${told(new Date(part.at), { today: "at " })}.` : "");

function Notes({ items, ...rest }) {
  const shown = items.filter(Boolean);
  return shown.length ? html`<ul class="notes" ...${rest}>${shown.map((text) => html`<li key=${text}>${text}</li>`)}</ul>` : null;
}

// Why the list of next runs is empty, without saying "none" for what was not read.
function noneNext({ next, cap }) {
  if (cap) return `No next run among the first ${plural(cap, "job")}.`;
  if (next.unknown) return "No next run is known.";
  if (!next.jobs) return "This project has no job.";
  if (next.paused && !next.unscheduled) return next.paused === 1 ? "The only schedule is paused." : `All ${next.paused} schedules are paused.`;
  return next.paused ? `No next run: ${plural(next.paused, "schedule")} paused, ${plural(next.unscheduled, "job")} with no cron schedule.`
    : "No job has a cron schedule.";
}

function NextRuns({ held }) {
  if (held.loading) return html`<${Loading} cards=${0} />`;
  if (!held.part) return html`<${Empty} text=${held.gap} />`;
  const { next, cap } = held.part;
  const size = ({ count, partial }) => (count ? `${atLeast(plural(count, "task"), partial)}` : "");
  return html`${next.runs.length ? html`<ul class="next" data-test="next">${next.runs.map((run) => { const at = new Date(run.at); return html`<li key=${run.job + run.at}>
      <span class="row-text"><a class="title" href=${run.href}>${run.job}</a>
        <span class="context">${[inZone(at, run.timezone), run.compute, size(run.tasks)].filter(Boolean).join(" · ")}</span></span>
      <time class="when" datetime=${run.at}>${told(at, { today: "today " })}</time></li>`; })}</ul>` : html`<${Empty} text=${noneNext(held.part)} />`}
    <${Notes} data-test="next-notes" items=${[
      behind(held),
      next.count > next.runs.length ? `The first ${next.runs.length} of ${atLeast(next.count, cap || next.unknown)} jobs with a schedule that is on.` : "",
      cap ? `Only the first ${plural(cap, "job")} were read, so an earlier run may be missing.` : "",
      next.unknown ? `The next run of ${plural(next.unknown, "schedule")} could not be worked out, so it is missing here.` : "",
      next.runs.length && next.paused ? `${plural(next.paused, "paused schedule")} not listed.` : "",
    ]} />`;
}

const ENDS = { succeeded: "succeeded", failed: "failed", canceled: "was canceled", skipped: "was skipped", abandoned: "was closed as abandoned" };
// a failed run has the colour it has in the latest failures beside it
const DOTS = { succeeded: "ok", failed: "attention", running: "running" };

function Event({ event, source }) {
  const name = event.source === "runs" ? `Run ${event.title}` : event.title;
  const word = { started: "started", seen: "was running" }[event.what] || ENDS[event.state] || `ended as ${event.state}`;
  const more = event.endless ? `${event.state}, and its end has no time` : event.what !== "ended" && event.state === "running" ? "still running" : "";
  const dot = event.what === "ended" || event.state === "running" ? DOTS[event.state] : "";
  return html`<li data-event=${event.what} data-run=${event.run}><time class="at" datetime=${event.at}>${clock(new Date(event.at))}</time>
    <span class=${"dot" + (dot ? " dot-" + dot : "")} aria-hidden="true"></span>
    <span class="row-text"><a class="title" href=${event.href}>${name} ${word}</a>
      <span class="context">${[source, event.what === "seen" ? "its start is not in the log" : "", more].filter(Boolean).join(" · ")}</span></span></li>`;
}

// Why starts and ends of today may be missing from what a panel answered, one sentence for each reason.
function missingToday({ title, part }) {
  const start = dayStart();
  const read = new Date(part.at);
  const said = [part.behind ? behind({ title, part }) : read < start ? `${title} was read last ${told(read)}, before today began.` : ""];
  if (part.cap) said.push(`Only the first ${plural(part.cap, "job")} were read, so a run may be missing.`);
  if (part.cut && new Date(part.cut) > start) said.push(`Covers ${title} from ${told(new Date(part.cut))}: the day has more starts and ends than Home gets.`);
  if (part.since && new Date(part.since) > start) said.push(`Covers ${title} from ${told(new Date(part.since))}: a run that ended before may be missing.`);
  const floors = part.floors || [];
  if (floors.length) {
    const whose = floors.length === 1 ? floors[0].job : plural(floors.length, "job");
    const known = floors.every((f) => f.since);
    const from = new Date(Math.max(...floors.map((f) => Date.parse(f.since))));
    said.push(known ? `Covers from ${told(from)}: runs of ${whose} that started before may be missing.` : `Runs of ${whose} may be missing.`);
  }
  if (part.untimed) said.push(`${plural(part.untimed, "run")} with a time nobody can read, so a start or an end may be missing.`);
  if (part.unread) said.push(`${part.unread}, so a run may be missing.`);
  return said.filter(Boolean);
}

function Today({ sources }) {
  if (sources.some((s) => s.loading)) return html`<${Loading} cards=${0} />`;
  const read = sources.filter((s) => s.part);
  const events = read.flatMap((s) => s.part.events.map((e) => ({ ...e, source: s.id, from: s.title })))
    .filter((e) => new Date(e.at) >= dayStart() && new Date(e.at) < dayStart(1)).sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || (b.what === "ended") - (a.what === "ended"));
  const gaps = sources.flatMap((s) => (s.part ? missingToday(s) : [s.gap]));
  const partial = sources.some((s) => !s.unset && (!s.part || missingToday(s).length));
  const none = !read.length ? "" : partial ? "No start or end of today was read." : `Nothing started or ended today in ${read.map((s) => s.title).join(" and ")}.`;
  return html`${events.length ? html`<ul class="events" data-test="events">${events.slice(0, EVENTS).map((e) => html`<${Event}
      key=${e.source + e.run + e.what} event=${e} source=${e.from} />`)}</ul>` : none ? html`<${Empty} text=${none} />` : null}
    <${Notes} data-test="today-notes" items=${[events.length > EVENTS ? `The latest ${EVENTS} of ${atLeast(events.length, partial)} starts and ends today.` : "", ...gaps]} />`;
}

// The domains, the worst first; without a declared one there is no card.
function Health({ held }) {
  const all = html`<a href="#/stability">All datasets</a>`;
  if (!held.part) return html`<${Card} title="Health by domain" data-test="health">${held.loading ? html`<${Loading} cards=${0} />` : html`<${Empty} text=${held.gap} />`}<//>`;
  const { domains, undeclared, alerts_unread: unread } = held.part;
  const alerts = (d) => atLeast(d.open_alerts, d.uncounted) ?? html`<span title="The open alerts came with no number.">—</span>`;
  const count = (key, label) => ({ key, label, num: true });
  return html`<${Card} flush title="Health by domain" actions=${all} data-test="health">
    <${Table} rows=${domains.slice(0, DOMAINS)} rowKey=${(d) => d.domain} rowProps=${(d) => ({ "data-domain": d.domain })} caption="The datasets monitored, by domain"
      columns=${[{ key: "domain", label: "Domain", render: (d) => html`<a class="title" href=${route("stability", `~domain:${d.domain}`)}>${d.domain}</a>` },
        count("datasets", "Datasets"), { key: "state", label: "Worst state", render: (d) => html`<${StateBadge} state=${d.state} />` },
        count("critical", "Critical"), count("attention", "Attention"), count("unknown", "Unknown"), { ...count("open_alerts", "Open alerts"), render: alerts }]} />
    <${Notes} data-test="health-notes" items=${[
      behind(held),
      unread ? "The alerts could not be read, so a domain with nothing bad is unknown." : "",
      domains.length > DOMAINS ? `The first ${DOMAINS} of ${domains.length} domains, the worst first.` : "",
      undeclared ? `${plural(undeclared, "dataset")} with no domain not listed.` : "",
    ]} /><//>`;
}

// `inbox` and `waits` come from the shell: the bell above says the same words over the same read.
export default function Home({ panel, tick, inbox, waits }) {
  const declared = useResource("/api/panels", tick);
  usePendingReload(declared);
  const [role, setRole] = useState("");
  const panels = declared.data ? declared.data.panels : [];
  // Read after the figures and after the queue, which are what makes the panels read; on its own it asks no source.
  const now = useResource(["jobs", "runs", "stability"].some((id) => panels.some((p) => p.id === id)) ? `/api/panels/${panel.id}/now` : "", 0);
  useEffect(() => { now.reload(); }, [declared.data, inbox.data, inbox.error]);
  return html`<div class="home" data-test="home">
    <${Head} person=${declared.data ? declared.data.person : ""} waits=${inbox.data || inbox.error ? waits : null} role=${role} onRole=${setRole} />
    <${ResourceView} resource=${declared}>${(data) => {
      const others = data.panels.filter((p) => p.id !== panel.id);
      const titles = Object.fromEntries(others.map((p) => [p.id, p.title]));
      const held = (id) => { const found = heldOf(others, now, id); return found && { ...found, id }; };
      const [jobs, runs, stability] = [held("jobs"), held("runs"), held("stability")];
      const day = [jobs, runs].filter(Boolean);
      const healthy = stability && !stability.unset && !(stability.part && !stability.part.domains.length);
      const next = jobs && html`<${Card} title="Next runs" data-test="next-runs"
        note=${jobs.part && jobs.part.next.runs.length ? `times in ${Intl.DateTimeFormat().resolvedOptions().timeZone}` : null}><${NextRuns} held=${jobs} /><//>`;
      const side = html`${day.length ? html`<${Card} title="Today" data-test="today"><${Today} sources=${day} /><//>` : null}
        <${Card} title="Latest failures"><${Failures} inbox=${inbox} partial=${waits.partial} titles=${titles} /><//>${healthy ? null : next}`;
      return html`<${Behind} resources=${[declared, now]} /><${Figures} panels=${others} />
        <${Split} label="Today and latest failures" detail=${side}>
          <${Queue} titles=${titles} inbox=${inbox} waits=${waits} readOnly=${data.read_only} role=${role} />
        <//>
        ${healthy ? html`<${Split} label="Next runs" detail=${next}><${Health} held=${stability} /><//>` : null}`;
    }}<//>
  </div>`;
}
