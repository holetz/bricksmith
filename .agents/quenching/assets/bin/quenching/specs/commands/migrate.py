"""`migrate --to git` — move the specs of a tracker backend onto the `quenching` branch.
(`--to azure` and `--to github` are the other direction, below: the git store onto a tracker.)

Dry run unless `--write`. The whole front is read from the configured tracker backend (every
continuation part included, because `read_spec` reassembles the document), written under the
SAME IDs in ONE commit — open specs in `specs/`, closed ones in `specs/archive/` — and the
specs-axis configuration is copied into the branch's `quenching.json`. The command prints the
change the human applies to the configuration file read; it never edits that file.

The check that makes the move trustworthy is an equality, not a promise: after the commit the
`git` store's listing must equal the source's modulo locator, and every difference is reported.
Closed tracker items are never touched (the history stays where it is); `--thin-open-cards`
rewrites only the OPEN ones to the thin card, after the commit has landed.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import sys
import threading
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from quenching.common.config import (config_path, declared_provider, detect_provider,
                                     find_repo_root, origin_remote, personal_layers,
                                     repository_document)
from quenching.common.frontmatter import parse_frontmatter
from quenching.common.leak import guard_text
from quenching.common.output import shell_line
from quenching.common.remote import without_credentials
from quenching.specs import activity, claims, elements, notes, okrs
from quenching.specs.backends import open_backend
from quenching.specs.backends.azure import (AZ_DESCRIPTION_MAX, azure_predecessor_ids,
                                             open_azure_backend)
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.git import (conflict_refusal, open_git_backend,
                                           said_element_conflict, store_delta)
from quenching.specs.backends.github import GH_DEPENDENCY_LIMIT, open_github_backend
from quenching.specs.backends.hybrid import hybrid_project
from quenching.specs.commands.output import Emitter
from quenching.specs.config import BRANCH_CONFIG_KEYS, CONFIG_FILE, load_config
from quenching.specs.commands.deps import _flow
from quenching.specs.elements import unite
from quenching.specs.parse import FIELD_KEYS, derive_info, strip_frontmatter_keys
from quenching.specs.parse.deps import deps_of
from quenching.specs.parse.fields import (UnclosedFence, drop_frontmatter_record, redact_email,
                                          set_frontmatter_key)
from quenching.specs.parse.records import spec_records
from quenching.specs.parse.tasks import example_lines, task_progress


# The config the branch gains from the source repository: the specs-axis keys the loader lets
# the branch own, minus the ones that are ABOUT the card or the language and are decided apart.
CARD_KEYS = ("card", "cardAt")
CARRIED_KEYS = tuple(k for k in BRANCH_CONFIG_KEYS
                     if k not in (*CARD_KEYS, "artifactLanguage"))


def reassemble(info: dict) -> str:
    """The canonical document with the fields a tracker stores natively put back into its
    frontmatter. A tracker backend keeps `tags`/`assignee`/`start`/`target` in native fields
    and strips them from the stored text, so the text alone is not the whole spec; the git
    store has no native fields and holds all of it in the one file."""
    text = info["text"]
    held = parse_frontmatter(text)
    for key in FIELD_KEYS:
        value = (info.get("frontmatter") or {}).get(key)
        if value in (None, "", []) or key in held:
            continue
        if isinstance(value, list):
            value = "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in value) + "]"
        text = set_frontmatter_key(text, key, str(value))
    return text


def comparable(info: dict) -> dict:
    """What `list --json` says about a spec, minus the locator — the equality's unit."""
    checked, blocked, total = task_progress(info["tasks"])
    fm = info["frontmatter"]
    return {"id": info["id"], "phase": info["phase"], "date": info["date"],
            "title": fm.get("title", ""), "stage": info["stage"],
            "outcome": fm.get("outcome") or None, "records": spec_records(fm),
            "tasks": {"checked": checked, "blocked": blocked, "total": total}}


def read_front(backend) -> tuple[list[dict], list[dict]]:
    """`(infos, unreadable)` for the whole front, in listing order."""
    infos, unreadable = [], []
    for row in backend.list_specs():
        info, err = backend.read_spec(row["id"])
        if err or info is None:
            unreadable.append({"id": row["id"], "code": (err or {}).get("code")})
        else:
            infos.append(info)
    return infos, unreadable


def diff_fronts(source: list[dict], target: list[dict]) -> list[dict]:
    """Every difference between two fronts, modulo locator."""
    left = {i["id"]: comparable(i) for i in source}
    right = {i["id"]: comparable(i) for i in target}
    diffs = []
    for spec_id in sorted(set(left) | set(right)):
        if spec_id not in right:
            diffs.append({"id": spec_id, "kind": "missing-in-target"})
        elif spec_id not in left:
            diffs.append({"id": spec_id, "kind": "extra-in-target"})
        elif left[spec_id] != right[spec_id]:
            diffs.append({"id": spec_id, "kind": "differs",
                          "fields": sorted(k for k in left[spec_id]
                                           if left[spec_id][k] != right[spec_id][k])})
    return diffs


def migration_config(source_namespace: dict, held: dict, provider: str) -> dict:
    """The branch's `specs` namespace after the move: what it already holds wins over what
    the source declares, so a re-run never undoes a hand edit on the branch."""
    config = {k: v for k, v in source_namespace.items() if k in CARRIED_KEYS}
    config["card"] = {"provider": provider, "at": "capture"}
    config.update(held)
    return config


# Each specs-axis list whose entries are elements on the git store: `(key, element kind)`.
ELEMENT_LISTS = (("milestones", "milestone"), ("okrs", "okr"), ("projects", "project"))


def held_elements(backend, kind: str) -> list[dict]:
    """The elements of one kind of a store, or none for one that holds no elements."""
    try:
        return backend.list_elements(kind)[0]
    except BackendRefusal as exc:
        if exc.err.get("code") != "sp-element-unsupported":
            raise
        return []


def _covered(entry, holder) -> bool:
    """Whether `holder` says everything `entry` says; a blank field says nothing."""
    if not (isinstance(entry, dict) and isinstance(holder, dict)):
        return entry == holder
    return all(value in (None, "", []) or holder.get(field) == value
               for field, value in entry.items())


def _ident(entry) -> str:
    return str(entry.get("id") or "").strip() if isinstance(entry, dict) else ""


