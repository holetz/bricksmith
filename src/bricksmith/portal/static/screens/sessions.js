// The "sessions" screen: Claude Code and OpenCode sessions of the project's checkout and worktrees (read-only): key
// figures, the worktrees, a filtered table and the chosen session's detail. Copying a resume command is the only action.
import {
  html, useState, useResource, ResourceView, Behind, Unread, Empty, Card, Split, KpiRow, Kpi, Table, Tag, Segmented, Select, Facts,
  CodeBlock, ago, atLeast, plural, stylesheet,
} from "/static/js/kit.js";

await stylesheet("/static/screens/sessions.css");

const WORDS = { active: "Active", idle: "Idle", ended: "Ended" };
const TONES = { active: "accent", idle: "neutral", ended: "ok" };
const HARNESS = { claude: "Claude Code", "claude-code": "Claude Code", opencode: "OpenCode" };

const harness = (s) => HARNESS[s.harness] || s.harness;
const when = (epoch) => (epoch ? ago(epoch * 1000) : "—");
const compact = (n) => new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(n);
const money = (n) => `$${n.toFixed(2)}`;
const base = (path) => path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || path;
// A worktree named after the checkout is shown by its suffix ("shop-slot-1" beside "shop" is "slot-1").
const short = (root, main) => (root === main ? "main" : base(root).replace(`${base(main || "")}-`, ""));
const total = (rows, key) => {
  const known = rows.filter((s) => s[key] != null);
  return known.length ? known.reduce((sum, s) => sum + s[key], 0) : null;
};

// The worktree a session ran in: the longest root that is its directory or holds it (worktrees can nest).
const rootOf = (directory, roots) => roots
  .filter((r) => directory === r || directory.startsWith(r + "/") || directory.startsWith(r + "\\"))
  .sort((a, b) => b.length - a.length)[0] || directory;

// The transcripts left out because they name no working folder; empty when none was.
const unplaced = (d) => (d.unplaced ? `${plural(d.unplaced, "transcript")} with no working folder left out` : "");
// The transcripts left out as of another folder: they were read, so no count is a floor because of them.
const elsewhere = (d) => (d.elsewhere ? `${plural(d.elsewhere, "transcript")} of another folder left out` : "");
// Why nothing is listed although not everything was placed.
const leftOut = (d) => [
  d.skipped ? `${plural(d.skipped, "entry", "entries")} could not be read` : "",
  unplaced(d),
  elsewhere(d),
].filter(Boolean).join(" · ");

const State = ({ state }) => html`<${Tag} tone=${TONES[state] || "neutral"}>${WORDS[state] || state}<//>`;

function Copy({ text }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); } catch { window.prompt("Copy the command", text); }
  };
  return html`<button type="button" class="btn" data-test="copy" title=${text} onClick=${copy}>${done ? "Copied" : "Copy resume"}</button>`;
}

// With a source or a file left out every count is a floor, and a count of none is not known.
const UNSURE = "not known: not everything was read";

function Figures({ data, roots, used, partial, unlisted }) {
  const ended = partial && !data.counts.ended ? "" : `${atLeast(data.counts.ended, partial)} ended`;
  const sum = (n, word) => (n == null || (partial && !n) ? "—" : atLeast(word(n), partial));
  const tokens = total(data.sessions, "tokens");
  const cost = total(data.sessions, "cost");
  return html`<${KpiRow} data-test="figures">
    <${Kpi} label="Active" value=${atLeast(data.counts.active, partial) ?? "—"} text=${partial && !data.counts.active ? UNSURE : "writing or updated moments ago"} />
    <${Kpi} label="Idle" value=${atLeast(data.counts.idle, partial) ?? "—"} text=${[partial && !data.counts.idle ? UNSURE : "", ended].filter(Boolean).join(" · ")} />
    <${Kpi} label="Worktrees" value=${`${atLeast(used, partial) ?? "—"}${unlisted ? "" : ` of ${roots.length}`}`} unit="in use" text="with at least one session" />
    <${Kpi} label="Tokens" value=${sum(tokens, compact)} text="all listed sessions that report them" />
    <${Kpi} label="Cost" value=${sum(cost, money)} text="all listed sessions that report it" />
  <//>`;
}

// One tile per worktree with its latest session; the sessions arrive newest first.
function Worktrees({ sessions, roots, chosen, pick, partial, unlisted }) {
  return html`<${Card} title="Worktrees" note=${unlisted ? "some worktrees could not be listed" : "the checkout and its git worktrees, each with its latest session"} data-test="worktrees">
    <ul class="trees">${roots.map((root) => {
      const last = sessions.find((s) => rootOf(s.directory, roots) === root);
      const body = html`<span class="tree-name"><code>${short(root, roots[0])}</code><span class=${"dot" + (last && last.state === "active" ? " dot-accent" : "")} aria-hidden="true"></span></span>
        <strong>${last ? last.title : partial ? "No session read" : "No session"}</strong>
        <span class="tree-sub">${last ? `${harness(last)} · ${WORDS[last.state].toLowerCase()}` : partial ? "may be in use" : "free"}</span>`;
      return html`<li key=${root}>${last ? html`<button type="button" class="tree" title=${root} aria-pressed=${chosen === last.id}
        onClick=${() => pick(last.id)}>${body}</button>` : html`<div class="tree" title=${root}>${body}</div>`}</li>`;
    })}</ul><//>`;
}

// The tokens in the context at the last reply, or why they are not known; nothing for a source that records totals only.
const context = (s) => {
  if (s.context != null) return [["Context", `${s.context.toLocaleString("en")} tokens at the last reply`]];
  return s.context_gap ? [["Context", `— · ${s.context_gap}`]] : [];
};

