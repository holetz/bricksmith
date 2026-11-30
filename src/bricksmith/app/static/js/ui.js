// Shared components: status badge, skeleton, resource blocks, sortable tables and the loading hook.
import { html, useState, useEffect, useRef, useCallback, useMemo } from "./lib.js";
import { api } from "./api.js";
import {
  label, show, isDateTime, isDateOnly, isStatus, isNumber, isLong, tone, symbol, words,
} from "./format.js";

// A status as a symbol and a word: colour is never the only signal.
export function Badge({ value }) {
  const kind = tone(value);
  return html`<span class=${"badge " + kind} data-status=${String(value)}>
    <span aria-hidden="true">${symbol(value)}</span>${words(value)}</span>`;
}

export function Skeleton() {
  return html`<div class="skeleton" role="status" aria-label="Loading"><i></i><i></i><i></i></div>`;
}

// One resource of the page: loads on mount and whenever `path` changes, reloads silently when `tick` moves, and keeps
// the data on screen while it does. `status` carries the HTTP status of a refusal (the settings table answers 404).
export function useResource(path, tick, pick) {
  const [state, setState] = useState({ data: null, error: "", status: 0, loading: Boolean(path) });
  const seq = useRef(0);
  const load = useCallback(async (silent) => {
    if (!path) return;
    const mine = ++seq.current;
    if (!silent) setState({ data: null, error: "", status: 0, loading: true });
    try {
      const reply = await api(path);
      if (mine === seq.current) setState({ data: pick ? pick(reply) : reply, error: "", status: 0, loading: false });
    } catch (error) {
      if (mine === seq.current) {
        setState((old) => ({ data: silent ? old.data : null, error: error.message, status: error.status || 0, loading: false }));
      }
    }
  }, [path]);
  useEffect(() => { load(false); }, [path]);
  useEffect(() => { if (tick) load(true); }, [tick]);
  return { ...state, reload: () => load(true) };
}

// A titled card whose body waits behind a skeleton and shows its own error.
export function Block({ title, resource, children, testid, actions }) {
  const waiting = resource && resource.loading && !resource.data;
  return html`<section class="card" data-test=${testid}>
    <header><h3>${title}</h3>${actions || null}</header>
    ${waiting ? html`<${Skeleton} />`
      : resource && resource.error && !resource.data ? html`<div class="block-error" role="alert">${resource.error}</div>`
      : children}
  </section>`;
}

export function Cell({ column, value }) {
  if (value === null || value === undefined || value === "") return html`<td></td>`;
  if (isStatus(column)) return html`<td><${Badge} value=${value} /></td>`;
  if (isDateTime(column) || isDateOnly(column)) {
    return html`<td><time datetime=${String(value)} title=${String(value)}>${show(column, value)}</time></td>`;
  }
  const cls = isNumber(column) ? "num" : isLong(column) ? "long" : "";
  return html`<td class=${cls}>${String(value)}</td>`;
}

const order = (a, b) => {
  const x = a === null || a === undefined ? "" : a;
  const y = b === null || b === undefined ? "" : b;
  if (x !== "" && y !== "" && Number.isFinite(Number(x)) && Number.isFinite(Number(y))) return Number(x) - Number(y);
  return String(x).localeCompare(String(y));
};

// A table with labelled, optionally sortable headers; `lead` and `trail` add a first and a last cell to each row.
export function Table({ columns, rows, onPick, sortable, lead, trail, testid, empty }) {
  const [sort, setSort] = useState({ column: "", dir: 1 });
  const sorted = useMemo(() => {
    if (!sort.column) return rows;
    return [...rows].sort((a, b) => sort.dir * order(a[sort.column], b[sort.column]));
  }, [rows, sort]);
  const flip = (column) => setSort((old) => ({ column, dir: old.column === column ? -old.dir : 1 }));
  const mark = (column) => (sort.column === column ? (sort.dir > 0 ? " ▲" : " ▼") : "");
  if (!rows.length) return html`<div class="empty" data-test=${testid}>${empty || "Nothing to show."}</div>`;
  return html`<div class="table-wrap"><table data-test=${testid}>
    <thead><tr>
      ${lead ? html`<th><span class="subtle">Pick</span></th>` : null}
      ${columns.map((column) => html`<th aria-sort=${sort.column === column ? (sort.dir > 0 ? "ascending" : "descending") : "none"}>
        ${sortable ? html`<button type="button" onClick=${() => flip(column)}>${label(column)}${mark(column)}</button>`
          : label(column)}</th>`)}
      ${trail ? html`<th></th>` : null}
    </tr></thead>
    <tbody>${sorted.map((row, index) => html`<tr key=${index} class=${onPick ? "pick" : ""} onClick=${onPick ? () => onPick(row) : null}>
      ${lead ? lead(row) : null}
      ${columns.map((column) => html`<${Cell} column=${column} value=${row[column]} />`)}
      ${trail ? trail(row) : null}
    </tr>`)}</tbody>
  </table></div>`;
}

// A form that posts through `send`, resets itself when it succeeds and reports a refusal; `reload` runs after either.
export function useSubmit({ send, onError, after }) {
  const [version, setVersion] = useState(0);
  const submit = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const body = Object.fromEntries([...new FormData(form, event.submitter)].filter(([, v]) => v));
    try {
      onError("");
      await send(body);
      setVersion((n) => n + 1);
    } catch (error) {
      onError(error.message);
      if (error.status === 409 && after) await after();
      return;
    }
    if (after) await after();
  };
  return [submit, version];
}
