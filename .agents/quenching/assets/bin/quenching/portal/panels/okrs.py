"""The `okrs` panel: the store's objectives, what the specs gave each key result, and the forms that write them.

Every number is what `cq specs okrs` answered, totals and bar positions included: the panel counts and adds nothing. It
only joins to each contribution what the reader needs beside it, from `list --full` (the spec's title and step) and
`schedule --all` (the epic, so two specs of one epic sit together and a gain counted twice shows). Writes are
`okr-set` and `okr-link`, each naming the `version` the screen read, compared inside the store write."""
from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping

from quenching.common.lent import borrow
from quenching.portal.panel import Action, Link, Panel, PortalContext, Refused, Summary
from quenching.portal.panels import marcos
from quenching.portal.panels.reading import abandoned, lane, marked, spec_ref
from quenching.portal.panels.tarefas import CONFLICT_MARKERS

STORE = "portal.store"
CQ = "cq specs"
_KR_FIELDS = ("name", "when", "how", "unit", "direction", "combine")
_MEASURE_ONLY = ("how", "unit", "direction", "combine", "baseline")
#: A number as pt-BR writes it (`js/numbers.js` reads by the same rule): dots group thousands, the comma is the decimal.
_PT_NUMBER = re.compile(r"-?(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+)(?:,\d+)?", re.ASCII)
#: The fields of a contribution in the screen's words.
_WORDS = {"status": "a situação", "value": "o valor", "basis": "a origem", "unit": "a unidade",
          "evidence": "a evidência", "why": "a parcela desta spec"}
#: Ids per `status --specs` call, the most the verb takes.
_PAGE = 20


