"""What a composite still asks for (spec 2860): the one answer every reader of completeness takes.

`derive` adds `under` to `derive_epic`: the rows below the direct items that the composite must
answer for, and `parse.epics.still_open` reads both. Whatever is live, missing or unreadable at any
depth is open, unless an open item above it already says so. Below an archived `done` composite only
what is missing or unreadable counts: its delivery stands. An abandoned feature or epic is walked
through, by the rule of spec 2844 (`ScopeIndex.moved`); an abandoned release owns nothing; an
abandoned composite of another repository cannot be judged, so it is open."""
from __future__ import annotations

from quenching.common.output import mcp_call
from quenching.specs.commands import epic as epic_commands
from quenching.specs.config import load_config
from quenching.specs.members import read_members
from quenching.specs.milestone_scope import read_infos, store_index
from quenching.specs.parse.epics import (RELEASE_TITLE, SPEC_REF_RE, _groups, closed_past, derive_epic,
                                         parse_items, presentation_level)
from quenching.specs.parse.refs import is_remote
from quenching.specs.parse.tasks import malformed_tasks
from quenching.specs.schema import is_abandoned

# The abandoned composites whose stories are still asked for. A release does not own what it lists.
OWNERS = ("feature", "epic")


def derive(backend, info: dict, members: dict, unreadable, root: str | None, states: dict) -> dict:
    """`derive_epic` over `states` (the caller's PR lookup of `members`), with `under`."""
    derived = derive_epic(info, members, states, unreadable)
    if under := _Walk(backend, info, members, unreadable, root, states).rows(derived["items"]):
        derived["under"] = under
        derived["groups"] = _groups(info, derived["items"], under)
    return derived


def _abandoned(member: dict) -> bool:
    return is_abandoned(member.get("phase"), member["frontmatter"].get("outcome"))


