// The guided settings form: one field set per settings kind, built into the JSON body the routes already take. The raw
// JSON stays one toggle away ("advanced"); both views edit the same value.
import { html } from "./lib.js";
import { label, show, words } from "./format.js";

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// A value as `{green: 0.1, red: 0.3}`, with what differs from `against` in bold.
export function Body({ value, against }) {
  if (value === null || value === undefined) return html`<span>the default</span>`;
  if (typeof value !== "object") return same(value, against) ? html`${String(value)}` : html`<strong>${String(value)}</strong>`;
  const base = against && typeof against === "object" ? against : {};
  return html`{${Object.entries(value).map(([k, v], i) => html`${i ? ", " : ""}${k}: <${Body} value=${v} against=${base[k]} />`)}}`;
}

// What the texts add when the settings were cut: what was not found may be among the changes left out.
export const AMONG_READ = " among the changes that were read";

// One side of the comparison. `null` limits turn the metric's judgment off; a removal of another kind, and a value
// nobody set, leave the default.
export const Side = ({ kind, value, against }) => kind === "limits" && value === null
  ? html`<span>not judged</span>` : html`<${Body} value=${value} against=${against} />`;

// The value in effect beside the proposed one: `current` is the row in effect, or null when none was found, which means
// a default only when every change was read (`cut` is null). A row found whose body is null is a removal.
export function Compare({ kind, current, proposed, cut, testid }) {
  const held = current ? current.body : null;
  return html`<div class="compare" data-test=${testid}>
    <div><h5>In effect</h5><code>${!current && cut ? html`<span>nothing found${AMONG_READ}</span>`
      : html`<${Side} kind=${kind} value=${current ? held : undefined} against=${held} />`}</code></div>
    <div class="proposed"><h5>Proposed</h5><code><${Side} kind=${kind} value=${proposed} against=${held} /></code></div></div>`;
}

const DIRECTION = { relax: ["yellow", "Relaxes"], tighten: ["green", "Tightens"] };
export function Direction({ value }) {
  const [color, text] = DIRECTION[value] || ["", words(value || "pending")];
  return html`<span class=${"tag kind " + color}>${text}</span>`;
}

const CRITICALITIES = ["low", "medium", "high", "critical"];
const DIRECTIONS = ["higher", "lower", "both"];

// A field: `name` (the data key), `type` (number, text, select, check) and its options.
const LIMIT_FIELDS = [
  { name: "green", type: "number", help: "green up to" }, { name: "red", type: "number", help: "red beyond" },
];
export const FIELDS = {
  rule: [
    { name: "metric", type: "text" }, { name: "column", type: "text" }, ...LIMIT_FIELDS,
    { name: "direction", type: "select", options: ["", ...DIRECTIONS] },
  ],
  limits: [...LIMIT_FIELDS, { name: "direction", type: "select", options: DIRECTIONS }],
  persistence: [
    { name: "yellow", type: "number" }, { name: "red", type: "number" }, { name: "close_after", type: "number" },
    { name: "recurrence", type: "number" }, { name: "immediate_red", type: "check" },
  ],
  owner: [
    { name: "owner", type: "text" }, { name: "domain", type: "text" },
    { name: "criticality", type: "select", options: ["", ...CRITICALITIES] },
  ],
  notify: [{ name: "enabled", type: "select", options: ["true", "false"] }],
};

export const KEYED = { rule: "rule id", limits: "metric" };

// The keys of a value the form shows no field for: a proposal keeps them from the value in effect.
const SCALE = ["kind", "center", "reference"];
const HIDDEN = {
  rule: [...SCALE.map((k) => "limits." + k), "dataset", "segment", "valid_from", "valid_to", "version",
    "informational_segments", "controlled_segments"],
  limits: SCALE,
  notify: ["on", "min_severity", "digest", "top", "remind_after", "material_change"],
};

const paths = (value, prefix = "") => value && typeof value === "object" && !Array.isArray(value)
  ? Object.entries(value).flatMap(([k, v]) => paths(v, prefix ? prefix + "." + k : k)) : [prefix];

// The hidden keys that `body` would take away from the value in effect: the ones `held` has, or with `held` undefined
// (the value in effect is not known) every one it may have. A removal takes the whole value, so it names none.
export function goneKeys(kind, body, held) {
  if (body === null || body === undefined) return [];
  const kept = new Set(paths(body));
  const had = held === undefined ? null : new Set(paths(held));
  return (HIDDEN[kind] || []).filter((k) => !kept.has(k) && (!had || had.has(k)));
}

const text = (v) => (v === undefined || v === null ? "" : String(v));

// Whether a notify value sends anything: a mapping does unless its list of transitions is empty.
const notifies = (body) => (typeof body === "object" ? !(Array.isArray(body.on) && !body.on.length) : body !== false);