function Detail({ session: s }) {
  return html`<${Card} data-test="detail">
    <div class="detail-head">
      <span class="detail-tags"><${State} state=${s.state} /><code>${s.id}</code></span>
      <h2>${s.title}</h2>
      ${s.spec ? html`<span class="note">spec #${s.spec}</span>` : null}
    </div>
    <${Facts} items=${[
      ["Harness", harness(s)],
      ["Branch", html`<code>${s.branch || "—"}</code>`],
      ["Directory", html`<code>${s.directory}</code>`],
      ["Last activity", when(s.last_activity)],
      ["Subagents", s.subagents],
      ...context(s),
      ["Tokens", s.tokens == null ? "—" : s.tokens.toLocaleString("en")],
      ["Cost", s.cost == null ? "—" : money(s.cost)],
    ]} />
    <div class="detail-resume"><h3>Resume</h3><${CodeBlock} text=${s.resume} data-test="resume" /></div>
    <div class="detail-actions">
      ${s.url ? html`<a class="btn primary" href=${s.url} target="_blank" rel="noopener">Open in OpenCode</a>` : null}
      <${Copy} key=${s.id} text=${s.resume} />
    </div><//>`;
}

function Screen({ data }) {
  const [filter, setFilter] = useState("all");
  const [from, setFrom] = useState("");
  const [picked, setPicked] = useState("");
  const roots = data.roots || [];
  const partial = Boolean(data.unread.length || data.skipped || data.unplaced);
  const unlisted = data.unread.some((u) => u.source === "worktrees"); // git did not list them: more may exist
  const count = (n) => atLeast(n, partial) ?? undefined;
  const used = roots.filter((r) => data.sessions.some((s) => rootOf(s.directory, roots) === r)).length;
  const sources = [...new Set(data.sessions.map((s) => s.harness))];
  const rows = data.sessions.filter((s) => (filter === "all" || s.state === filter) && (!from || s.harness === from));
  const chosen = rows.find((s) => s.id === picked) || rows[0];
  const pick = (id) => { setFilter("all"); setFrom(""); setPicked(id); };

  const columns = [
    { key: "title", label: "Session", className: "col-session", render: (s) => html`<span class="title">${s.title}</span>
      <span class="sub"><code>${s.id}</code>${s.spec ? ` · spec #${s.spec}` : ""}</span>` },
    { key: "harness", label: "Harness", className: "nowrap", render: (s) => html`<code>${harness(s)}</code>` },
    { key: "worktree", label: "Worktree", className: "nowrap", render: (s) => html`<code>${short(rootOf(s.directory, roots), roots[0])}</code>` },
    { key: "state", label: "Status", render: (s) => html`<span data-test="state"><${State} state=${s.state} /></span>` },
    { key: "last", label: "Activity", className: "nowrap", render: (s) => when(s.last_activity) },
    { key: "use", label: "Tokens · cost", className: "nowrap", render: (s) =>
      `${s.tokens == null ? "—" : compact(s.tokens)} · ${s.cost == null ? "—" : money(s.cost)}` },
  ];

  return html`
    <${Figures} data=${data} roots=${roots} used=${used} partial=${partial} unlisted=${unlisted} />
    <${Worktrees} sessions=${data.sessions} roots=${roots} chosen=${chosen && chosen.id} pick=${pick} partial=${partial} unlisted=${unlisted} />
    <${Split} label="Selected session" detail=${chosen ? html`<${Detail} session=${chosen} />` : null}>
      <${Card} flush>
        <div class="sessions-bar">
          <${Segmented} label="Status" data-test="filter" value=${filter} onPick=${setFilter} options=${[
            ["all", "All", count(data.sessions.length)], ["active", "Active", count(data.counts.active)],
            ["idle", "Idle", count(data.counts.idle)], ["ended", "Ended", count(data.counts.ended)]]} />
          <${Select} label="Harness" data-test="harness" value=${from} onPick=${setFrom} all="All"
            options=${sources.map((h) => [h, HARNESS[h] || h])} />
          <span class="end note" data-test="counts">${rows.length} of ${plural(data.sessions.length, "session")}${data.unread.length ? " read" : ""}${data.skipped ? ` · ${data.skipped} unreadable skipped` : ""}${data.unplaced ? ` · ${unplaced(data)}` : ""}${data.elsewhere ? ` · ${elsewhere(data)}` : ""}</span>
        </div>
        <${Table} data-test="table" caption="Agent sessions" columns=${columns} rows=${rows} rowKey=${(s) => s.id}
          selected=${chosen && chosen.id} onPick=${setPicked} empty=${partial ? "No session that was read matches these filters." : "No session matches these filters."}
          rowProps=${(s) => ({ "data-test": "session", "data-id": s.id, "data-state": s.state })} />
      <//>
    <//>`;
}

export default function Sessions({ panel, tick }) {
  const data = useResource(`/api/panels/${encodeURIComponent(panel.id)}/list`, tick);
  return html`<div class="sessions" data-test="sessions">
    <${Behind} resources=${[data]} />
    <${ResourceView} resource=${data} isEmpty=${(d) => !d.sessions.length && !d.unread.length && !d.skipped && !d.unplaced && !d.elsewhere} empty="No agent sessions found for this project.">${(d) => html`
      <${Unread} items=${d.unread} retry=${data.again} />
      ${d.sessions.length ? html`<${Screen} data=${d} />`
        : html`<${Empty} text=${d.unread.length || d.skipped || d.unplaced
          ? `No session was read${leftOut(d) ? `: ${leftOut(d)}` : ""}.`
          : `No agent sessions found for this project. ${elsewhere(d)}.`} />`}`}<//>
  </div>`;
}
