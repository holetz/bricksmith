// The assistant drawer: a chat available on every screen. Nothing is sent to a provider until the user sends a
// message; the provider in use is always shown in the header, the screen's context is attached only on send (and can be
// switched off), and the answer streams over Server-Sent Events from POST /api/assistant/chat.
import { html, useState, useEffect, useRef, useCallback, api, useResource, Icon, Loading, ErrorState } from "./kit.js";

const STORE = "portal-assistant";

function readSettings() {
  try { return { provider: "", model: "", context: true, ...JSON.parse(localStorage.getItem(STORE) || "{}") }; }
  catch { return { provider: "", model: "", context: true }; }
}

function writeSettings(settings) {
  try { localStorage.setItem(STORE, JSON.stringify(settings)); } catch { /* a private window keeps it for the page only */ }
}

const SCREEN_CHARS = 4000;

// The visible text of the screen without its private parts (`data-private`: the project file and its diff), which never
// go to a provider. They are out of the layout only while the text is read, so nothing moves on the screen.
function visibleText(screen) {
  const parts = [...screen.querySelectorAll("[data-private]")];
  const was = parts.map((part) => [part.style.getPropertyValue("display"), part.style.getPropertyPriority("display")]);
  parts.forEach((part) => part.style.setProperty("display", "none", "important"));
  try {
    return { text: screen.innerText.replace(/\s+\n/g, "\n"), left: parts.length };
  } finally {
    parts.forEach((part, i) => {
      part.style.setProperty("display", ...was[i]);
      if (!part.getAttribute("style")) part.removeAttribute("style");
    });
  }
}

// What the user is looking at, composed at send time: the panel, the view, its summary and the visible text. A text that
// does not fit ends with the mark the server's own cuts carry, so the model knows it reads a part; `cut` tells the drawer.
export function screenContext(panel, view) {
  const screen = document.querySelector("article.screen");
  const { text, left } = screen ? visibleText(screen) : { text: "", left: 0 };
  const cut = text.length > SCREEN_CHARS;
  const context = {
    panel: panel ? panel.id : "",
    title: panel ? panel.title : "",
    view: view || "",
    summary: panel ? panel.summary : null,
    screen_text: cut ? `${text.slice(0, SCREEN_CHARS)}\n… [${text.length - SCREEN_CHARS} more characters not shown]` : text,
    left_out: left ? "the text of the project file and its diff are never sent" : undefined,
  };
  return { context, cut };
}

// Read a Server-Sent Events body and call `onEvent(name, data)` for each complete event.
async function readEvents(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const name = (block.match(/^event: (.*)$/m) || [])[1];
      const data = (block.match(/^data: (.*)$/m) || [])[1];
      if (name) onEvent(name, data ? JSON.parse(data) : null);
    }
  }
}

function Settings({ info, settings, change }) {
  const providers = info.providers;
  const chosen = providers.find((p) => p.name === settings.provider) || providers.find((p) => p.default) || providers[0];
  return html`<details class="assistant-settings" data-test="assistant-settings">
    <summary>Settings</summary>
    <label>Provider
      <select data-test="assistant-provider-select" value=${chosen.name}
        onChange=${(e) => change({ provider: e.target.value, model: "" })}>
        ${providers.map((p) => html`<option value=${p.name} selected=${p.name === chosen.name}>${p.name} (${p.kind})</option>`)}
      </select></label>
    <label>Model
      <input type="text" data-test="assistant-model" placeholder=${chosen.model || "provider default"} value=${settings.model}
        onInput=${(e) => change({ model: e.target.value.trim() })} /></label>
  </details>`;
}

// What the next message would be about, and whether it goes along.
function Screen({ panel, settings, change }) {
  return html`<div class="assistant-screen">
    ${panel ? html`<span><strong>On this screen · ${panel.title}</strong></span>` : null}
    ${panel && panel.source ? html`<span>reads from <code>${panel.source}</code></span>` : null}
    <label><input type="checkbox" data-test="assistant-context" checked=${settings.context}
      onChange=${(e) => change({ context: e.target.checked })} /> Attach this screen's context when I send</label>
  </div>`;
}

const SendArrow = () => html`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6" /></svg>`;