// The field values of a stored body.
export function valuesOf(kind, body) {
  if (kind === "notify" && body !== null && body !== undefined) return { enabled: String(notifies(body)) };
  if (body === null || typeof body !== "object") return {};
  if (kind === "rule") {
    const lim = body.limits || {};
    return { metric: text(body.metric), column: text(body.column), green: text(lim.green), red: text(lim.red), direction: text(lim.direction) };
  }
  if (kind === "limits") return { green: text(body.green), red: text(body.red), direction: text(body.direction) };
  if (kind === "persistence") {
    return { yellow: text(body.yellow), red: text(body.red), close_after: text(body.close_after),
      recurrence: text(body.recurrence), immediate_red: body.immediate_red === true ? "true" : "" };
  }
  if (kind === "owner") return { owner: text(body.owner), domain: text(body.domain), criticality: text(body.criticality) };
  return {};
}

// An emptied or never filled number has no value: nothing here turns it into NaN, which JSON writes as null.
const num = (v) => (v === undefined || v === "" || !Number.isFinite(Number(v)) ? undefined : Number(v));
const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

// The JSON a person wrote. A number too large to hold is refused: it would be sent as null.
export const parseValue = (json) => JSON.parse(json, (_, v) => {
  if (typeof v === "number" && !Number.isFinite(v)) throw new SyntaxError("the number is too large");
  return v;
});

// What the person wrote in the JSON: each `[path, value]` in which `to` differs from the text the form had filled,
// `from`; an undefined value is a key they took out.
function differences(from, to, path = []) {
  return [...new Set([...Object.keys(from), ...Object.keys(to)])].flatMap((k) => {
    const at = [...path, k];
    if (!Object.hasOwn(to, k)) return [[at, undefined]];
    const a = Object.hasOwn(from, k) ? from[k] : undefined, b = to[k];
    if (isObject(b) && Object.keys(b).length && (a === undefined || isObject(a))) return differences(a || {}, b, at);
    return same(a, b) ? [] : [[at, b]];
  });
}

// `body`, the value in effect, with what the person wrote in the JSON laid over it.
export function writtenOver(body, written) {
  if (!written.length) return body;
  const out = isObject(body) ? structuredClone(body) : {};
  for (const [path, value] of written) {
    let at = out;
    for (const step of path.slice(0, -1)) {
      if (!isObject(at[step])) at[step] = {};
      at = at[step];
    }
    if (value === undefined) delete at[path.at(-1)]; else at[path.at(-1)] = structuredClone(value);
  }
  return out;
}

const UNDER_LIMITS = ["green", "red", "direction"]; // the fields of a rule that sit under its `limits`
const NUMBERS = new Set(["green", "red", "yellow", "close_after", "recurrence"]);

// The form's state after the JSON was left for the fields: what was written there, and the typed fields it did not change.
export function fromJson(kind, { edits, written, raw, from }) {
  let typed;
  try { typed = parseValue(raw); } catch { return {}; } // not JSON: the fields stay as they were
  if (!isObject(typed)) return kind === "notify" && typed !== null ? { edits: { ...edits, enabled: String(notifies(typed)) } } : {};
  const added = differences(isObject(from) ? from : {}, typed);
  const rewritten = (name) => {
    const field = kind === "rule" && UNDER_LIMITS.includes(name) ? ["limits", name] : [name];
    return added.some(([path]) => path.every((step, i) => step === field[i]));
  };
  const kept = Object.entries(edits).filter(([name]) => !rewritten(name) && !(kind === "notify" && added.length));
  return { edits: Object.fromEntries(kept), written: [...written, ...added] };
}

// The body a form describes: the value in effect, so keys the form does not show are kept, with each field the person
// changed. A field that was emptied is left out, and one nobody filled is not added.
export function bodyOf(kind, key, edits, base) {
  if (kind === "notify") {
    if (edits.enabled === undefined) return base ?? true;
    const wanted = edits.enabled !== "false";
    return isObject(base) && notifies(base) === wanted ? base : wanted;
  }
  const body = isObject(base) ? { ...base } : {};
  if (kind === "rule") {
    if (key) body.id = key; else delete body.id;
  }
  let limits = null;
  for (const [name, typed] of Object.entries(edits)) {
    if (name === "immediate_red") { // unticked says false only over a value that says something
      if (typed === "true" || Object.hasOwn(body, name)) body[name] = typed === "true";
      continue;
    }
    const target = kind === "rule" && UNDER_LIMITS.includes(name)
      ? (limits ??= isObject(body.limits) ? { ...body.limits } : {}) : body;
    const value = NUMBERS.has(name) ? num(typed) : typed;
    if (value === undefined || value === "") delete target[name]; else target[name] = value;
  }
  if (limits) {
    if (Object.keys(limits).length) body.limits = limits; else delete body.limits;
  }
  return body;
}

