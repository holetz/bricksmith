// The "settings" screen: the portal and AI settings of bricksmith.toml, one group at a time from a side list, a readable
// preview of the change as a diff and a validated save. Only changed fields are sent; the server validates, edits only
// those keys and writes atomically.
import { html, useResource, ResourceView, useState, api, stylesheet, Card, Facts, Notice } from "/static/js/kit.js";

await stylesheet("/static/screens/settings.css");

const GROUPS = [
  ["connections", "Connections", "What the portal reads through, and how often."],
  ["notifications", "Notifications", "What reaches you when something needs attention."],
  ["screens", "Screens", "The panels the portal shows."],
  ["assistant", "Assistant", "The provider and model the assistant uses by default."],
  ["brand", "Brand", ""],
  ["file", "Project file", "bricksmith.toml as it is on disk."],
];

const blank = (v) => (v === null || v === undefined ? "" : String(v));
const orNull = (v) => (v.trim() === "" ? null : v.trim());

function initial(data) {
  const all = data.panels.map((p) => p.id);
  const chosen = data.portal.panels;
  return {
    profile: blank(data.portal.profile),
    warehouse: blank(data.portal.warehouse),
    refresh_seconds: String(data.portal.refresh_seconds),
    notifications: data.portal.notifications,
    panels: chosen === null ? all : chosen,
    ai_default: blank(data.ai.default),
    ai_model: blank(data.ai.model),
  };
}

// The body of a save: only what differs from the loaded values; "every panel checked" is no `panels` key at all.
function changes(data, form) {
  const was = initial(data);
  const all = data.panels.map((p) => p.id);
  const body = {};
  for (const key of ["profile", "warehouse", "ai_default", "ai_model"]) {
    if (form[key] !== was[key]) body[key] = orNull(form[key]);
  }
  if (form.refresh_seconds !== was.refresh_seconds) body.refresh_seconds = Number(form.refresh_seconds);
  if (form.notifications !== was.notifications) body.notifications = form.notifications;
  const same = form.panels.length === was.panels.length && form.panels.every((p) => was.panels.includes(p));
  if (!same) body.panels = form.panels.length === all.length ? null : form.panels;
  return body;
}

// The brand the running portal shows; it is changed in the file, not here.
function Brand({ brand }) {
  const logo = brand.logo
    ? html`<span class="brand-preview"><img src=${brand.logo} alt="Logo" /></span> <code>${brand.file}</code>` : "None";
  const accent = html`<svg class="brand-swatch" width="14" height="14" aria-hidden="true"><rect class="fill-accent" width="14" height="14" rx="4" /></svg>
    ${brand.accent ? html`<code>${brand.accent}</code>` : "Default"}`;
  return html`<p class="note">Set in <code>[portal.brand]</code> of bricksmith.toml and read when the portal starts.</p>
    <${Facts} items=${[["Name", brand.name], ["Logo", logo], ["Accent", accent]]} />`;
}

// One group's card; only the chosen one is shown, and every field stays in the form.
function Group({ id, current, children, lead: other, ...rest }) {
  const [, title, usual] = GROUPS.find((g) => g[0] === id);
  const lead = other || usual;
  return html`<section class="card card-flush group" data-group=${id} hidden=${current !== id} ...${rest}>
    <header class="group-head"><h2>${title}</h2>${lead ? html`<p>${lead}</p>` : null}</header>
    <div class="group-body">${children}</div></section>`;
}

const Switch = ({ label, note, ...input }) => html`<label class="switch-row"><span>${label}${note ? html`<span class="hint">${note}</span>` : null}</span>
  <input type="checkbox" role="switch" ...${input} /></label>`;

