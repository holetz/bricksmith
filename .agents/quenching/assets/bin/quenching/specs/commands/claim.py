"""`cq specs claim acquire|renew|release|take|list` — a build's reservation of a spec on the
`origin`, compared and swapped by the server (`quenching.specs.claims`).

Exit 0 ok · 1 held by another machine, waiting for a human step, or the compare-and-swap lost · 2 refusal (a bad id, git
could not answer).
"""
from __future__ import annotations

from quenching.specs import claims
from quenching.specs.commands import promote
from quenching.specs.commands.output import Emitter
from quenching.specs.parse.records import unreadable_reason


def _infos(root: str, ids: list[str]) -> dict:
    """The specs behind `ids`; empty when the backend does not open."""
    if not ids:
        return {}
    try:
        from quenching.specs.backends import open_backend
        backend, err = open_backend(root)
        return {} if err else backend.read_specs(ids)
    except Exception:  # noqa: BLE001 — the lease stays authoritative when the store cannot answer
        return {}


def _terminal(root: str, ids: list[str]) -> dict[str, bool]:
    """`{id: terminal}` (`promote.closed`). An id the store does not resolve is not terminal."""
    infos = _infos(root, ids)
    return {str(i): promote.closed(infos.get(str(i)), root) for i in ids}


def _unreadable(root: str, ids: list[str]) -> dict[str, str]:
    """`{id: reason}` for each spec whose `merge` record cannot be read, so cannot end its lease."""
    return {str(i): reason for i, info in _infos(root, ids).items()
            if info and (reason := unreadable_reason(info, "merge"))}


def _waits(root: str, spec_id: str, as_json: bool) -> tuple[list[dict], dict]:
    """The human steps that hold the spec, and the warning of those nobody can read; none when the
    store cannot say (`_infos`)."""
    try:
        from quenching.specs.backends import open_backend
        from quenching.specs.commands.steps import unread_note, waits_of
        backend, err = open_backend(root)
        if err:
            return [], {}
        return waits_of(backend, spec_id), unread_note(backend, as_json)
    except Exception:  # noqa: BLE001 — as `_infos`: a store that cannot answer holds no build
        return [], {}


def _line(v: dict) -> str:
    state = "terminal" if v["terminal"] else "expired" if v["expired"] else "live"
    label = f" ({v['label']})" if v.get("label") else ""
    mine = " · mine" if v["mine"] else ""
    why = f" · {v['unreadable']}" if v.get("unreadable") else ""
    return f"{v['spec']}: {v['holder']}{label} · {state} · expires {v['expires']}{mine}{why}"


def cmd_claim(args, root: str, out: Emitter) -> int:
    action = args.claim_action
    try:
        store = claims.Store(root, args.remote)
        if action == "list":
            machine = claims.existing_machine(root)    # a read never generates the id
            me = claims.holder_of(machine, claims.session_id(args.session)) if machine else None
            return _list(args, root, store, me, out)
        me = claims.holder_of(claims.machine_id(root), claims.session_id(args.session))
        spec_id = str(args.claim_id or "")
        if not claims.valid_id(spec_id):
            return out.emit_err(args.json, {"code": "sp-claim-id", "exit": 2,
                                            "message": f"not a spec id: {spec_id!r}"})
        return _change(args, root, store, me, spec_id, out)
    except claims.ClaimError as e:
        return out.emit_err(args.json, {"code": "sp-claim-git", "exit": 2, "message": str(e),
                                        **({"hook": e.hook} if e.hook else {})})


def _list(args, root, store, me, out) -> int:
    found = store.read_all()
    at = claims.now()
    terminal = _terminal(root, sorted(found))
    unreadable = _unreadable(root, sorted(found))
    rows = [{**claims.view({**lease, "spec": i}, me, at, terminal.get(i, False)),
             **({"unreadable": unreadable[i]} if i in unreadable else {})}
            for i, (_, lease) in sorted(found.items())]
    payload = {"ok": True, "action": "list", "scope": store.scope, "holder": me, "claims": rows}
    out.emit(args.json, payload, "\n".join(_line(r) for r in rows) or "no claims")
    return 0


def _change(args, root, store, me, spec_id, out) -> int:
    action = args.claim_action
    at = claims.now()
    sha, lease = store.read(spec_id)
    terminal = _terminal(root, [spec_id]).get(spec_id, False) if sha else False
    current = claims.view(lease, me, at, terminal) if sha else None
    base = {"action": action, "spec": spec_id, "scope": store.scope, "holder": me}

    def held(reason: str, lease_view: dict | None) -> int:
        payload = {"ok": False, **base, "reason": reason, "heldBy": lease_view}
        who = lease_view["holder"] if lease_view else "nobody"
        why = _unreadable(root, [spec_id]).get(spec_id)
        if why:
            payload["unreadable"] = why
        out.emit(args.json, payload,
                 f"{spec_id}: {reason} — held by {who}" + (f"; {why}" if why else ""))
        return 1

    if action == "release":
        if sha is None:
            out.emit(args.json, {"ok": True, **base, "released": False, "reason": "absent"},
                     f"{spec_id}: no claim to release")
            return 0
        if not current["mine"]:
            return held("not-holder", current)
        if not store.swap(spec_id, None, sha):
            return held("lost", _reread(store, spec_id, me, root))
        out.emit(args.json, {"ok": True, **base, "released": True}, f"{spec_id}: released")
        return 0

    if action == "renew" and (sha is None or not current["mine"]):
        return held("absent" if sha is None else "not-holder", current)
    if action == "acquire" and current and current["live"] and not current["mine"]:
        return held("held", current)

    # A build under way keeps its lease; one not started, or whose lease lapsed, waits for the person.
    waits, unread = _waits(root, spec_id, args.json)
    if waits and not (current and current["mine"] and current["live"]):
        from quenching.specs.steps import said
        out.emit(args.json, {"ok": False, **base, "reason": "waits-step", "heldBy": None,
                             "waitsFor": waits, **unread},
                 f"{spec_id}: not reserved — waits for {'; '.join(map(said, waits))}")
        return 1

    def write(mine: dict | None, expected: str | None) -> dict | None:
        lease = claims.new_lease(spec_id, me, args.label, claims.claim_minutes(root), at,
                                 acquired=mine["acquired"] if mine and mine["mine"] else None)
        return lease if store.swap(spec_id, store.make(lease), expected) else None

    lease_new = write(current, sha)
    if lease_new is None and action == "renew":
        # a sibling write of this machine: read again and try once more
        sha, lease = store.read(spec_id)
        again = claims.view(lease, me, at, terminal) if sha else None
        if again and again["mine"] and again["live"]:
            lease_new = write(again, sha)
    if lease_new is None:
        return held("lost", _reread(store, spec_id, me, root))
    payload = {"ok": True, **base, "lease": claims.view(lease_new, me, at), **unread}
    if action == "take" and current and not current["mine"]:
        payload["taken"] = current
    if action == "acquire":
        payload["replaced"] = None if current is None or current["mine"] else current
    verb = {"acquire": "acquired", "renew": "renewed", "take": "taken"}[action]
    out.emit(args.json, payload, f"{spec_id}: {verb} until {lease_new['expires']} ({store.scope})")
    return 0


def _reread(store, spec_id, me, root) -> dict | None:
    sha, lease = store.read(spec_id)
    if sha is None:
        return None
    return claims.view(lease, me, claims.now(), _terminal(root, [spec_id]).get(spec_id, False))