// Which field a refusal is about: the first field whose name the server's message mentions; "body" otherwise.
export function fieldOf(kind, message) {
  const words = String(message).toLowerCase();
  const names = [...(FIELDS[kind] || []).map((f) => f.name), ...(KEYED[kind] ? ["key"] : [])];
  const found = names.find((n) => new RegExp("\\b" + n.replace("_", "[_ ]") + "\\b").test(words));
  if (found) return found;
  return KEYED[kind] && /\b(id|key)\b/.test(words) ? "key" : "body";
}

export function Keys({ names }) {
  return names.map((name, i) => html`${i ? ", " : ""}<code>${name}</code>`);
}

function Input({ spec, value, onChange, error, empty }) {
  const id = "f-" + spec.name;
  const input = spec.type === "select"
    ? html`<select id=${id} data-field=${spec.name} value=${value} onChange=${(e) => onChange(e.target.value)} aria-invalid=${Boolean(error)}>
        ${spec.options.map((o) => html`<option value=${o}>${o || empty}</option>`)}</select>`
    : spec.type === "check"
      ? html`<input id=${id} data-field=${spec.name} type="checkbox" checked=${value === "true"}
          onChange=${(e) => onChange(e.target.checked ? "true" : "")} />`
      : html`<input id=${id} data-field=${spec.name} type=${spec.type} step=${spec.type === "number" ? "any" : null} value=${value}
          onInput=${(e) => onChange(e.target.value)} aria-invalid=${Boolean(error)} />`;
  return html`<label class="field"><span>${label(spec.name)}</span>${input}
    ${error ? html`<span class="field-error" role="alert" data-test=${"error-" + spec.name}>${error}</span>` : null}</label>`;
}

// The form: `state` is `{ kind, key, edits, advanced, raw }`; `current` the row in effect for the kind and key;
// `cut` says that older changes were not read; `gone` the hidden keys this form would drop when that hides the value.
export function EditorFields({ kinds, state, change, current, cut, gone, keys, errors, values, raw }) {
  const fields = FIELDS[state.kind] || [];
  const keyed = KEYED[state.kind];
  return html`
    <label class="field"><span>${label("kind")}</span><select name="kind" value=${state.kind}
      onChange=${(e) => change({ kind: e.target.value, key: "", edits: {}, written: [], raw: null })} data-test="editor-kind">
      ${kinds.map((v) => html`<option value=${v}>${v}</option>`)}</select></label>
    ${keyed ? html`<label class="field"><span>${label("key")} (${keyed})</span>
      <input name="key" list="editor-keys" value=${state.key} placeholder=${keyed}
        onInput=${(e) => change({ key: e.target.value })} aria-invalid=${Boolean(errors.key)} />
      <datalist id="editor-keys">${keys.map((k) => html`<option value=${k}></option>`)}</datalist>
      ${errors.key ? html`<span class="field-error" role="alert" data-test="error-key">${errors.key}</span>` : null}</label>` : null}
    <p class="current" data-test="editor-current">${current
      ? html`In effect: <code>${JSON.stringify(current.body)}</code> from ${show("effective_from", current.effective_from)}`
      : cut ? `Nothing in effect was found for this value${AMONG_READ}.` : "Nothing in effect for this value: the defaults apply."}</p>
    ${!current && cut && (!keyed || state.key.trim()) ? html`<p class="current" data-test="editor-unknown">The value in effect is not known, so
      this form does not start from it: what you leave empty is left out of the proposal.${gone.length ? html` If that value has any of
      these keys, the proposal drops them unless you write them in Advanced (JSON): <${Keys} names=${gone} />.` : ""}</p>` : null}
    <button type="button" class="btn" aria-pressed=${state.advanced} data-test="editor-advanced"
      onClick=${() => change({ advanced: !state.advanced })}>Advanced (JSON)</button>
    ${state.advanced
      ? html`<label class="field wide"><span>${label("body")}</span>
        <textarea name="body" rows="5" value=${raw} placeholder="value as JSON"
          onInput=${(e) => change({ raw: e.target.value })} aria-invalid=${Boolean(errors.body)}></textarea>
        ${errors.body ? html`<span class="field-error" role="alert" data-test="error-body">${errors.body}</span>` : null}</label>`
      : html`<div class="fields" data-test="editor-fields">${fields.map((spec) => html`<${Input} spec=${spec}
          value=${values[spec.name] ?? ""} error=${errors[spec.name]} empty=${!current && cut ? "(left out)" : "(unchanged)"}
          onChange=${(v) => change({ edits: { ...state.edits, [spec.name]: v } })} />`)}
        ${errors.body ? html`<span class="field-error" role="alert" data-test="error-body">${errors.body}</span>` : null}</div>`}`;
}
