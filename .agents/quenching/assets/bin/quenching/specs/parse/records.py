"""The frontmatter records a spec may carry, and the native tag surface they project
onto — the `spec:` rendering, what the document itself declared, and the catalogue check.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import re
from functools import lru_cache

from quenching.common.frontmatter import (
    BLOCK_SCALAR_RE,
    _split_comment,
    is_list_item,
    parse_frontmatter,
    split_key,
    sub_key_name,
)
from quenching.specs.schema import load_schema

# Records once stamped as a bare date (`approved: 2026-07-27`); archived specs still carry them.
DATED_RECORDS = ("approved", "refined", "reviewed")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# What a record key may hold and still hold nothing. `null` is not here: the reader returns the word.
_NOTHING = ("", "{}", "{ }", '""', "''")


def record_keys(schema: dict | None = None) -> list[str]:
    """The optional frontmatter records, in the schema's declared order.

    Read from the schema rather than listed here, so adding a record is a schema edit and
    never also a code edit — and so `status` cannot surface a different set than `validate`
    and the templates describe."""
    fmspec = (schema or load_schema()).get("frontmatter", {})
    return [k for k in fmspec.get("records", {}) if k != "note"] \
        or list(fmspec.get("optional", []))


def spec_records(fm: dict, schema: dict | None = None) -> dict:
    """Every declared record this spec actually carries, `None` where it does not.

    Reading the frontmatter top to bottom narrates the spec's history in order, so the
    order here is the schema's, not the file's."""
    return {k: (fm.get(k) or None) for k in record_keys(schema)}


# `parse_frontmatter` answers with its last copy of a key and skips a line it cannot place, so a
# filled dict is not proof that the document's record was read. The functions down to
# `record_defect` read the lines themselves (spec 2519).


def _fields(name: str | None) -> list[str]:
    spec = load_schema().get("frontmatter", {}).get("records", {}).get(name)
    return (spec.get("fields") or []) if isinstance(spec, dict) else []


def _block(text: str) -> tuple[list[str], list[str]]:
    """The lines `parse_frontmatter` reads, and the ones above the first `## ` heading that it does
    not: a fence broken, moved or never closed leaves records there."""
    lines = text.splitlines()
    end = next((i for i, ln in enumerate(lines) if ln.startswith("## ")), len(lines))
    close = None
    if text.startswith("---") and lines[0].strip() == "---":
        close = next((i for i, ln in enumerate(lines) if i and ln.strip() == "---"), None)
    if close is None:
        return [], lines[:end]
    return lines[1:close], lines[close + 1:end]


def _entries(body: list[str]) -> list[tuple[str | None, str, list[str]]]:
    """`(line, value, lines beneath)` per unindented line, blanks and comments dropped; a `- item`
    is beneath its key at any indent. Indented lines above the first one come under a None line."""
    out: list[tuple[str | None, str, list[str]]] = [(None, "", [])]
    for line in body:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1] in (" ", "\t") or is_list_item(line):
            out[-1][2].append(line)
        else:
            out.append((line, line.partition(":")[2].strip(), []))
    return out


def _head(line: str) -> str:
    """The key a TOP-LEVEL line names, by the reader's rule; the text before the first colon for a
    line that opens none. A record's sub-key is `sub_key_name`'s."""
    found = split_key(line.strip())
    return found[0] if found else line.partition(":")[0].strip()


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _misnamed(line: str, value: str, run: list[str], name: str) -> bool:
    """An unindented line that is the record under a spelling the reader does not take: `"branch":`,
    `Branch:`, `branch {…}`, `branch plan/x`. Indentation is what continues a value, so an
    unindented line is never another key's prose."""
    m = re.match(rf"""["']?{re.escape(name)}["']?(?![\w-])\s*(.*)""", line, re.IGNORECASE)
    if not m:
        return False
    if m.group(1).startswith(":"):
        return bool(run) or _split_comment(value)[0] not in _NOTHING
    return m.group(1)[:1] in ("{", "[", "=") or ":" not in line


