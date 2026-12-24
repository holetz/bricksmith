// Where the API lives. The standalone app serves it at "/api"; the portal mounts it elsewhere and calls `setApiBase`
// once, so the page modules keep asking for "/api/<monitor>/<read>" and are reused as they are.
let apiBase = "/api";
export function setApiBase(base) { apiBase = base; }

// Which "Read again" moved the page to a tick, as an id the server drops its cache for once. The standalone app has none:
// its Refresh reads as the periodic refresh does. The portal names its own presses.
let findPress = () => undefined;
export function setPressOf(find) { findPress = find; }
export const pressOf = (tick) => findPress(tick);

// A read that got no answer at all (the connection was cut, the network changed) is asked once more: nobody would repeat it
// before the next refresh. A write is never sent twice, because the first one may have reached the server.
const RETRY_MS = 200;
async function send(path, init, read) {
  try {
    return await fetch(path, init);
  } catch (error) {
    if (!read) throw error;
    await new Promise((done) => { setTimeout(done, RETRY_MS); });
    return fetch(path, init);
  }
}

// The JSON API: one function for reads and writes; a refusal throws with the server's message and status.
// `again` is the press that asked for a read.
export async function api(path, body, again) {
  if (apiBase !== "/api" && path.startsWith("/api")) path = apiBase + path.slice(4);
  const init = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : again ? { headers: { "x-read-again": again } } : {};
  const reply = await send(path, init, !body);
  const data = await reply.json();
  if (!reply.ok) {
    const error = new Error(data.error || String(reply.status));
    error.status = reply.status;
    error.newer = data.newer || null; // a 409 carries the newer decision the user had not seen
    error.reply = data; // a write that stopped midway says what a whole one would (`others`)
    throw error;
  }
  return data;
}

// Today plus some days, as YYYY-MM-DD (the policy's today, so the bounds match the server's).
export function addDays(day, days) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}
