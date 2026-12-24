"""The `revisao` panel: the notes a person has not read, and the open specs with no place.

Every read and write is a verb run in this process through the `portal.store` loan (`notes`, `note`, `note-read`,
`list --unplaced`, `place --batch`). The panel keeps no rule of its own about what is unread, what is open or who
closes a question: it shows the flags the verbs answer. Opening marks nothing; only the `read` write does, with the
ids the screen sends.

The reader is who runs the server, resolved by the verbs; the loan keys its kept answers by that identity.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from quenching.common.lent import borrow
from quenching.portal.panel import Action, InboxItem, Link, Metric, Panel, PortalContext, Refused, Summary
from quenching.portal.panels import marcos, tarefas
from quenching.portal.panels.reading import LANES, lane, marked, spec_ref

STORE = "portal.store"
CQ = "cq specs"
SUBJECTS = {"milestone": "Marco", "dependency": "Dependência", "effort": "Esforço", "risk": "Risco",
            "question": "Pergunta", "decision": "Decisão"}
KINDS = {"spec": "Spec", "milestone": "Marco", "project": "Projeto"}
PERIODS = ("7d", "30d", "90d")
MAX_PLACE = 50
#: The refusals of `notes` that mean this store keeps none.
NO_NOTES = ("sp-note-unsupported", "sp-note-no-store")
#: The refusals of `place` that name a spec that changed under the selection.
RACE_CODES = ("sp-place-closed", "sp-not-found", "sp-unknown-id", "sp-git-stale-write")


class Revisao(Panel):
    id = "revisao"
    title = "Revisão"
    section = "work"
    order = 5
    icon = "notes"
    screen = True
    source = "as notas e as specs sem lugar do store de specs"
    cli = f"{CQ} notes --unread --json"
    links = (Link("", "Revisão", "notes"),)

    def __init__(self, loan=None) -> None:
        self._loan = loan

    # ── plumbing ─────────────────────────────────────────────────────────────────────────
    def loan(self):
        if self._loan is None:
            self._loan = borrow(STORE)
        return self._loan

    def _verb(self, ctx: PortalContext, *argv: str) -> dict:
        code, payload = self.loan().verb(ctx.root, list(argv), None)
        if code != 0 or payload.get("ok") is False:
            tarefas.Tarefas._refuse(payload)
        return payload

    def available(self, ctx: PortalContext) -> str | None:
        if self.loan() is None or not hasattr(self.loan(), "verb"):
            return "o módulo quenching-specs não está ligado aqui: não há store para ler"
        try:
            self._unread(ctx)
        except Refused as error:
            if error.code in NO_NOTES:
                return "este store não guarda notas: a Revisão precisa do store git"
            return error.message
        return None

    def _unread(self, ctx: PortalContext) -> list[dict]:
        return self._verb(ctx, "notes", "--unread")["notes"]

    def _counted_elsewhere(self, ctx: PortalContext, unread: list[dict]) -> set[str]:
        """The unread notes Decidir already lists: an open question or decision is one thing to count."""
        if not unread:
            return set()
        listed = {i.get("note") for g in self._verb(ctx, "waiting")["groups"] for i in g["items"]}
        return {n["id"] for n in unread} & listed

    def summary(self, ctx: PortalContext) -> Summary:
        unread = self._unread(ctx)
        count = len(unread)
        text = f"{count} nota não lida" if count == 1 else f"{count} notas não lidas"
        return Summary("attention" if count else "ok", waiting=count, text=text, source=self.source,
                       metrics=(Metric("Notas não lidas", str(count), href="#/revisao", waits=bool(count),
                                       source=self.source),),
                       overlap=len(self._counted_elsewhere(ctx, unread)))

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        unread = self._unread(ctx)
        counted = self._counted_elsewhere(ctx, unread)
        unread = [n for n in unread if n["id"] not in counted]
        if not unread:
            return []
        count = len(unread)
        title = "1 nota não lida" if count == 1 else f"{count} notas não lidas"
        return [InboxItem(panel=self.id, id="notas", title=title, href="#/revisao", kind="note",
                          since=min(n["at"] for n in unread), text="Abrir não marca como lida.")]

    def reads(self):
        return {"notes": self.notes, "unplaced": self.unplaced, "cited": self.cited}

    def writes(self):
        return {"message": Action(self.message, "capture"), "read": Action(self.read, ""),
                "place": Action(self.place, "plan")}

    # ── reads ────────────────────────────────────────────────────────────────────────────
    def _names(self, ctx: PortalContext) -> dict[str, Any]:
        """The words for the ids a note carries: people, milestones, projects and spec titles."""
        config = self._verb(ctx, "config")
        return {
            "people": marcos.people_names(config),
            "milestone": {str(m["id"]): m for m in self._verb(ctx, "milestones").get("milestones") or ()},
            "project": {str(p["id"]): p for p in self._verb(ctx, "projects").get("projects") or ()},
            "spec": {str(s["id"]): s for s in self._verb(ctx, "list", "--phase=all").get("specs") or ()},
        }

    @staticmethod
    def _item(names: Mapping[str, Any], kind: str, ident: str) -> dict[str, Any]:
        """One cited item, with its title; `missing` when the store no longer holds it."""
        found = names[kind].get(ident)
        label = str((found or {}).get("title" if kind == "spec" else "name") or "")
        return {"kind": kind, "id": ident, "label": label or (f"#{ident}" if kind == "spec" else ident),
                "word": KINDS[kind], "missing": found is None}

    def _ref(self, names: Mapping[str, Any], raw: str) -> dict[str, Any]:
        head, sep, tail = raw.partition(":")
        if sep and head in KINDS:
            return self._item(names, head, tail.removeprefix("#"))
        ident = raw.removeprefix("#")
        for kind in ("spec", "milestone", "project"):
            if ident in names[kind]:
                return self._item(names, kind, ident)
        return {"kind": "", "id": raw, "label": raw, "word": "Item", "missing": False}

    def _row(self, names: Mapping[str, Any], note: Mapping[str, Any]) -> dict[str, Any]:
        target = note["target"]
        author = note.get("author")
        kind = target["kind"] if target["kind"] in KINDS else "spec"
        return {
            "id": note["id"], "at": note["at"], "text": note["text"], "subject": note["subject"],
            "subject_word": SUBJECTS.get(note["subject"], note["subject"]),
            "author": names["people"].get(author, author) if author else None, "agent": note["agent"],
            "spoken": bool(note.get("by")), "reply_to": note.get("replyTo"),
            "target": self._item(names, kind, str(target["id"])),
            "refs": [self._ref(names, r) for r in note["refs"]],
            "unread": note["unread"], "open": note["open"],
        }

    def notes(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """The notes, unread first then newest; the filters are the verb's own flags."""
        flags = []
        if query.get("since"):
            if query["since"] not in PERIODS:
                raise Refused(422, "sp-portal-bad-input", "período desconhecido")
            flags.append(f"--since={query['since']}")
        if query.get("subject"):
            if query["subject"] not in SUBJECTS:
                raise Refused(422, "sp-portal-bad-input", "assunto desconhecido")
            flags.append(f"--subject={query['subject']}")
        if query.get("author"):
            flags.append(f"--author={query['author']}")
        if query.get("spec"):
            flags.append(f"--spec={spec_ref(query['spec'], 'spec')}")
        for kind in ("milestone", "project"):
            if query.get(kind):
                flags.append(f"--{kind}={marcos.element_id(query[kind])}")
        try:
            answer = self._verb(ctx, "notes", *flags)
        except Refused as error:
            if error.code not in NO_NOTES:
                raise
            # a store that keeps no notes: the card of a spec, milestone or project has nothing to show
            return {"notes": [], "writable": False, "agent": False,
                    "reader": {"known": False, "single": False, "name": None}}
        every = self._verb(ctx, "notes") if flags else answer
        names = self._names(ctx)
        texts = {n["id"]: n["text"] for n in every["notes"]}
        rows = [{**self._row(names, n), "parent": texts.get(n.get("replyTo"))} for n in answer["notes"]]
        rows.sort(key=lambda r: (r["at"], r["id"]), reverse=True)
        rows.sort(key=lambda r: not r["unread"])
        reader = answer["reader"]
        who = reader["id"]
        authors = sorted({n["author"] for n in every["notes"] if n.get("author")})
        return {
            "notes": rows,
            "reader": {"known": who is not None, "single": reader["single"],
                       "name": names["people"].get(who, who) if who and not reader["single"] else None},
            "agent": bool(self.loan().agent_run()), "writable": not ctx.read_only,
            "skipped": answer.get("skipped") or 0,
            "subjects": list(SUBJECTS.items()),
            "authors": [[a, names["people"].get(a, a)] for a in authors],
            "milestones": [[i, str(m.get("name") or i)] for i, m in names["milestone"].items()],
            "projects": [[i, str(p.get("name") or i)] for i, p in names["project"].items()],
            "cli": f"{CQ} notes --json",
        }

    def unplaced(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """The open specs with no milestone, project or due, each with what a note on it suggests."""
        free = self._verb(ctx, "list", "--unplaced").get("specs") or []
        names = self._names(ctx)
        notes = self._verb(ctx, "notes")["notes"]
        about: dict[str, list[dict]] = {}
        for note in notes:
            if note["target"]["kind"] == "spec" and note["subject"] == "milestone":
                about.setdefault(str(note["target"]["id"]), []).append(note)

        def suggestion(spec_id: str) -> dict[str, Any] | None:
            found = about.get(spec_id)
            if not found:
                return None
            newest = sorted(found, key=lambda n: (n["at"], n["id"]), reverse=True)
            for note in newest:
                places = [r for r in (self._ref(names, x) for x in note["refs"])
                          if r["kind"] in ("milestone", "project") and not r["missing"]]
                if places:
                    return {"text": note["text"], "places": places}
            return {"text": newest[0]["text"], "places": []}

        return {
            "specs": [{"id": str(s["id"]), "title": str(s.get("title") or ""),
                       "suggestion": suggestion(str(s["id"]))} for s in free],
            "milestones": [[i, str(m.get("name") or i)] for i, m in names["milestone"].items()
                           if not m.get("delivered")],
            "projects": [[i, str(p.get("name") or i)] for i, p in names["project"].items()
                         if p.get("state") != "done"],
            "limit": MAX_PLACE, "writable": not ctx.read_only, "cli": f"{CQ} list --unplaced --json",
        }

    def cited(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """One item a note cites, to show beside it."""
        kind = query.get("kind")
        if kind not in KINDS:
            raise Refused(422, "sp-portal-bad-input", "tipo de item desconhecido")
        ident = spec_ref(query.get("id")) if kind == "spec" else marcos.element_id(query.get("id"))
        out = {"kind": kind, "id": ident, "word": KINDS[kind], "facts": [], "text": ""}
        if kind == "spec":
            status = self._verb(ctx, "status", ident)
            tasks = status.get("tasks") or {}
            # exit 1 is a heading the spec does not have: the answer still carries the others
            _code, read = self.loan().verb(ctx.root, ["section", ident, "Proposal", "Problem"], None)
            sections = {s["heading"]: s["body"] for s in read.get("sections") or () if s["state"] == "filled"}
            out.update(title=status.get("title", ""), text=sections.get("Proposal") or sections.get("Problem") or "",
                       href=f"#/tarefas/spec:{ident}",
                       facts=[f"etapa: {dict(LANES)[lane(status.get('stage'), marked(status.get('records')))]}",
                              f"{tasks.get('checked', 0)} de {tasks.get('total', 0)} tasks"])
        elif kind == "milestone":
            found = self._verb(ctx, "milestones", ident)
            item, totals = found.get("milestone") or {}, found.get("totals") or {}
            out.update(title=item.get("name") or ident, text=item.get("motive") or item.get("text") or "",
                       href=f"#/portfolio/marcos/{ident}",
                       facts=[f"data: {item['due']}" if item.get("due") else "sem data",
                              f"faltam {totals.get('remaining', 0)} de {totals.get('total', 0)} stories"])
        else:
            found = self._verb(ctx, "projects", ident)
            item, totals = found.get("project") or {}, found.get("totals") or {}
            out.update(title=item.get("name") or ident, text=item.get("goal") or "",
                       href=f"#/portfolio/projeto/{ident}",
                       facts=[f"faltam {totals.get('remaining', 0)} de {totals.get('total', 0)} stories"])
        return out

    # ── writes ───────────────────────────────────────────────────────────────────────────
    def _writable(self, ctx: PortalContext) -> None:
        if ctx.read_only:
            raise Refused(403, "sp-read-only", "o portal está em modo só leitura")

    def message(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """One note or reply. It is a person's note unless the server itself runs inside an agent: the verb reads
        that from the environment, and no `by` is ever sent from the browser."""
        self._writable(ctx)
        tarefas.text_fields(body, "kind", "subject", "text", "reply")
        kind, ident = body.get("kind"), body.get("id")
        if ident is not None and (isinstance(ident, bool) or not isinstance(ident, (str, int))):
            raise Refused(400, "sp-portal-bad-type", "`id` é texto ou número")
        if kind not in KINDS:
            raise Refused(422, "sp-portal-bad-input", "o destino é uma spec, um marco ou um projeto")
        ident = spec_ref(ident) if kind == "spec" else marcos.element_id(ident)
        subject = body.get("subject")
        if subject not in SUBJECTS:
            raise Refused(422, "sp-portal-bad-input", "assunto desconhecido")
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise Refused(422, "sp-portal-bad-input", "escreva o texto")
        reply = body.get("reply")
        flags = [f"--subject={subject}"]
        if reply:
            flags.append(f"--reply={reply}")
        note = self._verb(ctx, "note", *flags, "--", f"{kind}:{ident}", text)["note"]
        if reply and not note["agent"]:
            # who answers has read it: the item leaves "Para ler" too. No person to mark for is no failure.
            self.loan().verb(ctx.root, ["note-read", str(reply)], None)
        return {"note": note["id"], "agent": note["agent"]}

    def read(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Mark exactly the ids sent as read for the reader."""
        self._writable(ctx)
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids or not all(
                isinstance(i, str) and i and not i.startswith("-") and "," not in i for i in ids):
            raise Refused(422, "sp-portal-bad-input", "`ids` é uma lista de ids de nota")
        found = self._verb(ctx, "note-read", *ids)
        return {"marked": found["marked"], "already": found["already"]}

    def place(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Link the selected specs to a milestone or project, all or none."""
        self._writable(ctx)
        wanted = body.get("specs")
        if not isinstance(wanted, list) or not wanted:
            raise Refused(422, "sp-portal-bad-input", "selecione ao menos uma spec")
        specs = list(dict.fromkeys(spec_ref(s, "specs") for s in wanted))
        if len(specs) > MAX_PLACE:
            raise Refused(422, "sp-portal-bad-input", f"no máximo {MAX_PLACE} specs por vez")
        if not all(s.isdigit() for s in specs):
            raise Refused(422, "sp-portal-bad-input", "só specs deste store podem ser ligadas")
        milestone = marcos.element_id(body["milestone"]) if body.get("milestone") else None
        project = marcos.element_id(body["project"]) if body.get("project") else None
        if not (milestone or project):
            raise Refused(422, "sp-portal-bad-input", "escolha um marco ou um projeto")
        self.loan().fetch(ctx.root)
        free = {str(s["id"]) for s in self._verb(ctx, "list", "--unplaced").get("specs") or ()}
        if gone := [s for s in specs if s not in free]:
            raise self._race(gone)
        rows = [{"spec": int(s), **({"milestones": [milestone]} if milestone else {}),
                 **({"project": project} if project else {})} for s in specs]
        code, payload = self.loan().verb(ctx.root, ["place", f"--batch={json.dumps(rows)}"], None)
        if code != 0 or payload.get("ok") is False:
            ids = payload.get("ids") or [payload.get("spec", payload.get("id"))]
            found = [str(i) for i in ids if i is not None and str(i) in specs]
            if payload.get("code") in RACE_CODES and found:
                raise self._race(found)
            tarefas.Tarefas._refuse(payload)
        return {"placed": specs}

    @staticmethod
    def _race(ids: list[str]) -> Refused:
        named = ", ".join(f"#{i}" for i in ids)
        return Refused(409, "sp-portal-place-conflict",
                       f"{named}: mudou depois da leitura, e nada foi gravado. Confira a seleção e tente de novo.",
                       {"conflicts": ids})


PANEL = Revisao()