def _shaped(held: str, below: str, name: str) -> bool:
    """Whether a value is the record's own form, a map or a field on the line beneath: what tells it
    from prose that only opens with the same word."""
    return (held.startswith("{") and held not in _NOTHING) or (
        held == "" and sub_key_name(below) in _fields(name))


def _nested(line: str | None, value: str, run: list[str], name: str) -> str | None:
    """The record written indented, under a key it does not belong to. Text a block scalar declares
    (`|`, `>`) is prose and never answers; beneath a list, a quoted value or a value ending in a
    comma, only a line shaped as the record does."""
    key = _head(line) if line is not None else None
    if BLOCK_SCALAR_RE.match(value) or name in _fields(key):
        return None
    plain = _split_comment(value)[0]
    stray = (line is None or bool(_fields(key))
             or (plain != "" and plain[0] not in "\"'[{" and not plain.endswith(",")))
    inner = re.compile(rf"""["']?{re.escape(name)}["']?\s*:(?:\s+(.*)|(\{{.*))?$""", re.IGNORECASE)
    for i, ln in enumerate(run):
        m = inner.match(ln.strip())
        if not m:
            continue
        held = _split_comment((m.group(1) or m.group(2) or "").strip())[0]
        below = run[i + 1] if i + 1 < len(run) and _indent(run[i + 1]) > _indent(ln) else ""
        if _shaped(held, below, name) or (stray and (held not in _NOTHING or below)):
            return " ".join([ln.strip(), *([below.strip()] if below else [])])
    return None


def _misread(value: str, run: list[str]) -> bool:
    """Whether the reader returned less than these lines hold: a key set twice, a map part with no
    key, or a line it stopped at."""
    rest = [ln.strip() for ln in run]
    if value:
        while rest and value.endswith(","):
            value = f"{value} {_split_comment(rest.pop(0))[0]}"
        if rest:
            return True
        parts = [p for p in value[1:-1].split(",") if p.strip()]
    else:
        base = _indent(run[0])
        if any(_indent(ln) < base for ln in run):
            return True
        parts = [ln for ln in run if _indent(ln) == base]
    keys = [sub_key_name(p) for p in parts if ":" in p]
    return len(keys) != len(parts) or len(set(keys)) != len(keys)


@lru_cache(maxsize=8192)
def record_defect(text: str, name: str) -> str | None:
    """The raw lines of a record the document holds and the reader did not return whole, or None
    when it was read, or there is none. Kept per document: every scope a spec is in asks again."""
    if name.casefold() not in text.casefold():
        return None
    body, outside = _block(text)
    for line, value, run in _entries(outside)[1:]:
        if _head(line) == name and _shaped(value, run[0] if run else "", name):
            return " ".join([line.strip(), *(ln.strip() for ln in run)])
    entries = _entries(body)
    copies = []
    for at, (line, value, run) in enumerate(entries):
        if line is not None and _head(line) == name and ":" in line:
            copies.append((at, line, _split_comment(value)[0], run))
        elif line is not None and _misnamed(line, value, run, name):
            return " ".join([line.strip(), *(ln.strip() for ln in run)])
        elif hidden := _nested(line, value, run, name):
            return hidden
    held = [c for c in copies if c[2] not in _NOTHING or c[3]]
    if not held:
        return _unindented(entries, copies, name)
    raw = " ".join(p.strip() for _, line, _, run in copies for p in [line, *run])
    if len(copies) > 1:
        return raw
    _, _, value, run = held[0]
    got = parse_frontmatter(text).get(name)
    if isinstance(got, dict) and got:
        return raw if _misread(value, run) else None
    if name in DATED_RECORDS and not run and _DATE_RE.fullmatch(str(got)):
        return None
    return raw


def _unindented(entries: list, copies: list, name: str) -> str | None:
    """A blank record key whose value follows it without indentation: the map itself, or its fields,
    each a key of its own. A field that is also a top-level key (`date`) does not prove it."""
    fmspec = load_schema().get("frontmatter", {})
    known = {*fmspec.get("required", []), *fmspec.get("optional", [])}
    for at, line, _, _ in copies:
        after = entries[at + 1][0] if at + 1 < len(entries) else ""
        if after.startswith(("{", "[")):
            return f"{line.strip()} {after.strip()}"
        below = []
        for nxt, _, _ in entries[at + 1:]:
            if sub_key_name(nxt) not in _fields(name):
                break
            below.append(nxt.strip())
        if any(sub_key_name(b) not in known for b in below):
            return " ".join([line.strip(), *below])
    return None


