// The readable preview of a settings change: the value in effect against the proposed one, the direction, the colours
// changed, the alerts opened and closed, and the series chart with the proposed limits and the points that change.
import { html, useMemo } from "./lib.js";
import { CutNote, ScaleNote, SettingsCut, Stale, Table } from "./ui.js";
import { scaled } from "./readings.js";
import { ChartFrame } from "./charts/core.js";
import { columnsFor, seriesOption, seriesRows, SERIES_COLUMNS } from "./charts/series-chart.js";
import { label } from "./format.js";
import { AMONG_READ, Compare, Direction, Keys, goneKeys } from "./settings-form.js";

const show = (v) => (v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));
const where = (a) => [a.column, a.metric, a.segment].filter(Boolean).join(" · ") || "all";

// The limits a body proposes: a rule carries them under `limits`, a model's limits row is the limits themselves.
export function limitsOf(kind, body) {
  const lim = kind === "rule" ? body && body.limits : kind === "limits" ? body : null;
  if (!lim || typeof lim !== "object" || !Number.isFinite(Number(lim.green)) || !Number.isFinite(Number(lim.red))) return null;
  return { green: Number(lim.green), red: Number(lim.red) };
}

// The points of the metric (and column) the change is about, as one series, and the overlay to draw on it.
export function overlayOf(kind, setting, body, assessed, series) {
  const metric = kind === "limits" ? setting : body && body.metric;
  if (!metric) return null;
  const column = kind === "rule" && body.column ? body.column : "";
  const mine = series.filter((p) => p.metric === metric && (!column || p.column === column));
  const first = mine.find((p) => p.column) ? mine.find((p) => p.column).column : "";
  const read = mine.filter((p) => (!first || p.column === first) && !p.segment);
  if (!read.length) return null;
  // The proposed limits are drawn only beside values on their own scale: absolute ones judge the measured value.
  const lim = (kind === "rule" ? body && body.limits : body) || {};
  const wanted = lim.kind || "absolute";
  const points = scaled(read, wanted === "absolute" || read.some((p) => (p.limit_kind || "absolute") !== wanted));
  const together = wanted === "absolute" || points.every((p) => p.scale && !p.unjudged);
  const changed = new Set((assessed.preview.changes || []).filter((c) => !c.segment).map((c) => c.period));
  return { metric, points, limits: together ? limitsOf(kind, body) : null, changed };
}

