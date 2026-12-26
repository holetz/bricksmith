"""The data behind the portal's Configuração panel.

Moved from `specs/portal_settings.py` (spec 2694), which spec 2695 removed with the old portal.

The read shows the SAME carrier `cq config schema --values` prints (`config.schema_payload`), so
the terminal, the OpenCode page and the portal never drift; it writes nothing.

The write (decision D4 of epic 732) runs `cq config set|unset` in process, so the registry's
validation, the scope rule and the layer files are the CLI's own. Only the `project` and `local`
layers are open. Without `confirm: true` it answers the preview (`dryRun`: the previous value, the
new one and the file) and writes nothing; with it and `expected` (that previous value) the key is written, unless
the layer holds something else by then.
"""
from __future__ import annotations

import contextlib
import io
import json
import threading
from argparse import Namespace

# `redirect_stdout` is global to the process: every in-process verb the portal runs holds this lock.
STDIO_LOCK = threading.Lock()
LAYERS = ("project", "local")
ACTIONS = ("set", "unset")
# A refusal the human can fix by changing the request is a 400; the rest is a state conflict.
BAD_REQUEST = ("cq-config-key-unknown", "cq-config-value-invalid", "cq-config-scope-project",
               "cq-config-scope-private")


def settings_payload(root: str, query: dict) -> tuple[int, dict]:
    """`(status, body)` for `GET /api/settings[?category=<id>&key=<prefix>]`."""
    from quenching.config import schema_payload  # lazy: only this route needs the config pillar

    category = (query.get("category") or [""])[0] or None
    prefix = (query.get("key") or [""])[0] or None
    payload, refusal = schema_payload(root, category, prefix, values=True)
    if refusal:
        return 404, {"ok": False, **refusal}
    return 200, payload


def write_payload(root: str, data: dict, stdio_lock) -> tuple[int, dict]:
    """`(status, body)` for `POST /api/settings` `{key, layer, action, value, confirm, expected}`."""
    from quenching.config import cmd_set  # lazy, like the read

    key, layer = data.get("key"), data.get("layer")
    action = data.get("action", "set")
    if not isinstance(key, str) or not key:
        return 400, {"ok": False, "code": "sp-settings-bad-input", "message": "`key` is required"}
    if layer not in LAYERS:
        return 400, {"ok": False, "code": "sp-settings-bad-layer",
                     "message": f"`layer` must be one of: {', '.join(LAYERS)}"}
    if action not in ACTIONS:
        return 400, {"ok": False, "code": "sp-settings-bad-input",
                     "message": f"`action` must be one of: {', '.join(ACTIONS)}"}
    if action == "set" and "value" not in data:
        return 400, {"ok": False, "code": "sp-settings-bad-input",
                     "message": "`value` is required to set a key"}
    confirm = data.get("confirm") is True
    if confirm and "expected" not in data:
        return 409, {"ok": False, "code": "sp-settings-version-missing",
                     "message": "`expected` is required: the `previous` the preview answered"}
    args = Namespace(cmd=action, key=key, layer=layer, root=root, json=True,
                     value=json.dumps(data.get("value"), ensure_ascii=False), dry_run=not confirm,
                     **({"expect": data["expected"]} if confirm else {}))
    out, errs = io.StringIO(), io.StringIO()
    with stdio_lock:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errs):
            rc = cmd_set(args)
    try:
        result = json.loads(out.getvalue())
    except ValueError:
        result = {"ok": False, "code": "sp-settings-output",
                  "message": (errs.getvalue() or out.getvalue()).strip()
                  or "the write produced no result"}
    if rc != 0 or not result.get("ok"):
        result["ok"] = False
        result.setdefault("code", "sp-settings-refused")
        return (400 if result["code"] in BAD_REQUEST else 409), result
    return 200, result