def unreadable_record(info: dict, name: str) -> str | None:
    """The raw content of a record the document holds and the parser did not read whole, or None
    when the record is readable or absent.

    Unreadable is not absent: a gate that takes one for the other answers "nothing recorded" about
    a fact it failed to read (spec 2519). The document's lines decide, because a filled value may be
    the last of two copies. A blank key and `{}` hold nothing, so they are absent."""
    text = info.get("text")
    if text:
        return record_defect(text, name)
    value = (info.get("frontmatter") or {}).get(name)
    return None if not value or isinstance(value, dict) else str(value)


def terminal(info: dict | None) -> bool:
    """Whether the spec is closed: archived, or carrying an `outcome` or a `merge` record. A `merge`
    that cannot be read closes nothing: its reservation holds until a person corrects the line."""
    info = info or {}
    fm = info.get("frontmatter") or {}
    return (info.get("phase") == "archive" or bool(fm.get("outcome"))
            or bool(fm.get("merge")) and unreadable_record(info, "merge") is None)


def unreadable_reason(info: dict, *names: str) -> str | None:
    """The sentence naming the first of `names` that cannot be read, with its content, or None."""
    for name in names:
        raw = unreadable_record(info, name)
        if raw is not None:
            shown = raw if len(raw) <= 160 else raw[:159] + "…"
            return (f"the `{name}` record is present but cannot be read: `{shown}` — correct that "
                    f"line in the spec's document")
    return None


def unreadable_evidence(info: dict) -> str | None:
    """Why the records that say whether the work merged cannot answer, or None when they can. A
    `branch` with no `work` names no ref to look for, so it answers nothing either."""
    reason = unreadable_reason(info, "branch", "merge", "pr")
    branch = record_of(info, "branch")
    if reason is None and branch and not str(branch.get("work") or "").strip():
        reason = f"the `branch` record names no `work`: {branch}"
    return reason


def record_of(info: dict, name: str) -> dict:
    """The record's fields, empty when it is absent or unreadable."""
    rec = (info.get("frontmatter") or {}).get(name)
    return rec if isinstance(rec, dict) else {}


def spec_item(info: dict, backend: str) -> dict | None:
    """The tracker item a spec provably owns — `{"provider", "number"}` — or None.

    Fonts: a GitHub or Azure Boards store (the spec IS the item, its id the number), and the
    `card` record of a git-store spec, written at capture with the provider that created the
    card. Anything else is None, and the PR text then says `Spec <id>`: a missing `Closes`
    is recoverable, closing someone else's issue is not. A spec captured before the card was
    on, or before the record named its provider, has no proof and stays None."""
    if backend in ("github", "azure-boards"):
        sid = str(info.get("id") or "")
        return {"provider": backend, "number": int(sid)} if sid.isdigit() else None
    if backend != "git":
        return None
    rec = (info.get("frontmatter") or {}).get("card")
    if not isinstance(rec, dict):
        return None
    number, provider = str(rec.get("number") or "").strip(), str(rec.get("provider") or "").strip()
    if number.isdigit() and provider in ("github", "azure-boards"):
        return {"provider": provider, "number": int(number)}
    return None


# Specs approved before this date ran the step 6 that wrote no `swept` record (spec 663).
SWEPT_SINCE = "2026-11-30"


def sweep_owed(fm: dict) -> bool:
    """True when archiving this spec as `done` needs the `swept` record it lacks: an
    autonomous conclude (`approved.by: orchestrator-forced`) approved on or after
    `SWEPT_SINCE`. `promote` refuses on it and `status` reports it, from this one condition."""
    approved = fm.get("approved")
    if fm.get("swept") or not isinstance(approved, dict):
        return False
    return (approved.get("by") == "orchestrator-forced"
            and str(approved.get("date") or "") >= SWEPT_SINCE)


