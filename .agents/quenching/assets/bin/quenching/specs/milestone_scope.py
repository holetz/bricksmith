"""The scope of a milestone, computed in ONE place for every verb and the portal.

It starts from the specs that cite the milestone, goes down the composition of features and
epics to the stories, and follows `dependsOn` and the composites' `after:` transitively. Every
node reached carries why it is there: `via` (`direct`, `feature`, `epic` or `dependency`, in
that precedence) and `because` (the id of the feature, epic or spec that asks for it, empty when
direct). A project is walked from its epics and
loose specs the same way, then takes what its milestones ask for. A spec abandoned is outside the scope: it can no longer be delivered; a walk that reaches an abandoned
feature through a composite still goes into its stories, while a link on that feature itself brings
nothing. Only stories are
counted; a feature or an epic is a reason. Pure derivation over the documents the caller read,
with a `visited` set, so a cycle never stops a read."""
from __future__ import annotations

from quenching.specs.iterations import declared_milestones
from quenching.specs.parse import derive_info
from quenching.specs.parse.deps import deps_of
from quenching.specs.parse.epics import member_state, organises_work, parse_items, presentation_level
from quenching.specs.parse.refs import is_remote
from quenching.specs.schema import is_abandoned, is_done

_RANK = {"direct": 0, "feature": 1, "epic": 2, "dependency": 3}


def _sid(value) -> str:
    return str(value).strip().removeprefix("#")


class ScopeIndex:
    """`of(milestone)` is `{spec id: {via, because}}`; `for_spec(spec)` is `{milestone: …}`."""

    def __init__(self, infos: dict[str, dict], cfg: dict):
        self.infos = infos
        self.members: dict[str, list[str]] = {}
        self.edges: dict[str, list[str]] = {}
        citing: dict[str, list[str]] = {}
        # What each composite lists, members of other repositories included.
        self.listed: dict[str, list[str]] = {}
        for key in sorted(infos, key=_order):
            info = infos[key]
            fm = info.get("frontmatter") or {}
            self.edges.setdefault(key, []).extend(_sid(d) for d in deps_of(fm))
            items = [i for i in parse_items(info) if i["spec"]]
            if items:
                self.listed[key] = [_sid(i["spec"]) for i in items]
            items = [i for i in items if not is_remote(_sid(i["spec"]))]
            if items:
                self.members[key] = [_sid(i["spec"]) for i in items]
                labels = {i["label"]: _sid(i["spec"]) for i in items}
                for item in items:
                    self.edges.setdefault(_sid(item["spec"]), []).extend(
                        labels[a] for a in item["after"] if a in labels)
            for ident in declared_milestones(fm):
                citing.setdefault(ident, []).append(key)
        self.unresolved: dict[str, set[str]] = {}
        declared = [m["id"] for m in cfg.get("milestones") or []]
        self._scopes = {m: self._walk(m, citing.get(m, []))
                        for m in dict.fromkeys([*declared, *citing])}
        self._by_spec: dict[str, dict] = {}
        for milestone, scope in self._scopes.items():
            for key, why in scope.items():
                self._by_spec.setdefault(key, {})[milestone] = why

    def _dropped(self, key: str) -> bool:
        info = self.infos[key]
        return info.get("phase") == "archive" and not is_done(info.get("frontmatter") or {})

    def passes(self, key: str, levels: tuple = ("feature",)) -> bool:
        """An abandoned feature: outside the scope itself, with the stories it lists inside.
        Completion asks of an abandoned epic too (`levels`)."""
        info = self.infos.get(key)
        return (info is not None and key in self.listed
                and is_abandoned(info.get("phase"), (info.get("frontmatter") or {}).get("outcome"))
                and presentation_level(info) in levels)

    def moved(self, holder: str, key: str, levels: tuple = ("feature",)) -> bool:
        """`holder` is an abandoned feature and a live composite that organises work lists `key`:
        it follows that one."""
        return self.passes(holder, levels) and any(
            key in listed and self._home(c) for c, listed in self.listed.items())

    def _home(self, key: str) -> bool:
        info = self.infos.get(key) or {}
        fm = info.get("frontmatter") or {}
        return (bool(info) and not is_abandoned(info.get("phase"), fm.get("outcome"))
                and organises_work(fm.get("title")))

    def _walk(self, milestone: str, seeds: list[str]) -> dict[str, dict]:
        scope: dict[str, dict] = {}

        def put(key: str, via: str, because: str) -> bool:
            if key not in self.infos:
                self.unresolved.setdefault(milestone, set()).add(key)
                return False
            if self._dropped(key):
                return False
            held = scope.get(key)
            if held and _RANK[held["via"]] <= _RANK[via]:
                return False
            scope[key] = {"via": via, "because": because}
            return True

        def descend(root: str, via: str, because: str) -> None:
            queue, passed = [root], set()
            while queue:
                holder = queue.pop(0)
                for member in self.members.get(holder, []):
                    if self.moved(holder, member):
                        continue
                    if put(member, via, because):
                        queue.append(member)
                    elif self.passes(member) and member not in passed:
                        passed.add(member)
                        queue.append(member)

        seeds = [s for s in seeds if put(s, "direct", "")]
        for seed in seeds:
            if seed in self.members:
                level = presentation_level(self.infos[seed])
                descend(seed, "epic" if level == "epic" else "feature", seed)
        queue = sorted(scope, key=_order)
        at = 0
        while at < len(queue):
            key = queue[at]
            at += 1
            for dep in self.edges.get(key, []):
                if dep in scope or not put(dep, "dependency", key):
                    continue
                before = set(scope)
                descend(dep, "dependency", key)
                queue.append(dep)
                queue.extend(sorted(set(scope) - before, key=_order))
        return scope

    def impediments(self, milestone: str) -> dict[str, tuple[str, list[str]]]:
        """`{story: (why, who waits)}` for what holds `milestone` back: each story of its scope
        not done that is `blocked`, or that another one not done asks for (`dependency`), whatever
        other milestone it belongs to."""
        scope = self.of(milestone)
        waiting: dict[str, set[str]] = {}
        for key in scope:
            if self.done(key):
                continue
            for dep in self.edges.get(key, []):
                for story in self._stories_of(dep):
                    if story in scope and story != key and not self.done(story):
                        waiting.setdefault(story, set()).add(key)
        held = {}
        for key in self.stories(milestone):
            if self.done(key):
                continue
            why = "blocked" if self.blocked(key) else "dependency" if key in waiting else None
            if why:
                held[key] = (why, sorted(waiting.get(key, ()), key=_order))
        return held

    def _stories_of(self, spec: str) -> list[str]:
        """`spec` when it is a story, else every story its composition reaches."""
        seen, queue, stories = {spec}, [spec], []
        while queue:
            key = queue.pop(0)
            if self.is_story(key):
                stories.append(key)
            for member in self.members.get(key, []):
                if member not in seen:
                    seen.add(member)
                    queue.append(member)
        return stories

    def of_project(self, project: dict) -> dict[str, dict]:
        """`{spec id: {via, because}}` of a project: from its epics and loose specs, plus what
        only a linked milestone asks for (`via: milestone`, `because` the milestone)."""
        from quenching.specs.projects import links     # deferred: the import budget
        seeds = [*links(project, "epics"), *links(project, "specs")]
        scope = self._walk(f"project:{project['id']}", seeds)
        for milestone in links(project, "milestones"):
            for key in self.of(milestone):
                scope.setdefault(key, {"via": "milestone", "because": milestone})
        return scope

    def of_epic(self, epic) -> dict[str, dict]:
        """The scope of one composite, walked like a project's that links it alone."""
        return self._walk(f"epic:{_sid(epic)}", [_sid(epic)])

    def composition(self, epic) -> tuple[list[str], list[str]]:
        """`(specs, passed)` under `epic` by composition alone: the live specs of `of_epic`, and
        the abandoned features it goes through to reach some of them."""
        root = _sid(epic)
        specs = [k for k, why in self.of_epic(root).items() if k != root and why["via"] != "dependency"]
        passed: list[str] = []
        queue = [root, *specs]
        for holder in queue:
            for member in self.members.get(holder, []):
                if self.passes(member) and member not in passed and not self.moved(holder, member):
                    passed.append(member)
                    queue.append(member)
        return specs, passed

    def foreign(self, keys) -> list[str]:
        """The members of another repository the composites among `keys` list: no scope walks
        into them, so whoever answers a scope says them."""
        return sorted({str(item["spec"]) for key in keys if key in self.infos
                       for item in parse_items(self.infos[key])
                       if item["spec"] and is_remote(_sid(item["spec"]))})

    def unresolved_of(self, project: dict) -> set[str]:
        """The specs a project's scope asks for that the store does not hold."""
        from quenching.specs.projects import links
        keys = [f"project:{project['id']}", *links(project, "milestones")]
        return set().union(*(self.unresolved.get(k, set()) for k in keys))

    def of(self, milestone: str) -> dict[str, dict]:
        return self._scopes.get(milestone, {})

    def for_spec(self, spec) -> dict[str, dict]:
        return self._by_spec.get(_sid(spec), {})

    def holds(self, milestone: str, spec) -> bool:
        return _sid(spec) in self.of(milestone)

    def is_story(self, spec) -> bool:
        return _sid(spec) not in self.members

    def stories(self, milestone: str) -> list[str]:
        return [k for k in sorted(self.of(milestone), key=_order) if self.is_story(k)]

    def done(self, spec) -> bool:
        return member_state(self.infos.get(_sid(spec))) == "done"

    def blocked(self, spec) -> bool:
        return member_state(self.infos.get(_sid(spec))) == "blocked"


