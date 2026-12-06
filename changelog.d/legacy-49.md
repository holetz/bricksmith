The monitoring workspace app: `bricksmith app` (the `app` extra: FastAPI, uvicorn, the SDK) serves one page over the
stability and model monitoring operations (overview, series with trend band and marks, alert queue, run history,
actions, marks and reprocess) behind the host, JSON-only and origin guards as middleware. It replaces the stdlib
`bricksmith console`.