class _Walk:
    def __init__(self, backend, info: dict, members: dict, unreadable, root: str | None,
                 states: dict):
        self.eid = str(info["id"])
        self.direct = {str(i["spec"]) for i in parse_items(info) if i["spec"]}
        self.known, self.unreadable = dict(members), set(unreadable or ())
        self.states, self.root = dict(states), root
        self.looked = set(members)
        self._read(backend, root)
        # The whole store is read only for the question `moved` asks: who else lists a story.
        self.index = None
        if any(self._composite(k) and not is_remote(k) and _abandoned(m)
               for k, m in self.known.items()):
            self.index = store_index(backend, {**read_infos(backend), self.eid: info}, load_config(root))
        self.found: dict[str, dict] = {}
        self.walked: set[tuple[str, bool]] = set()

    def _read(self, backend, root: str | None) -> None:
        """Every member below, level by level. What another repository's spec lists is relative to
        that repository, so it is not followed."""
        level = list(self.known)
        while level:
            below = [str(i["spec"]) for k in level if not is_remote(k) and self._composite(k)
                     for i in parse_items(self.known[k]) if i["spec"]]
            level = [k for k in dict.fromkeys(below) if k not in self.known and k != self.eid]
            if level:
                got, unreadable = read_members(backend, level, root)
                self.known.update({k: got.get(k) for k in level})
                self.unreadable |= unreadable

    def _look_up(self, holder: dict) -> None:
        """The PR states of `holder`'s members. Asked only where delivery is judged, below an
        abandoned composite: elsewhere the lookup would decide nothing."""
        wanted = {str(i["spec"]) for i in parse_items(holder) if i["spec"]} - self.looked
        self.looked |= wanted
        if found := {k: self.known[k] for k in wanted if self.known.get(k)}:
            self.states.update(epic_commands.pr_states(found, self.root))

    def _composite(self, key: str) -> bool:
        member = self.known.get(key)
        return member is not None and bool(parse_items(member) or self._lost(member))

    def _lost(self, member: dict) -> list[dict]:
        """The lines of a closed spec that name a member the grammar does not read. An open one is
        already held by them."""
        if member.get("phase") == "plans":
            return []
        return [t for t in malformed_tasks(member["text"]) if SPEC_REF_RE.search(t["text"])]

    def _lost_rows(self, holder: str, path: str, wave: int) -> bool:
        lost = self._lost(self.known[holder])
        for line in lost:
            label = f"{path}.line{line['line']}"
            self._add({"spec": None, "title": line["text"], "after": [], "waitingOn": [],
                       "member": None}, label, label, wave, status="unreadable",
                      why=f"spec {holder}: line {line['line']} of `## Tasks` is malformed, so the "
                          f"member it names is not read: {line['text']}")
        return bool(lost)

    def rows(self, direct: list[dict]) -> list[dict]:
        for item in direct:
            key = str(item["spec"])
            # An open direct item is already named: nothing below it can make the answer worse.
            if item["spec"] is None or item["status"] != "done" and not closed_past(item):
                continue
            if closed_past(item):
                self._given_up(item, key, item["label"], item["group"])
            elif not is_remote(key) and self._composite(key):
                self._walk(key, item["label"], item["group"], False)
        return list(self.found.values())

    def _given_up(self, item: dict, key: str, label: str, wave: int) -> None:
        """An abandoned member: what it listed is still asked for, unless it was a release."""
        if not self._composite(key):
            return
        member = self.known[key]
        level = presentation_level(member)
        # With no line it can read, a composite reads as a story; a release still owns nothing.
        title = str((member.get("frontmatter") or {}).get("title") or "")
        if level not in OWNERS and (level != "story" or RELEASE_TITLE.match(title)):
            return
        if is_remote(key):
            self._add(item, key, label, wave, status="unreadable",
                      why=f"spec {key} is an abandoned composite of another repository: what it "
                          f"lists cannot be judged from here")
        else:
            self._walk(key, label, wave, True)

    def _add(self, item: dict, key: str, label: str, wave: int, **extra) -> None:
        row = {**item, "label": label, "group": wave, **extra}
        row.setdefault("why", f"spec {key} is {row['status']}")
        self.found.setdefault(key if item["spec"] else label, row)

    def _named(self) -> int:
        """How many open rows are named so far."""
        return sum(r["status"] != "done" for r in self.found.values())

    def _walk(self, holder: str, path: str, wave: int, asked: bool, under: str = "") -> bool:
        """The members of `holder`; `asked` below an abandoned composite, where live work counts.
        True when something open is named below."""
        if (holder, asked) in self.walked:
            return False
        self.walked.add((holder, asked))
        info, open_below = self.known[holder], self._lost_rows(holder, path, wave)
        gone = _abandoned(info)
        under = holder if gone else under
        if asked:
            self._look_up(info)
        for item in derive_epic(info, self.known, self.states, self.unreadable)["items"]:
            key, label = str(item["spec"]), f"{path}.{item['label']}"
            if key in self.direct or key == self.eid:
                continue
            if gone and self.index.moved(holder, key, OWNERS):
                continue
            member = self.known.get(key) if item["spec"] else None
            if member is None:
                self._add(item, key, label, wave)
                open_below = True
            elif closed_past(item):
                before = self._named()
                self._given_up(item, key, label, wave)
                open_below = open_below or self._named() > before
            elif item["status"] == "done":
                if not is_remote(key) and self._composite(key):
                    open_below = self._walk(key, label, wave, asked, under) or open_below
                elif asked:
                    self._add(item, key, label, wave)
            else:
                deeper = (not is_remote(key) and self._composite(key)
                          and self._walk(key, label, wave, asked, under))
                if asked and not deeper:
                    link = mcp_call("specs_write", verb="link_add", epic="<live feature>", spec=key)
                    self._add(item, key, label, wave, why=(
                        f"spec {key} is {item['status']} under abandoned spec {under}: list it in "
                        f"a live feature (`{link}`) or abandon it too"))
                open_below = open_below or asked or bool(deeper)
        return open_below