export function Preview({ assessed, kind, setting, body, series, theme }) {
  const preview = assessed.preview;
  const relax = assessed.direction === "relax";
  const overlay = useMemo(() => overlayOf(kind, setting, body, assessed, series.data || []), [assessed, series.data]);
  const entries = overlay ? [{ name: overlay.metric, points: overlay.points }] : [];
  const build = useMemo(() => (t) => seriesOption(entries, overlay ? overlay.metric : "", t,
    overlay ? { limits: overlay.limits, changed: overlay.changed } : null), [overlay, theme]);
  const rows = useMemo(() => seriesRows(entries), [overlay]);
  const changes = preview.changes || [];
  const changed = preview.changed ?? changes.length;
  // The settings were cut and the value in effect was not among them: no sentence may take it for a default or an equal.
  const lost = Boolean(assessed.settings_cut) && !assessed.current;
  const gone = goneKeys(kind, body, lost ? undefined : assessed.current ? assessed.current.body : null);
  const covered = lost && kind === "rule"; // the replay matched the results by the proposed rule alone
  const off = kind === "limits" && body === null; // no limits: the metric is not judged, so its results lose their colour
  // No field differs: that is no difference only when no colour changes either, and when that is known.
  const equal = changed ? `No field differs from the value in effect, but the colours do${off ? ": with null this metric is not judged" : ""}.`
    : off && !preview.supported ? "No field differs from the value in effect. Whether the colours do is not known."
      : "No difference from the value in effect.";
  // The default policy replayed the alerts before the change; a proposed persistence replays the ones after it.
  const policy = kind === "persistence"
    ? `The alerts before the change were replayed with the default persistence: none in effect was found${AMONG_READ}. The ones after it were replayed with the proposed one.`
    : `The alerts were replayed with the default persistence: none in effect was found${AMONG_READ}.`;
  const note = !preview.supported ? preview.note : covered && body === null
    ? `What the removal would do to the colours and the alerts is not known: no rule in effect was found${AMONG_READ}.` : "";
  return html`<div class="preview" data-test="settings-preview">
    <p class=${"direction " + assessed.direction} data-test="preview-direction"><${Direction} value=${assessed.direction} /> <strong>Direction: ${assessed.direction}</strong>
      ${relax ? " — needs an approver who is not the author" : assessed.direction === "tighten" ? " — applies at once" : ""}</p>
    <${Compare} kind=${kind} current=${assessed.current} proposed=${body} cut=${assessed.settings_cut} testid="preview-compare" />
    ${assessed.diff.length ? html`<div class="table-wrap"><table data-test="preview-diff"><thead><tr><th>Field</th><th>Before</th><th>After</th></tr></thead>
      <tbody>${assessed.diff.map((d) => html`<tr><td>${d.field}</td><td>${show(d.before)}</td><td>${show(d.after)}</td></tr>`)}</tbody></table></div>` : html`<p class="hint">${lost
        ? `Nothing in effect was found${AMONG_READ}, so the difference is not known.` : equal}</p>`}
    <${SettingsCut} cut=${assessed.settings_cut} />
    ${gone.length ? html`<p class="hint" data-test="preview-gone">${lost
      ? "The value in effect is not known. If it has any of these keys, this change drops them: "
      : "This change drops these keys of the value in effect, which the form does not show: "}<${Keys} names=${gone} />.</p>` : null}
    ${note ? html`<p class="hint" data-test="preview-note">${note}</p>` : html`
      <${CutNote} cut=${assessed.cut} />
      ${covered ? html`<p class="hint" data-test="preview-only-covered">Only the results the proposed rule covers were replayed: no rule in effect was found${AMONG_READ}.</p>` : null}
      ${assessed.settings_cut && !assessed.persistence_found ? html`<p class="hint" data-test="preview-persistence">${policy}</p>` : null}
      <div class="effects">
        <div data-test="preview-opened"><h5>Alerts opened (${preview.opened.length})</h5>
          ${preview.opened.length ? html`<ul>${preview.opened.map((a) => html`<li>${where(a)}</li>`)}</ul>` : html`<p class="subtle">none</p>`}</div>
        <div data-test="preview-closed"><h5>Alerts closed (${preview.closed.length})</h5>
          ${preview.closed.length ? html`<ul>${preview.closed.map((a) => html`<li>${where(a)}</li>`)}</ul>` : html`<p class="subtle">none</p>`}</div>
      </div>
      <h5>Colours changed (${changed})${changed > changes.length ? html` <span class="subtle">the first ${changes.length} are listed</span>` : null}</h5>
      <${Table} columns=${["period", "segment", "column", "metric", "value", "before", "after"]} rows=${changes}
        testid="preview-changes" empty="No stored result changes colour." />`}
    ${overlay ? html`<h5>On the series</h5>
      <${ChartFrame} build=${build} theme=${theme} tall=${true} testid="preview-chart" columns=${columnsFor(SERIES_COLUMNS, rows)} rows=${rows}
        filename="proposed-limits" summary=${`${label(overlay.metric)} with the proposed limits and ${overlay.changed.size} changed points`} /><${ScaleNote} points=${overlay.points} />
        ${limitsOf(kind, body) && !overlay.limits ? html`<p class="hint" data-test="limits-not-drawn">The proposed limits judge another scale than these values, so they are not drawn.</p>` : null}<${Stale} resource=${series} />`
      : preview.supported && !series.data ? html`<p class="hint" data-test="preview-series">${series.error ? "The series could not be read, so it is not drawn: " + series.error : "Reading the series…"}</p>` : null}
  </div>`;
}