function Message({ message }) {
  return html`<li class=${"assistant-msg assistant-" + message.role} data-role=${message.role}>
    <span class="sr-only">${message.role === "user" ? "You" : "Assistant"}: </span>
    <div class="assistant-text">${message.text}</div></li>`;
}

export function Assistant({ panel, view, close }) {
  const [settings, setSettings] = useState(readSettings);
  const info = useResource("/api/assistant", 0);
  const [messages, setMessages] = useState([]);
  const [conversation, setConversation] = useState("");
  const [usage, setUsage] = useState(null);
  const [past, setPast] = useState([]);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [reading, setReading] = useState("");
  const [draft, setDraft] = useState("");
  const [cut, setCut] = useState(false); // the last message carried only part of the screen
  const input = useRef(null);
  const list = useRef(null);
  const abort = useRef(null);

  const change = (patch) => setSettings((old) => { const next = { ...old, ...patch }; writeSettings(next); return next; });
  const loadPast = useCallback(async () => {
    try { setPast((await api("/api/assistant/conversations")).conversations); } catch { setPast([]); }
  }, []);
  useEffect(() => { loadPast(); }, []);
  useEffect(() => { if (input.current) input.current.focus(); }, [Boolean(info.data)]);
  useEffect(() => {
    const keys = (event) => { if (event.key === "Escape" && !document.querySelector("[data-test=palette]")) close(); };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, [close]);
  useEffect(() => { if (list.current) list.current.scrollTop = list.current.scrollHeight; }, [messages]);

  const providers = info.data ? info.data.providers : [];
  const chosen = providers.find((p) => p.name === settings.provider) || providers.find((p) => p.default) || providers[0];
  const shownModel = settings.model || (chosen && chosen.model) || "provider default";

  const reset = () => { setMessages([]); setConversation(""); setUsage(null); setFailure(""); setReading(""); setCut(false); };
  const open = async (id) => {
    if (!id) { reset(); return; }
    try {
      const found = await api(`/api/assistant/conversations/${encodeURIComponent(id)}`);
      setMessages(found.messages.map((m) => ({ role: m.role, text: m.content })));
      setConversation(found.id);
      setUsage({ input_tokens: found.input_tokens, output_tokens: found.output_tokens });
      setFailure("");
    } catch (error) { setFailure(error.message); }
  };
  const clear = async (all) => {
    try {
      await api("/api/assistant/clear", { method: "POST", body: all ? {} : { conversation } });
      reset();
      await loadPast();
    } catch (error) { setFailure(error.message); }
  };

  const send = async () => {
    const text = draft.trim();
    if (!text || busy || !chosen) return;
    setDraft(""); setFailure(""); setReading(""); setCut(false); setBusy(true);
    setMessages((old) => [...old, { role: "user", text }, { role: "assistant", text: "" }]);
    const grow = (piece) => setMessages((old) => {
      const copy = old.slice();
      copy[copy.length - 1] = { role: "assistant", text: copy[copy.length - 1].text + piece };
      return copy;
    });
    const body = { message: text, provider: chosen.name, model: settings.model || undefined, conversation: conversation || undefined };
    if (settings.context) {
      const screen = screenContext(panel, view);
      body.context = screen.context;
      setCut(screen.cut);
    }
    const controller = new AbortController();
    abort.current = controller;
    try {
      const response = await fetch("/api/assistant/chat", {
        method: "POST", credentials: "same-origin", signal: controller.signal,
        headers: { "content-type": "application/json", accept: "text/event-stream" }, body: JSON.stringify(body),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error((data && data.error) || `The server answered ${response.status}.`);
      }
      await readEvents(response, (name, data) => {
        if (name === "start") { setConversation(data.conversation); if (data.context_cut) setCut(true); }
        else if (name === "delta") grow(data.text);
        else if (name === "tool") setReading(data.read);
        else if (name === "usage") setUsage({ ...data.conversation, last: data });
        else if (name === "error") setFailure(data.message);
      });
    } catch (error) {
      if (error.name !== "AbortError") setFailure(error.message || "The assistant could not be reached.");
    } finally {
      abort.current = null; setBusy(false); setReading(""); loadPast();
    }
  };

  const keys = (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); send(); }
  };
  const tokens = usage ? (usage.input_tokens || 0) + (usage.output_tokens || 0) : 0;

  let body;
  if (info.loading && !info.data) body = html`<${Loading} />`;
  else if (info.error && !info.data) body = html`<${ErrorState} error=${info.error} retry=${info.reload} />`;
  else if (!info.data.configured) {
    body = html`<div class="state-view" role="status" data-test="assistant-unconfigured">
      <strong>No provider configured.</strong> ${info.data.hint}</div>`;
  } else {
    body = html`
      <${Screen} panel=${panel} settings=${settings} change=${change} />
      <div class="assistant-bar">
        <select aria-label="Conversation" data-test="assistant-history" value=${conversation}
          onChange=${(e) => open(e.target.value)}>
          <option value="" selected=${!conversation}>New conversation</option>
          ${past.map((c) => html`<option value=${c.id} selected=${c.id === conversation}>${c.title || c.id}</option>`)}
        </select>
        <button type="button" class="btn btn-small" data-test="assistant-clear" disabled=${!conversation}
          onClick=${() => clear(false)}>Clear this</button>
        <button type="button" class="btn btn-small" data-test="assistant-clear-all" disabled=${!past.length}
          onClick=${() => clear(true)}>Clear all</button>
      </div>
      <${Settings} info=${info.data} settings=${settings} change=${change} />
      <ol class="assistant-messages" data-test="assistant-messages" ref=${list} aria-live="polite">
        ${messages.length ? messages.map((m) => html`<${Message} message=${m} />`)
          : html`<li class="muted">Ask about what this screen shows. Nothing is sent until you press Send.</li>`}
      </ol>
      ${cut ? html`<p class="muted assistant-status" role="status" data-test="assistant-cut">Only part of this screen was sent: its text is longer than one message carries. The assistant was told.</p>` : null}
      ${reading ? html`<p class="muted assistant-status" role="status" data-test="assistant-reading">Reading ${reading}…</p>` : null}
      ${failure ? html`<${ErrorState} error=${failure} />` : null}
      <div class="assistant-foot">
        <div class="assistant-compose">
          <textarea ref=${input} rows="1" aria-label="Message" data-test="assistant-input" value=${draft}
            placeholder=${settings.context ? "Ask about this screen" : "Ask a question"}
            onInput=${(e) => setDraft(e.target.value)} onKeyDown=${keys} disabled=${busy}></textarea>
          ${busy ? html`<button type="button" class="btn" data-test="assistant-stop" onClick=${() => abort.current && abort.current.abort()}>Stop</button>`
            : html`<button type="button" class="btn primary" data-test="assistant-send" aria-label="Send" title="Send (Enter)" onClick=${send}
                disabled=${!draft.trim()}><${SendArrow} /></button>`}
        </div>
        <p class="assistant-note" data-test="assistant-usage">
          ${usage ? `${tokens} tokens in this conversation` + (usage.budget ? ` of ${usage.budget}` : "")
            + (usage.last ? ` · last answer ${usage.last.input_tokens} in, ${usage.last.output_tokens} out (${usage.last.model})` : "")
            : "No tokens used yet."}</p>
      </div>`;
  }

  return html`<aside id="assistant-drawer" class="assistant" role="complementary" aria-label="Assistant" data-test="assistant">
    <header class="assistant-head">
      <span class="assistant-mark" aria-hidden="true"><${Icon} name="chat" size=${16} width=${2.2} /></span>
      <div class="assistant-name"><h2>Assistant</h2>
        <span data-test="assistant-provider">${chosen ? `${chosen.name} · ${shownModel}` : info.loading ? "checking providers…" : "no provider"}</span></div>
      ${chosen ? html`<button type="button" class="assistant-icon" data-test="assistant-new" onClick=${reset} aria-label="New conversation"
        title="New conversation"><${Icon} name="plus" width=${2} /></button>` : null}
      <button type="button" class="assistant-icon" data-test="assistant-close" onClick=${close} aria-label="Close the assistant"><${Icon} name="close" width=${2} /></button>
    </header>
    <div class="assistant-body">${body}</div>
  </aside>`;
}