def derive_labels(info: dict, schema: dict | None = None) -> list[str]:
    """The `spec:` labels this document projects onto its tracker issue / work item —
    read from the schema's `label:` map and nothing else.

    One label per present record (`record_keys(schema)` order, skipping any without a
    `label:`), plus `spec:built` when the already-derived `info["stage"]` matches the
    labelled stage rule. A unidirectional projection: recomputed here on every write, never
    read back — see /docs/standards/architecture/spec-backend.md §Granular reading is about
    context, not I/O for the sibling rule this one extends.

    MEASURED on 2026-08-05, against this repository's own `github` backend, per
    spec-backend.md's own rule that a backend is proved by the documents it will actually be
    given: all 96 real specs run through this calculation, each cross-checked — independently
    of this function, straight off its frontmatter and its own already-derived stage — against
    the records it actually carries. 0 disagreed."""
    s = schema or load_schema()
    fm = info.get("frontmatter", {})
    records = s.get("frontmatter", {}).get("records", {})
    labels = [records[k]["label"] for k in record_keys(s)
              if records[k].get("label") and fm.get(k)]
    for rule in s.get("stages", {}).get("derived", []):
        if rule.get("label") and info.get("stage") == rule["id"]:
            labels.append(rule["label"])
    # The presentation level is a second, orthogonal projection: a composite's `spec:feature`
    # or `spec:epic` is what a board filter reads, and it is derived from the document's wave
    # structure. A story writes nothing, so a leaf spec carries no extra label. Deferred
    # import: `epics` reads this module's siblings, and the card layer is the only caller that
    # needs the level.
    from quenching.specs.parse.epics import presentation_level
    level = presentation_level(info)
    if level != "story":
        labels.append(f"spec:{level}")
    return labels


# The prefix `derive_labels` renders under, RESERVED so that storage and rendering can share
# one native surface. `tags` is stored in the very field the `spec:` labels render onto —
# issue `labels`, `System.Tags` on a work item — so without a reserved half the two mechanisms
# would each read the other's writes as the spec's own content. See
# docs/standards/architecture/spec-backend.md §Stored is not projected, §The `spec:` prefix
# is reserved.
SPEC_LABEL_PREFIX = "spec:"


def declared_tags(names: list[str], discovery_tag: str | None = None) -> list[str]:
    """`names` minus everything the tool owns — the `spec:` rendering and, on `azure-boards`,
    the discovery tag — leaving only what the SPEC ITSELF declared.

    The one filter every reader of a native tag surface goes through, so `_native_fields`
    (reassembly), `tags_outside_catalog` (the catalogue check) and `doctor`'s own findings
    cannot drift into three different ideas of which names belong to the document. A name the
    tool renders is not a tag the spec claims, and reading one back would make the next write
    reaffirm it as declared content — the exact duplication a reserved prefix exists to
    prevent."""
    return [n for n in names
            if not n.startswith(SPEC_LABEL_PREFIX) and n != discovery_tag]


def reconcile_label_set(current: list[str], desired: list[str], prefix: str = "spec:") -> list[str]:
    """The label set a native tracker surface should carry next, given what it carries now.

    Every label OUTSIDE `prefix` in `current` survives untouched — a human's own label is
    never this tool's to remove. Every label UNDER `prefix` is replaced wholesale by
    `desired`: a stale one a stage regression left behind is dropped, a newly-earned one is
    added, in the same pass a PATCH can afford — see `derive_labels`."""
    foreign = [l for l in current if not l.startswith(prefix)]
    return foreign + list(desired)


def tags_outside_catalog(tags: list[str], catalog: dict) -> list[str]:
    """Which of `tags` are not a `tagCatalog` key — pure, so the write-time proposal
    (`/quenching-specs create`, §4.1) and `doctor`'s `sp-az-tag-uncatalogued` finding (§2.13) share
    ONE answer rather than two parsers that could disagree.

    No catalog declared flags nothing: `tagCatalog` is optional, and a repository that never
    declared one has not opted into this validation at all — the same `## Absence is the
    normal case` every other key here gets."""
    if not catalog:
        return []
    return [t for t in tags if t not in catalog]
