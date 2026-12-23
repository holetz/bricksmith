"""The scope of a milestone, computed in ONE place for every verb and the portal.

It starts from the specs that cite the milestone, goes down the composition of features and
epics to the stories, and follows `dependsOn` and the composites' `after:` transitively. Every
node reached carries why it is there: `via` (`direct`, `feature`, `epic` or `dependency`, in
that precedence) and `because` (the id of the feature, epic or spec that asks for it, empty when
direct). A spec abandoned is outside the scope: it can no longer be delivered. Only stories are
counted; a feature or an epic is a reason. Pure derivation over the documents the caller read,
with a `visited` set, so a cycle never stops a read."""
from __future__ import annotations

from quenching.specs.iterations import declared_milestones
from quenching.specs.parse import derive_info
from quenching.specs.parse.deps import deps_of
from quenching.specs.parse.epics import member_state, parse_items, presentation_level
from quenching.specs.parse.refs import is_remote
from quenching.specs.schema import is_done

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
        for key in sorted(infos, key=_order):
            info = infos[key]
            fm = info.get("frontmatter") or {}
            self.edges.setdefault(key, []).extend(_sid(d) for d in deps_of(fm))
            items = [i for i in parse_items(info) if i["spec"] and not is_remote(_sid(i["spec"]))]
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
            queue = [root]
            while queue:
                for member in self.members.get(queue.pop(0), []):
                    if put(member, via, because):
                        queue.append(member)

        seeds = [s for s in seeds if put(s, "direct", "")]
        for seed in seeds:
            if seed in self.members:
                level = presentation_level(self.infos[seed])
                descend(seed, "feature" if level == "feature" else "epic", seed)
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
    return ScopeIndex(read_infos(backend), cfg)