def merge_declared(source_namespace: dict, own: dict, held: dict[str, dict],
                   config: dict, keys=None) -> list[dict]:
    """Add to `config` the list entries only the source declares, and return what the branch
    holds differently, `[{key, id?, values}]`: `values` is the source's, which is not carried.
    `held` is the branch's elements by id, per list key; an element speaks over a listed entry.
    `keys` are the ones judged, the carried ones unless given."""
    discarded: list[dict] = []
    for key, value in source_namespace.items():
        if key not in (CARRIED_KEYS if keys is None else keys):
            continue
        elements_ = held.get(key) or {}
        branch = own.get(key)
        if isinstance(value, list) and (key in own or elements_) \
                and isinstance(branch, (list, type(None))):
            out = list(branch or [])
            listed = {_ident(e): e for e in out if _ident(e)}
            for entry in value:
                ident = _ident(entry)
                holder = elements_.get(ident) or listed.get(ident) if ident else None
                if holder is not None:
                    if not _covered(entry, holder):
                        discarded.append({"key": key, "id": ident, "values": entry})
                elif entry not in out:
                    out.append(entry)
            config[key] = out
        elif key in own and branch != value:
            discarded.append({"key": key, "values": value})
    return discarded


def _masked(value):
    """`value` as a report may show it: no token, no credential and no e-mail in any string."""
    if isinstance(value, str):
        return redact_email(without_credentials(value))
    if isinstance(value, list):
        return [_masked(v) for v in value]
    if isinstance(value, dict):
        return {_masked(k): _masked(v) for k, v in value.items()}
    return value


def repository_specs(root: str) -> dict:
    """The repository file's own `specs` namespace, with no personal layer over it: what a
    migration may carry from this side."""
    document = repository_document(root)[0]
    specs = document.get("specs") if isinstance(document, dict) else None
    return specs if isinstance(specs, dict) else {}


def personal_only(root: str, branch: dict, held: dict[str, dict]) -> list[str]:
    """The keys under which the user or local layer declares something that neither the
    repository file nor the branch holds. Migration leaves it there and never says its values."""
    declared = repository_specs(root)
    found = set()
    for layer in personal_layers(root):
        specs = layer.get("specs")
        for key, value in (specs.items() if isinstance(specs, dict) else ()):
            if key not in BRANCH_CONFIG_KEYS:
                continue
            shared = [side[key] for side in (declared, branch) if key in side]
            if isinstance(value, list):
                listed = [e for s in shared if isinstance(s, list) for e in s]
                ids = {_ident(e) for e in listed} | set(held.get(key) or ())
                if any(_ident(e) not in ids if _ident(e) else e not in listed for e in value):
                    found.add(key)
            elif not shared:
                found.add(key)
    return sorted(found)


def _personal_lines(report: dict) -> list[str]:
    return [f"  `{key}` is also in the personal layer and was left there; a value the "
            "repository declares takes its place" for key in report.get("personalLayer", [])]


def _said_discarded(row: dict) -> str:
    name = f"{row['key']} `{row['id']}`" if row.get("id") else row["key"]
    return f"{name}: {json.dumps(row['values'], ensure_ascii=False)}"


def _data_loss(loss: dict, discarded: list[dict], why: str) -> BackendRefusal:
    said = "".join(f"; not carried, {_said_discarded(row)}" for row in discarded)
    return _refuse("sp-migrate-data-loss", f"{why}{said} — nothing was written; --accept-loss "
                   "writes without them", loss=loss, discarded=discarded)


# The refusal code of each kind of problem that keeps a spec from moving, in the order the
# refusal takes its own.
PROBLEM_CODES = {"unreadable": "sp-migrate-unreadable", "frontmatter": "sp-migrate-frontmatter",
                 "leak": "sp-leak", "title": "sp-migrate-no-title",
                 "reference": "sp-migrate-unresolved-references",
                 "oversize": "sp-migrate-description-ceiling",
                 "dependencies": "sp-migrate-dependency-limit", "taken": "sp-git-id-taken"}
REWRITES = {"crlf": "CRLF line endings become LF",
            "local-path": "a path of this machine is written in its short form"}


def _problem(spec_id, kind: str, message: str) -> dict:
    return {"id": spec_id, "kind": kind, "message": message}


def landing(infos: list[dict], unreadable: list[dict], target, carry, *,
            tracker: bool) -> tuple[list[tuple[int, str, str]], list[dict], list[dict]]:
    """`(items, problems, rewritten)`: each spec as `(id, phase, text)` with the text the
    destination will hold, what keeps a spec from moving, and `[{id, kinds}]` for the text the
    destination converts. `carry` makes the document of one `info`."""
    items, rewritten = [], []
    problems = [_problem(u["id"], "unreadable", f"the source could not read it ({u['code']})")
                for u in unreadable]
    root = getattr(target, "repo_root", None) or getattr(target, "cwd", None)
    for info in infos:
        spec_id, kinds = int(info["id"]), []
        try:
            text = carry(info)
        except UnclosedFence:
            text = info["text"]
            problems.append(_problem(spec_id, "frontmatter", "its `---` frontmatter never closes"))
        else:
            if tracker and not str(parse_frontmatter(text).get("title") or "").strip():
                fix = shell_line(["cq", "specs", "title", str(spec_id), "<title>"])
                problems.append(_problem(spec_id, "title", f"it has no `title:` — `{fix}`"))
        if tracker and "\r\n" in text:
            text = text.replace("\r\n", "\n")
            kinds.append("crlf")
        clean, findings = guard_text(text, root)
        if clean != text:
            kinds.append("local-path")
        if findings:
            problems.append(_problem(spec_id, "leak", "it matches the leak gate: " + ", ".join(
                f"[{f.label}] at line {f.line}" for f in findings)))
        if kinds:
            rewritten.append({"id": spec_id, "kinds": kinds})
        items.append((spec_id, info["phase"], clean))
    return items, problems, rewritten


def _spec_refusal(problems: list[dict], **extra) -> BackendRefusal | None:
    """The refusal that names every spec that cannot move, or None when all of them can."""
    if not problems:
        return None
    found = {p["kind"] for p in problems}
    code = next(code for kind, code in PROBLEM_CODES.items() if kind in found)
    return _refuse(code, "specs that cannot move: " + "; ".join(
        f"spec {p['id']}: {p['message']}" for p in problems) + " — nothing was written",
        problems=problems, **extra)


def _spec_lines(report: dict) -> list[str]:
    return [f"  spec {p['id']} cannot move: {p['message']}" for p in report["problems"]] + [
        f"  spec {r['id']}: {'; '.join(REWRITES[k] for k in r['kinds'])}"
        for r in report["rewritten"]]