function Form({ data, reload, notice, setNotice, group, setGroup }) {
  const [form, setForm] = useState(() => initial(data));
  const [diff, setDiff] = useState(null);
  const [busy, setBusy] = useState(false);
  const set = (key, value) => { setForm({ ...form, [key]: value }); setDiff(null); setNotice(null); };
  const togglePanel = (id) => set("panels", form.panels.includes(id) ? form.panels.filter((p) => p !== id) : [...form.panels, id]);
  const body = changes(data, form);
  const dirty = Object.keys(body).length > 0;

  const send = async (dry) => {
    setBusy(true);
    setNotice(null);
    try {
      const done = await api("/api/panels/settings/save", { method: "POST", body: { ...body, dry_run: dry } });
      if (dry) setDiff(done.diff);
      else { setNotice({ ok: true, text: done.changed ? "Saved to bricksmith.toml." : "Nothing changed." }); setDiff(null); reload(); }
    } catch (error) {
      setNotice({ ok: false, text: error.message });
    }
    setBusy(false);
  };
  // A field the browser refuses may sit in a group that is not shown: show it, then say why beside the field.
  const reveal = (event) => {
    const field = event.target;
    const section = field.closest("[data-group]");
    if (!section || !section.hidden) return;
    setGroup(section.dataset.group);
    requestAnimationFrame(() => field.reportValidity());
  };

  return html`<div class="settings" data-test="settings">
    <nav class="groups" aria-label="Setting groups">${GROUPS.map(([id, title]) => html`<button type="button" data-pick=${id}
      aria-current=${group === id ? "true" : undefined} onClick=${() => setGroup(id)}>${title}</button>`)}</nav>
    <div class="settings-main">
      ${data.problem ? html`<div class="state-view error" role="alert" data-test="file-problem"><strong>Error</strong> ${data.problem}</div>` : null}
      ${data.restart ? html`<div class="state-view" role="status" data-test="restart">The saved settings differ from the running portal: they apply the next time it starts.</div>` : null}
      ${data.read_only ? html`<div class="state-view" role="status" data-test="read-only">The portal is read-only: settings can be read but not saved.</div>` : null}
      <form onSubmit=${(e) => { e.preventDefault(); send(false); }} onInvalidCapture=${reveal} aria-label="Portal settings">
        <${Group} id="connections" current=${group}>
          <div class="fields">
            <label class="field">Databricks profile
              <input type="text" name="profile" value=${form.profile} onInput=${(e) => set("profile", e.target.value)} />
              <span class="hint">An explicit profile name, never DEFAULT. Only the name is stored.</span></label>
            <label class="field">Warehouse id
              <input type="text" name="warehouse" value=${form.warehouse} onInput=${(e) => set("warehouse", e.target.value)} /></label>
            <label class="field">Refresh interval (seconds)
              <input type="number" name="refresh_seconds" min="5" value=${form.refresh_seconds} onInput=${(e) => set("refresh_seconds", e.target.value)} />
              <span class="hint">At least 5.</span></label>
          </div>
        <//>
        <${Group} id="notifications" current=${group}>
          <${Switch} label="Desktop notifications for alerts" name="notifications" checked=${form.notifications}
            onChange=${(e) => set("notifications", e.target.checked)} />
        <//>
        <${Group} id="screens" current=${group}>
          <fieldset class="switches"><legend class="sr-only">Enabled panels</legend>
            ${data.panels.map((p) => html`<${Switch} key=${p.id} label=${p.title} name="panel" value=${p.id}
              checked=${form.panels.includes(p.id)} onChange=${() => togglePanel(p.id)} />`)}</fieldset>
        <//>
        <${Group} id="assistant" current=${group}>
          <div class="fields">
            <label class="field">AI provider
              <select name="ai_default" value=${form.ai_default} onChange=${(e) => set("ai_default", e.target.value)}>
                <option value="">(not set)</option>
                ${data.ai.providers.map((p) => html`<option value=${p.name} selected=${form.ai_default === p.name}>${p.name} (${p.kind})</option>`)}
              </select></label>
            <label class="field">AI model
              <input type="text" name="ai_model" value=${form.ai_model} onInput=${(e) => set("ai_model", e.target.value)} />
              <span class="hint">The model of the selected provider.</span></label>
          </div>
        <//>
        <${Group} id="brand" current=${group} data-test="brand-settings">
          <${Brand} brand=${data.brand} />
        <//>
        <${Group} id="file" current=${group} lead=${data.hidden ? "bricksmith.toml with what looks like a secret hidden." : undefined}>
          ${data.hidden && data.exists ? html`<p class="note" data-test="file-hidden">You cannot save settings, so what looks like a secret is hidden here and in the fields. A person who can save sees the file as it is.</p>` : null}
          ${data.exists ? html`<pre data-test="file" data-private tabindex="0" aria-label="Current bricksmith.toml">${data.text}</pre>`
            : html`<p class="muted" data-test="no-file">There is no bricksmith.toml yet; a save creates it.</p>`}
        <//>
        <div class="actions">
          <button type="button" class="btn" data-test="preview" disabled=${!dirty || busy} onClick=${() => send(true)}>Preview change</button>
          <button type="submit" class="btn primary" data-test="save" disabled=${!dirty || busy || data.read_only}>Save</button>
          <span class="note">${dirty ? "Unsaved changes" : "No changes to save"}</span>
        </div>
      </form>
      <${Notice} notice=${notice && { kind: notice.ok ? "ok" : "error", text: notice.text }} onClose=${() => setNotice(null)} />
      ${diff !== null ? html`<${Card} title="Preview">${diff ? html`<pre data-test="diff" data-private tabindex="0" aria-label="Change to bricksmith.toml">${diff}</pre>`
        : html`<p data-test="no-change">No change to write.</p>`}<//>` : null}
    </div>
  </div>`;
}

export default function Settings({ panel, tick }) {
  const current = useResource(`/api/panels/${encodeURIComponent(panel.id)}/current`, tick);
  const [notice, setNotice] = useState(null); // kept here: a save reloads the file and remounts the form
  const [group, setGroup] = useState(GROUPS[0][0]);
  return html`<${ResourceView} resource=${current}>${(data) => html`<${Form} data=${data} reload=${current.reload}
    notice=${notice} setNotice=${setNotice} group=${group} setGroup=${setGroup} key=${data.text} />`}<//>`;
}