def _order(key: str) -> tuple:
    return (0, int(key), "") if key.isdigit() else (1, 0, key)


def read_infos(backend) -> dict[str, dict]:
    """Every document of both phases, by id."""
    listed = backend.list_specs(None)
    batch = backend.read_specs([s["id"] for s in listed])
    return {_sid(s["id"]): batch.get(str(s["id"])) or derive_info(s, "") for s in listed}


def load_scope(backend, cfg: dict, wanted: str | None = None) -> ScopeIndex | None:
    """The index over the whole store, or None when the store declares no milestone and no
    caller asks for one: a repository without milestones pays no read."""
    if not cfg.get("milestones") and wanted is None:
        return None
    return store_index(backend, read_infos(backend), cfg)


def content_key(infos) -> tuple | None:
    """What names the content of the documents `infos`, or None when one of them was not read from
    a store that names it."""
    key = tuple((i.get("id"), i.get("phase"), i.get("_git_blob")) for i in infos)
    return key if all(blob for *_, blob in key) else None


def store_index(backend, infos: dict[str, dict], cfg: dict) -> ScopeIndex:
    """The `ScopeIndex` of the whole store, `infos` being every document of it. A long-lived reader
    walks each milestone once per content (`SpecBackend.kept`), however many verbs ask."""
    content = content_key(infos.values())
    declared = tuple(m["id"] for m in cfg.get("milestones") or [])
    return backend.kept("scope", content and (content, declared), lambda: ScopeIndex(infos, cfg))