def migrate(source, target, source_namespace: dict, *, write: bool,
            thin_cards: bool = False, card_client=None, accept_loss: bool = False) -> dict:
    """Run (or preview) the move; returns the report `cmd_migrate` prints."""
    from quenching.specs import cards
    infos, unreadable = read_front(source)
    items, problems, rewritten = landing(infos, unreadable, target, reassemble, tracker=False)
    problems += [_problem(i, "taken", "the branch already holds another document under its id")
                 for i in target.import_conflicts(items)]
    provider = {"github": "github", "azure-boards": "azure-boards"}.get(source.name, "none")
    own = target.read_config()
    config = migration_config(source_namespace, own, provider)
    # A milestone, an objective or a project the branch already holds as an element is not
    # copied back as an entry.
    held = {key: {e["id"]: e for e in held_elements(target, kind)} for key, kind in ELEMENT_LISTS}
    discarded = _masked(merge_declared(source_namespace, own, held, config))
    differ = {row["key"] for row in discarded}
    # Only a key whose whole content the branch holds may leave the file.
    carried = {key for key, value in source_namespace.items() if key not in differ
               and (key in CARRIED_KEYS or config.get(key) == value)}
    open_ids = [i for i, phase, _ in items if phase == "plans"]
    report = {"ok": True, "from": source.name, "to": "git", "dryRun": not write,
              "count": len(items), "open": len(open_ids),
              "closed": len(items) - len(open_ids), "unreadable": unreadable,
              "problems": problems, "rewritten": rewritten,
              "ids": [i for i, _, _ in items], "branchConfig": config,
              "configChange": {"file": CONFIG_FILE, "set": {"backend": "git"},
                               "card": config["card"], "remove": sorted(carried),
                               "keep": sorted(set(source_namespace) - carried),
                               "note": "once the branch is pushed, remove from the specs "
                                       "namespace here only the keys under `remove`; those "
                                       "under `keep` hold content the branch does not"},
              "thinOpenCards": open_ids if thin_cards else []}
    loss = {"configEntries": len(discarded)} if discarded else {}
    if loss:
        report.update(loss=loss, discarded=discarded)
    rebuilt = [derive_info(i, text) for i, (_, _, text) in zip(infos, items)]
    changed = {r["id"] for r in rewritten}
    infos = [new if int(old["id"]) in changed else old for old, new in zip(infos, rebuilt)]
    refusal = _spec_refusal(problems)
    if refusal is None and loss and not accept_loss:
        refusal = _data_loss(loss, discarded, "the branch already holds a different value for "
                             "what the configuration file declares")
    if not write:
        moving = {i for i, _, _ in items}
        report["diffs"] = diff_fronts(infos, rebuilt) + [
            {"id": row["id"], "kind": "extra-in-target"} for row in target.list_specs()
            if int(row["id"]) not in moving]
        report["ok"] = not report["diffs"] and refusal is None
        return report
    if refusal:
        raise refusal
    report["written"] = target.import_specs(items, config=config)
    after, _ = read_front(target)
    report["diffs"] = diff_fronts(infos, after)
    report["identical"] = all(target.read_spec(i)[0]["text"] == t for i, _, t in items)
    report["ok"] = not report["diffs"] and report["identical"]
    report["cardErrors"] = []
    if thin_cards:
        client = card_client or cards.client_for_backend(source, source_namespace)
        by_id = {i["id"]: i for i in after}
        for spec_id in open_ids:
            try:
                client.update(cards.card_number(by_id[spec_id]), cards.card_state(by_id[spec_id]))
            except BackendRefusal as exc:
                report["cardErrors"].append({"id": spec_id, "message": exc.err.get("message")})
        report["ok"] = report["ok"] and not report["cardErrors"]
    return report


# -- `--to azure` / `--to github` -------------------------------------------- #
# A tracker allocates its own ids, so a spec's id changes. These helpers are pure: ordering,
# the id remap, and the document equality that tolerates the fields the backend stores natively.


class TrackerProfile(NamedTuple):
    """What differs between two tracker destinations: the `--to` value, the name a message
    shows, the backend the config change sets, the document ceiling (`None` when the
    backend spills an oversize body into parts of its own) and the most predecessor links
    one item holds (`None` when the backend states no cap)."""
    flag: str
    label: str
    backend: str
    ceiling: int | None
    link_limit: int | None = None


AZURE_PROFILE = TrackerProfile("azure", "Azure Boards", "azure-boards", AZ_DESCRIPTION_MAX)
GITHUB_PROFILE = TrackerProfile("github", "GitHub Issues", "github", None, GH_DEPENDENCY_LIMIT)

AZURE_REF_KEYS = ("epic", "parent")
_MEMBER_RE = re.compile(r"((?:^|\s)—\s*spec\s*:\s*#?)(\d+)(?=\s|—|$)",
                        re.IGNORECASE)


def _on_members(text: str, replace) -> str:
    """`text` with `replace` applied to each `— spec: #<id>` match outside a code block."""
    if not _MEMBER_RE.search(text):
        return text
    lines = text.split("\n")
    hidden = example_lines(lines)
    return "\n".join(line if n in hidden else _MEMBER_RE.sub(replace, line)
                     for n, line in enumerate(lines))


def azure_order(items: list[tuple[int, str, str]]) -> tuple[list[int], list[dict]]:
    """`(creation order, unresolved)`: dependencies before dependents, ties by source id.

    A numeric `dependsOn` the front does not hold, a spec waiting for itself, a dependency
    cycle and an epic member naming an absent id are `unresolved` — the write refuses on any.
    A non-numeric dependency (slug, `owner/repo#id`) is not this store's and is ignored."""
    ids = {spec_id for spec_id, _, _ in items}
    waits: dict[int, set[int]] = {}
    unresolved: list[dict] = []
    for spec_id, _, text in sorted(items):
        fm = parse_frontmatter(text)
        deps = set()
        for dep in deps_of(fm):
            if not dep.isdigit():
                continue
            if int(dep) == spec_id:
                unresolved.append({"id": spec_id, "kind": "self", "ref": int(dep)})
            elif int(dep) not in ids:
                unresolved.append({"id": spec_id, "kind": "missing", "ref": int(dep)})
            else:
                deps.add(int(dep))
        waits[spec_id] = deps
        members: list[int] = []
        _on_members(text, lambda m: members.append(int(m.group(2))) or m.group())
        unresolved += [{"id": spec_id, "kind": "missing-member", "ref": ref}
                       for ref in members if ref not in ids]
    order: list[int] = []
    pending = dict(waits)
    while pending:
        ready = sorted(i for i, deps in pending.items() if deps <= set(order))
        if not ready:
            unresolved += [{"id": i, "kind": "cycle", "ref": sorted(pending[i])}
                           for i in sorted(pending)]
            break
        order.append(ready[0])
        del pending[ready[0]]
    return order, unresolved


def remap_text(text: str, idmap: dict[int, int], *, members: bool = True) -> str:
    """The document with its structured id references moved onto the new ids: `dependsOn`,
    the `epic`/`parent` keys, and (with `members`) an epic's `— spec: #<id>` items. Prose is
    never touched. Always called on the SOURCE text, so a new id is never remapped twice."""
    fm = parse_frontmatter(text)
    deps = deps_of(fm)
    if any(d.isdigit() and int(d) in idmap for d in deps):
        text = set_frontmatter_key(text, "dependsOn", _flow(
            [str(idmap[int(d)]) if d.isdigit() and int(d) in idmap else d for d in deps]))
    for key in AZURE_REF_KEYS:
        value = str(fm.get(key) or "").strip().lstrip("#")
        if value.isdigit() and int(value) in idmap:
            text = set_frontmatter_key(text, key, str(idmap[int(value)]))
    if members:
        text = _on_members(text, lambda m: m.group(1) + str(idmap.get(int(m.group(2)),
                                                                      m.group(2))))
    return text


