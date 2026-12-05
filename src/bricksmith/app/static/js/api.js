// Where the API lives. The standalone app serves it at "/api"; the portal mounts it elsewhere and calls `setApiBase`
// once, so the page modules keep asking for "/api/<monitor>/<read>" and are reused as they are.
let apiBase = "/api";
export function setApiBase(base) { apiBase = base; }

// The JSON API: one function for reads and writes; a refusal throws with the server's message and status.
export async function api(path, body) {
  if (apiBase !== "/api" && path.startsWith("/api")) path = apiBase + path.slice(4);
  const init = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {};
  const reply = await fetch(path, init);
  const data = await reply.json();
  if (!reply.ok) {
    const error = new Error(data.error || String(reply.status));
    error.status = reply.status;
    error.newer = data.newer || null; // a 409 carries the newer decision the user had not seen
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