def _text(body: Mapping[str, Any], name: str, required: bool = False) -> str:
    """The field, stripped. No length is checked here: each limit is the verb's own, so a record the CLI accepts
    stays editable."""
    value = body.get(name)
    if value is not None and not isinstance(value, str):
        raise Refused(422, "sp-portal-bad-input", f"`{name}` é texto")
    text = (value or "").strip()
    if required and not text:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` é obrigatório")
    return text


def _ident(body: Mapping[str, Any], name: str) -> str:
    text = _text(body, name, required=True)
    if not marcos._ID.match(text):
        raise Refused(422, "sp-portal-bad-input", f"`{name}` não é um id válido")
    return text


def _version(body: Mapping[str, Any]) -> str:
    """What the screen read; "" means it saw nothing there. A write without it is refused, never blind."""
    value = body.get("version")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{0,64}", value):
        raise Refused(422, "sp-portal-bad-input", "`version` é a versão que a tela leu, ou vazio")
    return value


def _number(body: Mapping[str, Any], name: str) -> int | float | None:
    """A pt-BR number, or None when blank. Anything that is not one is refused, never guessed."""
    text = _text(body, name)
    if not text:
        return None
    value = None
    if _PT_NUMBER.fullmatch(text):
        plain = text.replace(".", "").replace(",", ".")
        try:
            value = float(plain) if "." in plain else int(plain)
        except ValueError:
            value = None
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        raise Refused(422, "sp-portal-bad-input",
                      f"`{name}` não é um número: use vírgula para decimais, como em 1.500,25")
    return value


def _lost_race(code: str) -> Refused:
    return Refused(409, code, "outra pessoa gravou antes de você; nada foi gravado. A tela foi recarregada: "
                              "confira e tente de novo")


def _nothing_new() -> Refused:
    return Refused(422, "sp-portal-nothing-new", "nada mudou: nada foi gravado")


class Okrs(Panel):
    """Objectives, their key results and the specs behind each number."""

    id = "okrs"
    title = "OKRs"
    section = "work"
    order = 25
    icon = "okr"
    links = (Link("", "OKRs", "okr"),)
    screen = True
    source = "os objetivos do store e o que cada spec registrou"
    cli = f"{CQ} okrs --json"

    def __init__(self, loan=None) -> None:
        self._loan = loan

    def loan(self):
        if self._loan is None:
            self._loan = borrow(STORE)
        return self._loan

    def available(self, ctx: PortalContext) -> str | None:  # noqa: ARG002
        if self.loan() is None or not hasattr(self.loan(), "verb"):
            return "o módulo quenching-specs não está ligado aqui: não há store para ler"
        return None

    def _verb(self, ctx: PortalContext, *argv: str) -> dict:
        code, payload = self.loan().verb(ctx.root, list(argv), None)
        if code != 0 or payload.get("ok") is False:
            name = str(payload.get("code") or "sp-portal-verb")
            message = str(payload.get("message") or payload.get("error") or name)
            if any(m in name for m in CONFLICT_MARKERS) and name != "sp-scope-conflict":
                raise _lost_race(name)
            if "read-only" in name or "role" in name:
                raise Refused(403, name, message)
            raise Refused(422, name, message)
        return payload

    def summary(self, ctx: PortalContext) -> Summary:
        count = self._verb(ctx, "okrs").get("count", 0)
        return Summary("ok", text=f"{count} {'objetivo' if count == 1 else 'objetivos'}", source=self.source)

    # ── reads ────────────────────────────────────────────────────────────────────────────
    def reads(self):
        return {"okrs": self.okrs}

    def _status(self, ctx: PortalContext, ids: list[str]) -> dict[str, dict]:
        """`{id: row}` of the specs in `ids`, asked in pages: a store holds far more than the screen shows."""
        found: dict[str, dict] = {}
        for start in range(0, len(ids), _PAGE):
            asked = ",".join(ids[start:start + _PAGE])
            answer = self._verb(ctx, "status", "--specs", asked, "--fields", "title,phase,stage,records")
            found.update({str(r["id"]): r for r in answer.get("specs") or () if r.get("found") is not False})
        return found

    def _specs(self, ctx: PortalContext, ids: list[str]) -> dict[str, dict[str, Any]]:
        """`{id: {title, step, epic}}`: what a contribution row says beside its number."""
        # A dependency cycle still answers the index, under exit 1.
        _code, payload = self.loan().verb(ctx.root, ["schedule", "--all"], None)
        composites = payload.get("composites") or {}

        def holders(ident: str, level: str) -> list[str]:
            return [str(c["epic"]) for c in composites.get(ident) or () if c["level"] == level]

        def epic_of(ident: str) -> str | None:
            direct = holders(ident, "epic")
            through = [e for feature in holders(ident, "feature") for e in holders(feature, "epic")]
            return next(iter([*direct, *through]), None)

        epics = {i: epic_of(i) for i in ids}
        rows = self._status(ctx, sorted(set(ids) | {e for e in epics.values() if e}))
        found = {}
        for ident in ids:
            row = rows.get(ident)
            if row is None:
                continue
            records = row.get("records") or {}
            if row.get("phase") == "archive":
                step = "dropped" if abandoned({"phase": "archive", "outcome": records.get("outcome")}) else "done"
            else:
                step = lane(row.get("stage"), marked(records))
            epic = epics[ident]
            found[ident] = {"title": str(row.get("title") or ""), "step": step,
                            "epic": {"id": epic, "title": str((rows.get(epic) or {}).get("title") or f"#{epic}")}
                            if epic else None}
        return found

    def okrs(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Every objective as `cq specs okrs` answers it, each contribution with its spec's title, step and epic."""
        payload = self._verb(ctx, "okrs")
        objectives = payload.get("okrs") or []
        ids = sorted({str(c["spec"]) for o in objectives for r in o.get("keyResults") or () if isinstance(r, dict)
                      for c in r.get("contributions") or ()})
        specs = self._specs(ctx, ids) if ids else {}
        config = self._verb(ctx, "config")
        people = marcos.people_names(config)

        def row(found: Mapping[str, Any]) -> dict[str, Any]:
            spec = str(found["spec"])
            seen = specs.get(spec) or {"title": "", "step": "unread", "epic": None}
            by = str(found.get("by") or "")
            return {**found, "spec": spec, "by": people.get(by, by), **seen}

        def result(found: Mapping[str, Any]) -> dict[str, Any]:
            rows = [row(r) for r in found.get("contributions") or ()]
            # Specs of one epic sit together, the loose ones last: a gain counted twice then shows.
            rows.sort(key=lambda r: (r["epic"] is None, r["epic"]["title"] if r["epic"] else "",
                                     r["epic"]["id"] if r["epic"] else ""))
            return {**found, "contributions": rows}

        out = []
        for item in objectives:
            owner = str(item.get("owner") or "")
            results = [result(r) for r in item.get("keyResults") or () if isinstance(r, dict)]
            out.append({**{k: v for k, v in item.items() if k != "history"}, "keyResults": results,
                        "ownerName": people.get(owner, owner)})
        out.sort(key=lambda o: (o.get("state") == "closed", str((o.get("period") or {}).get("start") or "")
                                if isinstance(o.get("period"), dict) else "", o["id"]))
        return {"objectives": out, "unreadable": [str(i) for i in payload.get("unreadable") or ()],
                "unreadableContributions": [str(i) for i in payload.get("unreadableContributions") or ()],
                "storeRead": payload.get("storeRead"), "writable": not ctx.read_only,
                "people": [{"id": k, "name": v} for k, v in people.items()], "cli": f"{CQ} okrs --json"}

    # ── writes ───────────────────────────────────────────────────────────────────────────
    def writes(self):
        return {"objective": Action(self.objective, action="prioritize"),
                "result": Action(self.result, action="prioritize"),
                "contribution": Action(self.contribution, action="assign")}

    @staticmethod
    def _writable(ctx: PortalContext) -> None:
        if ctx.read_only:
            raise Refused(403, "sp-read-only", "as escritas estão desligadas neste portal")

    def _held(self, ctx: PortalContext, ident: str, version: str | None = None) -> dict | None:
        """The objective as `okrs` answers it; with `version`, only if it is still that one (else the write itself
        refuses the stale version)."""
        found = next((o for o in self._verb(ctx, "okrs").get("okrs") or () if o.get("id") == ident), None)
        return found if found and (version is None or found.get("version") == version) else None

    def objective(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create (`create`: from the name) or edit one objective: `okr-set`, as the CLI writes it. An edit gets only
        the fields that changed; a blank one is cleared."""
        self._writable(ctx)
        if body.get("create"):
            name = _text(body, "name", required=True)
            ident = marcos.slug(name)
            if not marcos._ID.match(ident):
                raise Refused(422, "sp-portal-bad-input", "o nome precisa de ao menos uma letra ou número")
            if self._held(ctx, ident):
                raise Refused(422, "sp-portal-bad-input", f"já existe o objetivo `{ident}`")
            version, held = "", None
        else:
            ident, version = _ident(body, "id"), _version(body)
            held = self._held(ctx, ident, version)
        given = {f: _text(body, f, required=f in ("name", "state"))
                 for f in ("name", "start", "end", "owner", "state", "text") if f in body}
        if held:
            period = held.get("period") if isinstance(held.get("period"), dict) else {}
            seen = {**held, **period}
            if all(str(seen.get(f) or "").strip() == v for f, v in given.items()):
                raise _nothing_new()
        flags = [f"--{f}={v}" for f, v in given.items()]
        if not flags:
            raise _nothing_new()
        if why := _text(body, "why"):
            flags.append(f"--why={why}")
        self._verb(ctx, "okr-set", ident, *flags, f"--expect={version}")
        return {"objective": ident}

    def result(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Add or edit ONE key result of an objective (`okr-set --kr`). An edit gets only the fields that changed; a
        blank one is cleared."""
        self._writable(ctx)
        ident, version = _ident(body, "objective"), _version(body)
        create = bool(body.get("create"))
        kr_id = _text(body, "id") or marcos.slug(_text(body, "name", required=True))
        patch: dict[str, Any] = {"id": _ident({"id": kr_id}, "id")}
        for field in _KR_FIELDS:
            if field in body:
                patch[field] = _text(body, field, required=field == "name") or None
        for field in ("baseline", "target"):
            if field in body:
                patch[field] = _number(body, field)
        if create:
            patch["kind"] = _text(body, "kind", required=True)
            if patch["kind"] == "participation":
                patch.update(dict.fromkeys(_MEASURE_ONLY))
            held = self._held(ctx, ident) or {}
            if any(r.get("id") == patch["id"] for r in held.get("keyResults") or () if isinstance(r, dict)):
                raise Refused(422, "sp-portal-bad-input", f"já existe o resultado `{patch['id']}` neste objetivo")
        else:
            held = self._held(ctx, ident, version)
            results = (held or {}).get("keyResults") or ()
            stored = next((r for r in results if isinstance(r, dict) and r.get("id") == patch["id"]), None)
            if len(patch) == 1 or (stored and all(stored.get(k) == v for k, v in patch.items())):
                raise _nothing_new()
        self._verb(ctx, "okr-set", ident, f"--kr={json.dumps(patch, ensure_ascii=False)}", f"--expect={version}")
        return {"objective": ident, "result": patch["id"]}

    def _correction(self, ctx: PortalContext, body: Mapping[str, Any], spec: str, okr: str, kr: str,
                    version: str) -> list[str]:
        """The flags of the fields that changed. A cleared one is refused, and so is a number beside a situation that
        holds none: the verb would keep the old value or drop the new one without saying. All of it is judged from the
        row the screen read: without that row the write is a lost race."""
        results = (self._held(ctx, okr) or {}).get("keyResults") or ()
        rows = next((r.get("contributions") or () for r in results if isinstance(r, dict) and r.get("id") == kr), ())
        row = next((r for r in rows if str(r.get("spec")) == spec and r.get("version") == version), None)
        if row is None:
            raise _lost_race("sp-okr-changed")
        given: dict[str, Any] = {f: _text(body, f) for f in _WORDS if f in body}
        valued = given.get("status", row.get("status")) == "valued"
        if not valued:
            if any(given.get(f) for f in ("value", "unit", "basis", "evidence")):
                raise Refused(422, "sp-portal-bad-input",
                              "valor, origem e evidência só valem com a situação `com valor`")
            given = {f: v for f, v in given.items() if f in ("status", "why")}
        for field, value in given.items():
            if not value:
                raise Refused(422, "sp-portal-cleared", f"{_WORDS[field]} não pode ficar em branco: nada foi gravado. "
                              "Para tirar o número mude a situação para `medição pendente`; para tirar a contribuição "
                              "use Retirar")
        if "value" in given:
            given["value"] = _number(body, "value")
        if all(row.get(f) == v for f, v in given.items()):
            raise _nothing_new()
        return [f"--{f}={json.dumps(v) if f == 'value' else v}" for f, v in given.items()]

    def contribution(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Correct or retire what one spec gave one key result (`okr-link`), with the reason."""
        self._writable(ctx)
        spec = spec_ref(body.get("spec"), "spec")
        okr, kr = _ident(body, "objective"), _ident(body, "result")
        version = _version(body)
        motive = _text(body, "motive", required=True)
        flags = [f"--expect={version}", f"--motive={motive}"]
        if body.get("remove"):
            flags.append("--remove")
        else:
            flags += self._correction(ctx, body, spec, okr, kr, version)
        self._verb(ctx, "okr-link", spec, okr, kr, *flags)
        return {"spec": spec, "objective": okr, "result": kr}


PANEL = Okrs()