_UNRESOLVED = {"self": "it waits for itself", "missing": "it waits for spec {ref}, which the "
               "source does not hold", "cycle": "it waits in a cycle for {ref}",
               "missing-member": "it lists spec {ref} as a member, which the source does not hold"}


def _norm(value):
    return None if value in (None, "", []) else (
        [str(v) for v in value] if isinstance(value, list) else str(value))


def document_matches(expected: str, info: dict) -> bool:
    """Whether the item read back holds the expected document: the body with the natively
    stored keys stripped, and those keys compared as values, since the tracker keeps them
    in fields of its own."""
    held, want = info["frontmatter"], parse_frontmatter(expected)
    same_body = (strip_frontmatter_keys(info["text"], FIELD_KEYS).strip()
                 == strip_frontmatter_keys(expected, FIELD_KEYS).strip())
    if set(_norm(held.get("tags")) or ()) != set(_norm(want.get("tags")) or ()):
        return False                    # a tracker keeps labels in an order of its own
    return same_body and all(_norm(held.get(k)) == _norm(want.get(k))
                             for k in FIELD_KEYS if k != "tags")


def _refuse(code: str, message: str, **extra) -> BackendRefusal:
    return BackendRefusal({"code": code, "exit": 2, "message": message, **extra})


def migrate_to_azure(source, target, *, write: bool, accept_loss: bool = False) -> dict:
    """The move of a git store onto Azure Boards — `migrate_to_tracker` with its profile."""
    return migrate_to_tracker(source, target, AZURE_PROFILE, write=write,
                              accept_loss=accept_loss)


def migrate_to_github(source, target, *, write: bool, accept_loss: bool = False) -> dict:
    """The move of a git store onto GitHub Issues — `migrate_to_tracker` with its profile."""
    return migrate_to_tracker(source, target, GITHUB_PROFILE, write=write,
                              accept_loss=accept_loss)


# The kinds of `loss`, in the order they are said, with the words for them.
LOSS_KINDS = {"steps": "human steps", "artifacts": "spec artifacts", "handoffs": "loose handoffs",
              "contributions": "contributions to key results", "okrRecords": "`okr` records",
              "notes": "notes", "readMarks": "read marks",
              "events": "activity events (expected in every migration)",
              "claims": "live claims", "claimsUnread": "claim refs nobody could read",
              "unreadableElements": "unreadable elements", "other": "other files",
              "configEntries": "configuration entries held with another value",
              "unreadableConfig": "unreadable branch configuration"}


def _lines(text: str) -> int:
    return sum(1 for line in text.split("\n") if line.strip())


def _contributions(text: str) -> int:
    try:
        rows = json.loads(text)["contributions"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return 0
    return len(rows) if isinstance(rows, list) else 0


def left_behind(source, infos: list[dict]) -> dict[str, int]:
    """`{kind: count}` of what `source` holds and no tracker keeps; the kinds that are zero are
    left out. The elements and the configuration are not counted here: they are printed for the
    configuration file. A file nothing here knows is counted as `other`, never passed over."""
    loss = dict.fromkeys(LOSS_KINDS, 0)
    store_files = getattr(source, "store_files", None)
    logs = f"{elements.ELEMENTS_ROOT}/_"
    for path, text in (store_files() if store_files else {}).items():
        owner, _, name = path.removeprefix(f"{elements.ELEMENTS_ROOT}/").partition("/")
        if elements.ident_of("step", path):
            loss["steps"] += 1          # no tracker holds one, and nothing prints it
            continue
        if elements.is_element_path(path):
            continue
        if path.startswith(f"{logs}notes/"):
            loss["notes"] += len(notes.parse_notes([text])) + notes.skipped_lines([text])
        elif path.startswith(f"{logs}reads/"):
            loss["readMarks"] += _lines(text)
        elif activity.is_event_path(path):
            loss["events"] += _lines(text)
        elif not path.startswith(f"{elements.ELEMENTS_ROOT}/"):
            loss["other"] += 1
        elif owner == "_handoffs":
            loss["handoffs"] += 1
        elif owner.isdigit() and name == okrs.ARTIFACT and _contributions(text):
            loss["contributions"] += _contributions(text)
        elif owner.isdigit():
            loss["artifacts"] += 1
        else:
            loss["other"] += 1
    loss["okrRecords"] = sum("okr" in info["frontmatter"] for info in infos)
    for _, kind in ELEMENT_LISTS:
        try:
            loss["unreadableElements"] += len(source.list_elements(kind)[1])
        except BackendRefusal as exc:
            if exc.err.get("code") != "sp-element-unsupported":
                raise
    root = getattr(source, "repo_root", None)
    if root:
        snap = claims.snapshot(root, max_age=0)
        if not snap["available"]:
            loss["claimsUnread"] = 1
        phases = {str(i["id"]): i["phase"] for i in infos}
        loss["claims"] = sum(
            claims.view(lease, "", snap["at"], phases[ident] == "archive")["live"]
            for ident, lease in snap["leases"].items() if ident in phases)
    return {kind: count for kind, count in loss.items() if count}


def _said_loss(loss: dict[str, int]) -> str:
    return ", ".join(f"{count} {LOSS_KINDS[kind]}" for kind, count in loss.items())


# The link lists of a project that hold spec ids; `milestones` holds milestone ids, and neither
# a milestone nor an objective holds a spec id.
PROJECT_SPEC_LINKS = ("epics", "specs")


def remap_projects(projects: list, idmap: dict[int, int]) -> tuple[list, list[dict]]:
    """`(projects, dropped)`: each project's spec links on the new ids. A link `idmap` does not
    hold is left out and named in `dropped`, never passed on: the same number is another spec in
    the destination. `history` stays as written, a record of the old ids."""
    out, dropped = [], []
    for project in projects:
        if not isinstance(project, dict):
            out.append(project)
            continue
        item = dict(project)
        for field in PROJECT_SPEC_LINKS:
            held = item.get(field)
            if held is None:
                continue
            new: list[str] = []
            for value in held if isinstance(held, list) else [held]:
                ref = str(value).strip().removeprefix("#")
                if isinstance(held, list) and ref.isdigit() and int(ref) in idmap:
                    new.append(str(idmap[int(ref)]))
                else:
                    dropped.append({"project": item.get("id"), "field": field, "ref": ref})
            item[field] = list(dict.fromkeys(new))
        out.append(item)
    return out, dropped


def _link_projects(report: dict, idmap: dict[int, int], note: str) -> None:
    """Move the printed `specs.projects` onto `idmap`, and say in the report what became of the
    links. Nothing when the move carries no project that links a spec."""
    specs = report["configChange"].get("specs") or {}
    projects = specs.get("projects")
    if not isinstance(projects, list) or not any(
            isinstance(p, dict) and any(p.get(f) for f in PROJECT_SPEC_LINKS) for p in projects):
        return
    specs["projects"], dropped = remap_projects(projects, idmap)
    report["projectLinks"] = {"note": note, "dropped": dropped}


def links_match(expected: str, target, new_id: int) -> bool:
    """Whether the destination's native predecessor links equal the expected `dependsOn`.
    A destination without `predecessor_links` has nothing to read back, so it matches."""
    read_links = getattr(target, "predecessor_links", None)
    if read_links is None:
        return True
    want = sorted(azure_predecessor_ids(parse_frontmatter(expected), new_id))
    return list(read_links(new_id)) == want


def _failure(spec_id, stage: str, exc: BaseException) -> dict:
    """The report's `failed` entry for whatever stopped a write."""
    if isinstance(exc, KeyboardInterrupt):
        code, message = "sp-migrate-interrupted", f"the run was interrupted ({exc or 'SIGINT'})"
    elif isinstance(exc, BackendRefusal):
        # `cause` is what failed, without what the backend adds for the person who ran `new`.
        code, message = exc.err.get("code"), exc.err.get("cause") or exc.err.get("message")
    else:
        code, message = "sp-migrate-unexpected", _masked(f"{type(exc).__name__}: {exc}")
    return {"id": spec_id, **({"stage": stage} if stage == "verify" else {}),
            "code": code, "message": message}


# How far the destination's clock may trail this machine's when an item is looked up by title.
_CLOCK_SLACK = timedelta(minutes=5)


def _uncertain(target, spec_id: int, text: str, since: datetime, idmap: dict,
               look: bool) -> dict:
    """The `uncertain` entry: the spec whose item may exist, its title, how a person looks for
    it and, with `look`, the items the destination already answers by that title, as
    candidates. It only reads."""
    title = hybrid_project(strip_frontmatter_keys(text, FIELD_KEYS))[1]
    out = {"spec": spec_id, "title": title}
    command = getattr(target, "find_command", None)
    if command:
        out["find"] = command(title)
    find = getattr(target, "find_created", None)
    if look and find:
        try:
            out["candidates"] = [n for n in find(title, since - _CLOCK_SLACK)
                                 if n not in idmap.values()]
        except KeyboardInterrupt:
            out["lookupFailed"] = "interrupted"
        except Exception as exc:       # the answer must still list what was created
            out["lookupFailed"] = _failure(spec_id, "create", exc)["message"]
    return out


def migrate_to_tracker(source, target, profile: TrackerProfile, *, write: bool,
                       declared=None, accept_loss: bool = False, on_created=None) -> dict:
    """Run (or preview) the move of a git store onto the tracker `profile` names; returns
    the report.

    `declared` is the repository file's `specs.projects`, for a list the branch does not hold.

    Creates through the destination's own `create_spec`, in dependency order, so every
    predecessor link is born with its item. `on_created(old, new)` is told each pair as it
    happens. Once the creations start nothing escapes, an interruption included: the report
    holds every pair created and what stopped the run. Raises `BackendRefusal` (nothing written) on a
    non-empty destination, an unreadable spec, an unresolvable reference or a document over
    the profile's ceiling; the dry run reports the same conditions instead.

    What the store holds and no tracker keeps is counted in `loss`; the write refuses while it
    is not empty, unless `accept_loss` acknowledges it. The `okr` record never moves: its
    evidence stays in the store."""
    infos, unreadable = read_front(source)
    loss = left_behind(source, infos)
    items, problems, rewritten = landing(
        infos, unreadable, target, lambda i: drop_frontmatter_record(reassemble(i), "okr"),
        tracker=True)
    docs = {spec_id: (phase, text) for spec_id, phase, text in items}
    order, unresolved = azure_order(items)
    oversize = [i for i, _, text in items
                if profile.ceiling is not None and len(text) > profile.ceiling]
    # Checked up front like the ceiling: a cap the destination refuses mid-batch would leave
    # the predecessors created and the dependent spec missing.
    overlinked = [i for i, _, text in items if profile.link_limit is not None
                  and len(azure_predecessor_ids(parse_frontmatter(text), i)) > profile.link_limit]
    problems += [_problem(u["id"], "reference", _UNRESOLVED[u["kind"]].format(ref=u["ref"]))
                 for u in unresolved]
    problems += [_problem(i, "oversize", f"it is over the {profile.ceiling} characters of a "
                          "description") for i in oversize]
    problems += [_problem(i, "dependencies", f"it waits on more than {profile.link_limit} specs, "
                          f"which {profile.label} cannot link") for i in overlinked]
    occupied = len(target.list_specs())
    open_count = sum(1 for _, phase, _ in items if phase == "plans")
    report = {"ok": True, "from": source.name, "to": target.name, "dryRun": not write,
              "count": len(items), "open": open_count, "closed": len(items) - open_count,
              "unreadable": unreadable, "problems": problems, "rewritten": rewritten,
              "order": order, "idMap": {},
              "unresolved": unresolved, "oversize": oversize, "occupied": occupied,
              "configChange": {"file": CONFIG_FILE, "set": {"backend": profile.backend},
                               "note": "apply once the equality holds; the git store is "
                                       "left untouched and the id map above is the only "
                                       "record of the old ids"}}
    if profile.link_limit is not None:
        report["overlinked"] = overlinked
    # A tracker holds no elements: the milestones, the objectives and the projects move into the
    # configuration file the human edits, their text and `history` with them.
    for key, kind in ELEMENT_LISTS:
        held = held_elements(source, kind)
        listed = source.read_config().get(key) if hasattr(source, "read_config") else None
        if key == "projects" and listed is None:
            listed = declared
        # A declared project links specs by id, so its list moves even with no element.
        if held or (key == "projects" and isinstance(listed, list) and listed):
            report["configChange"].setdefault("specs", {})[key] = unite(listed, held)
    # Every other key the branch declares is in effect only there, so it is to be copied too.
    # The card keys alone are not: a tracker holds the spec itself.
    branch = source.read_config() if hasattr(source, "read_config") else {}
    for key, value in branch.items():
        if key not in CARD_KEYS:
            report["configChange"].setdefault("specs", {}).setdefault(key, value)
    if any(key in branch for key in CARD_KEYS):
        report["configChange"]["notCarried"] = sorted(k for k in CARD_KEYS if k in branch)
    repo_root = getattr(source, "repo_root", None)
    own_document = (repository_document(repo_root)[0] if repo_root else None) or {}
    outside = repository_specs(repo_root) if repo_root else {}
    document = source.config_document() if hasattr(source, "config_document") else {}
    discarded = []
    if document is None:
        loss["unreadableConfig"] = 1
    else:
        top = {}
        for key, value in document.items():
            if key in ("specs", "backend"):
                continue
            if key in own_document and own_document[key] != value:
                discarded.append({"key": key, "values": value})    # the file's stays
            else:
                top[key] = value
        if top:
            report["configChange"]["topLevel"] = top
    # An element speaks over the listed entry of its id: what only the entry said is named.
    held_by_key = {key: {e["id"]: e for e in held_elements(source, kind)}
                   for key, kind in ELEMENT_LISTS}
    for key, held in held_by_key.items():
        listed = branch.get(key, declared if key == "projects" else None)
        discarded += [{"key": key, "id": _ident(e), "values": e}
                      for e in (listed if isinstance(listed, list) else [])
                      if _ident(e) in held and not _covered(e, held[_ident(e)])]
    # The printed block replaces each of its keys in the file: what the file holds there and the
    # block does not is added to it, or named where the block already says otherwise.
    printed = report["configChange"].get("specs") or {}
    replaced = {k: v for k, v in outside.items() if k in printed}
    discarded += [row for row in merge_declared(replaced, dict(printed), held_by_key, printed,
                                                keys=replaced) if row not in discarded]
    discarded = _masked(discarded)
    # Only the git store reads this key, so a tracker shows none after the move.
    if "artifactLanguage" in printed or "artifactLanguage" in outside:
        report["configChange"]["notRead"] = ["artifactLanguage"]
    personal = personal_only(repo_root, branch, held_by_key) if repo_root else []
    if personal:
        report["personalLayer"] = personal
    if discarded:
        loss["configEntries"] = len(discarded)
        report["discarded"] = discarded
    if loss:
        report["loss"] = loss
    if occupied:
        refusal = _refuse("sp-migrate-target-not-empty", f"the {profile.label} destination already "
                          f"lists {occupied} spec(s); a tracker create is not idempotent, so a "
                          "re-run would duplicate them — nothing was written")
    else:
        refusal = _spec_refusal(problems, **({"unresolved": unresolved} if unresolved else {}))
    if refusal is None and loss and not accept_loss:
        refusal = _data_loss(loss, discarded, f"{profile.label} cannot hold {_said_loss(loss)} "
                             "(the git store is left untouched)")
    if not write:
        # The ids stay the store's own here; only the links to no spec of it are left out.
        _link_projects(report, {i: i for i, _, _ in items},
                       "the spec ids in `specs.projects` are the git store's: --write "
                       "renumbers them by the id map")
        report["diffs"] = []
        report["ok"] = refusal is None
        return report
    if refusal:
        raise refusal
    idmap: dict[int, int] = {}
    created: dict[int, str] = {}
    report["idMap"] = idmap
    current, stage = None, "create"

    def record(old: int, new: int) -> None:
        idmap[old] = new
        report["created"] = len(idmap)
        if on_created:
            on_created(old, new)

    report["created"] = 0
    since = datetime.now(timezone.utc)
    try:
        for current in order:
            phase, text = docs[current]
            created[current] = remap_text(text, idmap, members=False)
            target.created_item = None
            locator = target.create_spec(phase, created[current])
            record(current, int(re.search(r"(\d+)/?$", locator).group(1)))
        stage = "rewrite"
        for current in order:
            expected = remap_text(docs[current][1], idmap)
            if expected != created[current]:
                info, _ = target.read_spec(idmap[current])
                target.write_spec(info, expected)
        _link_projects(report, idmap, "the spec ids in `specs.projects` are the new ones")
        stage = "verify"
        # The read-back is requests too: a refusal here keeps the report, whose id map is the
        # only record of the old ids once the items exist.
        left, right, mismatched, unlinked = [], [], [], []
        for current in order:
            phase, text = docs[current]
            expected = remap_text(text, idmap)
            new = idmap[current]
            left.append(derive_info({"id": new, "phase": phase}, expected))
            info, _ = target.read_spec(new)
            right.append(info)
            if info is None or not document_matches(expected, info):
                mismatched.append(current)
            if info is not None and not links_match(expected, target, new):
                unlinked.append(current)
        report["diffs"] = [{**d, "sourceId": next(k for k, v in idmap.items() if v == d["id"])}
                           for d in diff_fronts(left, [r for r in right if r])]
    except (KeyboardInterrupt, Exception) as exc:
        report.update(ok=False, failed=_failure(current, stage, exc))
        if isinstance(exc, KeyboardInterrupt):
            report["interrupted"] = True
        if stage == "create" and current not in idmap:
            # The destination keeps the number of an item it created and could not finish.
            item = getattr(target, "created_item", None)
            refused = isinstance(exc, BackendRefusal)
            if item and item not in idmap.values():
                record(current, item)
                report["failed"].update(incomplete=item, message=(
                    f"{report['failed']['message']} — item #{item} was created but is not "
                    "finished (a part, its type, state or a link may be missing); delete every "
                    "item listed here in the destination, then run the migration again"))
            elif not refused or exc.err.get("createUnknown"):
                report["uncertain"] = _uncertain(target, current, docs[current][1], since,
                                                 idmap, look=refused)
                if report["uncertain"].get("lookupFailed") == "interrupted":
                    report["interrupted"] = True
        if stage != "verify":
            if len(idmap) == len(order):
                _link_projects(report, idmap, "the spec ids in `specs.projects` are the new ones")
            elif (report["configChange"].get("specs") or {}).pop("projects", None) is not None:
                report["projectLinks"] = {"note": "`specs.projects` is not printed: the run "
                                                  "stopped before every spec had a new id",
                                          "dropped": []}
        return report
    report["identical"] = not mismatched
    report["mismatched"] = mismatched
    report["unlinked"] = unlinked
    report["ok"] = not report["diffs"] and not mismatched and not unlinked
    return report


def takes_effect(root: str, backend: str) -> str | None:
    """Why `{"backend": backend}` in the configuration file would not select it in this
    repository, or None. The provider of `origin` wins over the declared backend, which only
    speaks for an SSH alias of its own shape."""
    chosen, host = detect_provider(root)
    if chosen is None and host is not None:
        chosen = declared_provider(origin_remote(root), backend)
    if chosen == backend:
        return None
    if chosen:
        return (f"the `origin` remote selects `{chosen}`, and the remote's provider wins over "
                "the declared backend")
    return ("`origin` names no supported provider, so the next command would refuse "
            "`sp-provider-unknown`")


def _read_store(source, profile: TrackerProfile) -> dict | None:
    """The preconditions of a tracker move, for the dry run and the write alike: the printed
    configuration would take effect, the remote was read now and no conflict is open. Returns
    what the run started from, `{"view", "unsent", "elements"}`; None for a source with no remote."""
    fetched_view = getattr(source, "fetched_view", None)
    if fetched_view is None:
        return None
    why = takes_effect(source.repo_root, profile.backend)
    if why:
        raise _refuse("sp-migrate-config-no-effect", f'`{{"backend": "{profile.backend}"}}` '
                      f"would have no effect in this repository: {why} — nothing was written")
    try:
        held = fetched_view()
    except BackendRefusal as exc:
        exc.err["message"] += " — a migration reads the remote first, so nothing was written"
        raise
    if held["conflicts"]:
        refusal = conflict_refusal(held["conflicts"])
        refusal.err["message"] += "\nNothing was migrated."
        raise refusal
    unsent = source.pending_state()
    if unsent:
        unsent = {k: unsent[k] for k in ("specs", "artifacts", "since")}
    return {"view": held["view"], "unsent": unsent, "elements": _masked(held["elements"])}


def _reread_store(source, started: dict, report: dict) -> None:
    """Read the remote again after the creations: a store that changed meanwhile, or that cannot
    be read, leaves the equality unproved."""
    try:
        now = source.fetched_view()
    except BackendRefusal as exc:
        report["ok"] = False
        report["recheck"] = {"code": exc.err.get("code"), "message": exc.err.get("message")}
        return
    delta = store_delta(started["view"], now["view"], tuple(c["id"] for c in now["conflicts"]))
    if delta["specs"] or delta["files"]:
        report["ok"] = False
        report["changedDuringRun"] = delta


def _store_lines(report: dict) -> list[str]:
    lines = []
    unsent = report.get("unsent")
    if unsent:
        what = [f"spec(s) {', '.join(map(str, unsent['specs']))}"] if unsent["specs"] else []
        what += [f"artifact(s) {', '.join(unsent['artifacts'])}"] if unsent["artifacts"] else []
        lines.append("  unsent: this clone holds writes never sent to the remote, read as they "
                     f"stand here: {'; '.join(what) or 'the configuration'}")
    lines += [f"  warning: {said_element_conflict(c)}"
              for c in report.get("elementConflicts", [])]
    changed = report.get("changedDuringRun")
    if changed:
        said = [f"spec {c['id']} {c['change']}" for c in changed["specs"]] + changed["files"]
        lines.append("  the store changed during the run, so what was created is not equal to "
                     "it: " + "; ".join(said))
    if report.get("recheck"):
        lines.append("  the store could not be read again, so the equality is not proved: "
                     + report["recheck"]["message"])
    return lines


def _uncertain_lines(entry: dict) -> list[str]:
    lines = [f"  spec {entry['spec']} \"{entry['title']}\" was being created when the run "
             "stopped: the destination MAY hold an item for it"]
    if entry.get("candidates"):
        lines.append("    candidate(s) with that title, created since the run began (check "
                     "before acting): " + ", ".join(f"#{n}" for n in entry["candidates"]))
    elif "candidates" in entry:
        lines.append("    no item with that title was found; it may still be appearing")
    if entry.get("lookupFailed"):
        lines.append(f"    the destination could not be searched: {entry['lookupFailed']}")
    if entry.get("find"):
        lines.append(f"    look for it with: {entry['find']}")
    return lines


def _loss_lines(report: dict, args) -> list[str]:
    if not report.get("loss"):
        return []
    lines = ["  left behind: " + ", ".join(
        f"{LOSS_KINDS[kind]}: {count}" for kind, count in report["loss"].items())]
    lines += [f"  not carried, {_said_discarded(row)}" for row in report.get("discarded", [])]
    if not args.write and not getattr(args, "accept_loss", False):
        lines.append("  --write refuses while anything would be lost; --accept-loss "
                     "acknowledges it")
    return lines


_STOPS = (signal.SIGINT, signal.SIGTERM)


def _ignore_stops() -> None:
    if threading.current_thread() is threading.main_thread():
        for number in _STOPS:
            signal.signal(number, signal.SIG_IGN)


@contextlib.contextmanager
def _interruptible():
    """SIGINT and SIGTERM raise `KeyboardInterrupt` once; later ones are ignored, so the answer
    that says what was created is written whole."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(number, _frame):
        _ignore_stops()
        raise KeyboardInterrupt(signal.Signals(number).name)

    held = {number: signal.signal(number, stop) for number in _STOPS}
    try:
        yield
    finally:
        for number, handler in held.items():
            signal.signal(number, handler)


def _say_created(old: int, new: int) -> None:
    print(f"created: {old} -> {new}", file=sys.stderr, flush=True)


def _cmd_migrate_tracker(args, root: str, out: Emitter, cfg: dict, profile: TrackerProfile,
                         open_target) -> int:
    if cfg.get("backend") != "git":
        return out.emit_err(args.json, {
            "code": "sp-migrate-source-not-git", "exit": 2, "backend": cfg.get("backend"),
            "message": f"`--to {profile.flag}` moves the `git` store onto {profile.label}; "
                       "this repository's backend is not `git`"})
    if args.thin_open_cards:
        return out.emit_err(args.json, {
            "code": "sp-migrate-thin-git-only", "exit": 2,
            "message": "--thin-open-cards belongs to `--to git`; there is no card to thin here"})
    source, err = open_git_backend(root)
    if err:
        return out.emit_err(args.json, err)
    with _interruptible():
        return _move(args, root, out, profile, source, open_target)


def _move(args, root: str, out: Emitter, profile: TrackerProfile, source, open_target) -> int:
    """The interruptible part of a tracker move: the reads, the writes and the answer."""
    report = None
    try:
        started = _read_store(source, profile)
        target, err = open_target(root)
        if err:
            return out.emit_err(args.json, err)
        report = migrate_to_tracker(source, target, profile, write=args.write,
                                    declared=repository_specs(root).get("projects"),
                                    accept_loss=getattr(args, "accept_loss", False),
                                    on_created=_say_created)
        if started:
            if started["unsent"]:
                report["unsent"] = started["unsent"]
            if started["elements"]:
                report["elementConflicts"] = started["elements"]
            if args.write and not report.get("interrupted"):
                _reread_store(source, started, report)
    except BackendRefusal as exc:
        return out.emit_err(args.json, exc.err)
    except KeyboardInterrupt as exc:
        if report is None:
            _ignore_stops()
            return out.emit_err(args.json, {
                "code": "sp-migrate-interrupted", "exit": 1,
                "message": f"the run was interrupted ({exc or 'SIGINT'}) before anything was "
                           "created"})
        if args.write:
            report["ok"] = False
            report["recheck"] = {"code": "sp-migrate-interrupted",
                                 "message": "the run was interrupted"}
    _ignore_stops()
    if args.write and not report["ok"]:
        # The instruction to switch backends is for a move that was proved.
        for key in ("set", "note"):
            report["configChange"].pop(key, None)
    report["configChange"]["file"] = _config_file(root)
    if args.json:
        out.emit(True, report, "")
        return 0 if report["ok"] else 1
    verb = "migrated" if args.write else "dry run — would migrate"
    made = report.get("created", 0)
    count = f"{made} of {report['count']}" if args.write and made < report["count"] \
        else str(report["count"])
    lines = [f"{verb} {count} specs ({report['open']} open, {report['closed']} "
             f"archived{' in the source' if ' of ' in count else ''}) from the `quenching` "
             f"branch to {profile.label}"]
    lines += _store_lines(report)
    lines += _loss_lines(report, args)
    lines += _personal_lines(report)
    lines += _spec_lines(report)
    if report["occupied"]:
        lines.append(f"  destination already lists {report['occupied']} spec(s)")
    if report.get("failed"):
        lines.append(f"  FAILED at {report['failed']['id']}: {report['failed']['message']}")
    lines += [f"  {old} -> {new}" for old, new in report["idMap"].items()]
    incomplete = (report.get("failed") or {}).get("incomplete")
    if incomplete:
        lines.append(f"  incomplete: spec {report['failed']['id']} -> {incomplete} exists in "
                     "the destination but is not finished")
    if "uncertain" in report:
        lines += _uncertain_lines(report["uncertain"])
    if args.write and not report["ok"] and report["idMap"]:
        lines.append("  the items above already exist in the destination; a new run refuses a "
                     "destination that is not empty")
    lines += [f"  diff: {d['sourceId']} -> {d['id']} {d['kind']} {d.get('fields', '')}"
              for d in report.get("diffs", [])]
    lines += [f"  document differs: {i}" for i in report.get("mismatched", [])]
    lines += [f"  dependencies differ: {i}" for i in report.get("unlinked", [])]
    if args.write:
        lines.append("equality: " + ("every item read back equals its source modulo id"
                                     if report["ok"] else "not proved"))
    if report.get("projectLinks"):
        lines.append(f"  projects: {report['projectLinks']['note']}")
        lines += [f"  project {d['project']}: `{d['field']}` link to {d['ref']} names no spec "
                  "that moves; left out" for d in report["projectLinks"]["dropped"]]
    change = report["configChange"]
    if "set" not in change:
        lines.append(f"no change to {change['file']} is printed: the move did not fully succeed")
    else:
        lines.append(f"apply in {change['file']}: " + json.dumps(change["set"]))
        if change.get("specs"):
            lines.append("  and under `specs`: " + json.dumps(change["specs"],
                                                             ensure_ascii=False))
        if change.get("topLevel"):
            lines.append("  and at the top level of that file: "
                         + json.dumps(change["topLevel"], ensure_ascii=False))
    if change.get("notCarried"):
        lines.append(f"  not carried, a tracker holds the spec itself: "
                     f"{', '.join(change['notCarried'])}")
    if change.get("notRead"):
        lines.append(f"  {', '.join(change['notRead'])}: read only on the git store, so "
                     "`cq specs config` shows none after the move")
    if not args.write:
        lines.append("nothing was written — pass --write to create the work items")
    out.emit(False, report, "\n".join(lines))
    return 0 if report["ok"] else 1


def _config_file(root: str) -> str:
    """The configuration file this repository is actually read from, repo-relative: the legacy
    `.claude/quenching.json` while it exists, else the `.agents/` home."""
    repo = find_repo_root(root)
    return os.path.relpath(config_path(repo), repo)


def cmd_migrate(args, root: str, out: Emitter) -> int:
    cfg = load_config(root)
    if not getattr(args, "to", None):
        return out.emit_err(args.json, {
            "code": "sp-local-backend-removed", "exit": 2,
            "backend": cfg.get("provider") or cfg.get("backend"),
            "message": "no destination given: `--to git` moves the specs of "
                       "a tracker backend onto the `quenching` branch (the removed local "
                       "files backend has no migration)"})
    if args.to == "azure":
        return _cmd_migrate_tracker(args, root, out, cfg, AZURE_PROFILE, open_azure_backend)
    if args.to == "github":
        return _cmd_migrate_tracker(args, root, out, cfg, GITHUB_PROFILE, open_github_backend)
    if cfg.get("backend") == "git":
        return out.emit_err(args.json, {
            "code": "sp-migrate-already-git", "exit": 2,
            "message": "the repository already uses the `git` store; there is no tracker "
                       "front to migrate from"})
    if args.thin_open_cards and not args.write:
        return out.emit_err(args.json, {
            "code": "sp-migrate-thin-needs-write", "exit": 2,
            "message": "--thin-open-cards rewrites tracker items and only runs with --write"})
    source, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    target, err = open_git_backend(root)
    if err:
        return out.emit_err(args.json, err)
    try:
        report = migrate(source, target, dict(repository_specs(root)),
                         write=args.write, thin_cards=args.thin_open_cards,
                         accept_loss=getattr(args, "accept_loss", False))
    except BackendRefusal as exc:
        return out.emit_err(args.json, exc.err)
    report["configChange"]["file"] = _config_file(root)
    held = {key: {e["id"]: e for e in held_elements(target, kind)} for key, kind in ELEMENT_LISTS}
    personal = personal_only(root, target.read_config(), held)
    if personal:
        report["personalLayer"] = personal
    if args.json:
        out.emit(True, report, "")
        return 0 if report["ok"] else 1
    verb = "migrated" if args.write else "dry run — would migrate"
    lines = [f"{verb} {report['count']} specs ({report['open']} open, {report['closed']} "
             f"archived) from {report['from']} to the `quenching` branch"]
    lines += _spec_lines(report)
    lines += [f"  diff: {d['id']} {d['kind']} {d.get('fields', '')}" for d in report["diffs"]]
    lines += [f"  card error: {e['id']}: {e['message']}" for e in report.get("cardErrors", [])]
    lines.append("equality: " + ("list --json matches the source modulo locator"
                                 if not report["diffs"]
                                 else f"{len(report['diffs'])} difference(s)"))
    lines.append(f"apply in {report['configChange']['file']}: " + json.dumps(report["configChange"]["set"])
                 + f" (card: {json.dumps(report['configChange']['card'])})")
    lines += _loss_lines(report, args)
    lines += _personal_lines(report)
    lines += [f"  {word}: {', '.join(report['configChange'][word])}"
              for word in ("remove", "keep") if report["configChange"][word]]
    mine, theirs = (side.get("artifactLanguage")
                    for side in (repository_specs(root), target.read_config()))
    if mine and theirs and mine != theirs:
        lines.append(f"  artifactLanguage: the branch says {json.dumps(_masked(theirs))} and the "
                     f"file {json.dumps(_masked(mine))}; the branch's wins")
    if not args.write:
        lines.append("nothing was written — pass --write to commit the batch")
    out.emit(False, report, "\n".join(lines))
    return 0 if report["ok"] else 1
