"""The frontmatter writers — one key, one record, the state fields a native surface
stores instead, and the legacy dated-basename fold.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import re

from quenching.common.frontmatter import parse_frontmatter
# The pre-date-in-frontmatter basename, read ONLY by the migration fold below — which
# exists precisely to recognise a layout this tool no longer writes. It moved here from
# `parse/spec.py` with the rest of the basename grammar's retirement: this is the one use
# left, and a pattern with one caller belongs beside it.
LEGACY_DATED_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z0-9]+(?:-[a-z0-9]+)*)\.md$")


# Every character `str.splitlines` breaks on — the split `parse_frontmatter` reads the block
# with. A scalar carrying one is read back as two lines, the second a key of its own: a title
# could stamp `approved:` (spec 1340).
SCALAR_LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")


def scalar_break(value: str) -> str | None:
    """The first character no frontmatter scalar may carry, as `U+XXXX`, or None.

    A line break is what forges a key; the other C0/C1 controls are refused beside it, since no
    title, tag or record value has a use for one. The tab is the one control a value keeps."""
    for c in value:
        if c in SCALAR_LINE_BREAKS or (c != "\t" and (c < " " or "\x7f" <= c <= "\x9f")):
            return f"U+{ord(c):04X}"
    return None


# The one e-mail check of every free text the store keeps. A git remote has the shape and is none,
# so it is set aside before the address is looked for: the user exactly `git` at the start of a
# term (the text's, a blank's, or an opening quote, bracket or backtick's) followed by a real path.
_OPENER = "[\"'`(\\[{<\u201c\u2018\u00ab]"
_GIT_REMOTE = re.compile(rf"(git@(?:(?<!\Sgit@)|(?<=^{_OPENER}git@)|(?<=[^\w@]{_OPENER}git@))"
                         r"[A-Za-z0-9.-]+:(?=[~./]*[\w-]))")
# An address is looked for from each `@` outwards: no character is read by two of them, so the time
# grows with the text and no faster, where one regex over the whole address read it quadratically.
_RUN = re.compile(r"[^\s@<>]*")
# A soft hyphen or a zero-width mark, common in pasted text, is read through in a domain.
_INVISIBLE = "\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff"
_DOMAIN = re.compile(rf"[\w\u0300-\u036f.{_INVISIBLE}-]*")
_UNSEEN = re.compile(f"[{_INVISIBLE}]")
_TRAILING = "._-\u00ad\ufeff" + "".join(map(chr, (*range(0x200b, 0x2010), *range(0x202a, 0x202f),
                                               *range(0x2060, 0x2065), *range(0x2066, 0x206a))))
# `react@18.x`, `pkg@1.0.0-alpha.beta` and `pkg@1.0.0.tar.gz` name no person.
_NAMED_VERSION = re.compile(r"v?[0-9]+(?:\.[0-9]+)?(?:\.x)+"
                            r"|v?[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)(?:[.-](?:alpha|beta|rc|dev|[0-9]+))*|\.tar\.gz)")
_VERSION_START = re.compile(r"v?[0-9]+\.[0-9]+")


def _letters(text: str) -> bool:
    return bool(text) and all(c.isalpha() or "\u0300" <= c <= "\u036f" for c in text)


def _names_a_person(domain: str) -> bool:
    """A domain ending in letters, or one glued to what follows it (`example.com-2026`): no
    version at its start and a label after the first opening in two letters."""
    if _NAMED_VERSION.fullmatch(domain):
        return False
    head, _, last = domain.rpartition(".")
    if head and (last.startswith("xn--") or _letters(last)):
        return True
    return not _VERSION_START.match(domain) and any(
        len(label) > 1 and _letters(label[:2]) for label in domain.split(".")[1:])


def _domain_length(part: str, start: int) -> int:
    """How far the domain at `start` of an address runs, or 0 where there is none. It is read up
    to the first invisible character and again without any: either reading is enough."""
    found = _DOMAIN.match(part, start).group()
    # No dot, no domain: the cheap way out of a text full of `@`, with one of these at each.
    if "." not in found:
        return 0
    seen = _UNSEEN.split(found, maxsplit=1)[0].rstrip("._-")
    whole = _UNSEEN.sub("", found).rstrip("._-")
    if _names_a_person(whole):
        return len(found.rstrip(_TRAILING))
    return len(seen) if _names_a_person(seen) else 0


def _addresses(part: str):
    """The `(start, end)` of each address of `part`, left to right and never overlapping."""
    flipped, end = part[::-1], 0
    at = part.find("@")
    while at >= 0:
        length = _domain_length(part, at + 1)
        if length:
            start = max(end, at - len(_RUN.match(flipped, len(part) - at).group()))
            # `end == at`: the address before read into this one's local part (`a@x.combob@y.org`).
            if start < at or end == at > 0:
                end = at + 1 + length
                yield start, end
        at = part.find("@", at + 1)


def redact_email(value: str) -> str:
    """`value` with `<e-mail>` where an address stands."""
    parts = _GIT_REMOTE.split(value)
    for i in range(0, len(parts), 2):
        out, last = [], 0
        for start, end in _addresses(parts[i]):
            out += [parts[i][last:start], "<e-mail>"]
            last = end
        parts[i] = "".join([*out, parts[i][last:]])
    return "".join(parts)


def has_email(value) -> bool:
    return isinstance(value, str) and redact_email(value) != value


class UnclosedFence(ValueError):
    """The document opens a `---` frontmatter fence that never closes: a writer cannot land a
    key in it, and returning the text unchanged would let the caller report a write that did
    not happen. `main` carries it to exit 2."""

    def __init__(self, key: str) -> None:
        super().__init__(f"the frontmatter fence is never closed, so `{key}` cannot be written")
        self.key = key


class RecordNotReadBack(ValueError):
    """The record just rendered is not what the reader returns for the resulting document: the
    write would report a value no later read finds. `main` carries it to exit 2."""

    def __init__(self, key: str) -> None:
        super().__init__(f"the `{key}` record does not read back as written, so nothing was "
                         f"written — check the document for a second `{key}:` line")
        self.key = key


def _refuse_line_break(value: str) -> None:
    if any(c in SCALAR_LINE_BREAKS for c in value):
        raise ValueError(f"a frontmatter value may not carry a line break: {value!r}")


def _top_level_key(line: str) -> str | None:
    if line[:1] in (" ", "\t") or ":" not in line:
        return None
    return line.split(":", 1)[0].strip()


def _continuation_end(lines: list[str], i: int, close: int) -> int:
    """The index after the value that starts at `i`. A blank or comment line belongs to it only when
    an indented line follows, as the reader takes it."""
    end = i + 1
    for j in range(i + 1, close):
        if lines[j][:1] in (" ", "\t") and lines[j].strip():
            end = j + 1
        elif lines[j].strip() and not lines[j].startswith("#"):
            break
    return end


def set_frontmatter_key(text: str, key: str, value: str,
                        after: str | None = None) -> str:
    """Set one top-level frontmatter key, preserving every other line as authored.

    Rewriting the block wholesale would reformat a human's `refined: {mode, date}` and
    reorder their keys — a promote is a move, and the outcome stamp is the ONLY content it
    is allowed to write.

    Only a top-level line is the key — an indented `date:` belongs to a record — and its
    indented continuation (a `>-` scalar, a block list) is replaced with it, never orphaned.
    A value carrying a line break raises: it would forge a key of its own.

    `after` places a key that does not exist yet directly below a named one, instead of at
    the end of the block. It exists for `date`, which the marker fold inserts into documents
    written before the field did: appended, it would land under `verification` and every
    migrated spec would read in a different order from every freshly captured one, for no
    reason a reader could see. An absent `after` key falls back to the end."""
    _refuse_line_break(value)
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return f"---\n{key}: {value}\n---\n\n" + text
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if close is None:
        raise UnclosedFence(key)
    for i in range(1, close):
        if _top_level_key(lines[i]) == key:
            return "".join(lines[:i] + [f"{key}: {value}\n"]
                           + lines[_continuation_end(lines, i, close):])
    at = close
    if after:
        for i in range(1, close):
            if _top_level_key(lines[i]) == after:
                at = _continuation_end(lines, i, close)
                break
    lines.insert(at, f"{key}: {value}\n")
    return "".join(lines)


_PLAIN_BAD_START = set("-?:,[]{}#&*!|>'\"%@`")


def yaml_title_scalar(text: str) -> str:
    """`text` as a frontmatter scalar `parse_frontmatter` reads back unchanged.

    Plain when a YAML reader would return it as written — the shape `new` has always stamped,
    which the hybrid backend's title projection matches byte for byte. Quoted otherwise: a
    ` #` opens a comment, `: ` a mapping, a leading indicator a node, and a title with any of
    them was read back truncated or lost."""
    plain = (text == text.strip() and text != ""
             and text[0] not in _PLAIN_BAD_START
             and " #" not in text and "\t#" not in text
             and ": " not in text and not text.endswith(":"))
    if plain:
        return text
    return _quoted(text)


def _quoted(text: str) -> str:
    """`text` between the quotes that need the fewest escapes."""
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text and "\\" not in text:
        return f'"{text}"'
    return "'" + text.replace("'", "''") + "'"


def set_frontmatter_title(text: str, title: str) -> str:
    """Set `title:` in the first key's place and drop every later top-level `title:` of the
    block, each with its continuation lines."""
    out = set_frontmatter_key(text, "title", yaml_title_scalar(title))
    lines = out.splitlines(keepends=True)
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), len(lines))
    seen = False
    kept = []
    i = 0
    while i < len(lines):
        if 0 < i < close and _top_level_key(lines[i]) == "title":
            if seen:
                i = _continuation_end(lines, i, close)
                continue
            seen = True
        kept.append(lines[i])
        i += 1
    return "".join(kept)


def set_heading_title(text: str, previous: str, title: str) -> str:
    """Rewrite the `# ` heading before the first section when it repeats `previous`; one a person
    changed by hand stays."""
    lines = text.splitlines(keepends=True)
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), len(lines))
    for i in range(close + 1, len(lines)):
        if lines[i].startswith(("## ", "```", "~~~")):
            break
        if lines[i].startswith("# "):
            if previous and lines[i].rstrip() == f"# {previous}":
                lines[i] = f"# {title}" + lines[i][len(lines[i].rstrip("\r\n")):]
            break
    return "".join(lines)


def strip_frontmatter_keys(text: str, keys: tuple[str, ...]) -> str:
    """`text` with each of `keys`' own frontmatter line removed — the WRITE half of
    `## Design` §Stored is not projected for `tags`/`assignee`/`start`/`target`: the
    native field is the storage, so the document stored alongside it never carries a second,
    unread copy that would go stale the instant a human edited the tracker instead.

    Unlike `hybrid_title_split`, this never refuses. `title` is required and paired with a
    `# <TITLE>` heading it has to reproduce at an exact offset; these four are optional
    scalars/lists with no second copy elsewhere in the document, so dropping the line is the
    whole operation — nothing to reconstruct on the way back, because `read_spec` reassembles
    the VALUES into `info['frontmatter']` directly rather than rebuilding the text."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return text
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if close is None:
        raise UnclosedFence(", ".join(keys))
    kept = [ln for i, ln in enumerate(lines)
           if not (1 <= i < close and ln.split(":", 1)[0].strip() in keys)]
    return "".join(kept)


def carry_forward_fields(old_fm: dict, new_fm: dict, keys: tuple[str, ...]) -> dict:
    """`keys`, from `new_fm` where THIS WRITE's own text declared one explicitly, and from
    `old_fm` (the pre-write read) where it did not.

    THE BUG THIS FIXES: a key `strip_frontmatter_keys` removes is gone from the document
    once stored, so an ORDINARY write — editing a section, ticking a task — hands
    `write_spec` text that never mentions `tags` at all. Reading that absence as "clear the
    tags" would wipe every stored field on the next unrelated write. Presence in `new_fm` is
    the signal an explicit `cmd_field`/`--subject` write leaves behind — `set_frontmatter_key`
    inserts the line it is asked to set — so presence, not truthiness, is what is asked
    (`tags: []` is a real instruction to clear; the key being ABSENT is silence)."""
    return {k: new_fm[k] if k in new_fm else old_fm.get(k) for k in keys}


def legacy_marker_fold(filename: str, text: str) -> tuple[str, str] | None:
    """`("<slug>.md", the document carrying its own `date:`)` for a spec still stored under
    the dated basename — or None when there is nothing to fold.

    THE PREFIX IS THE ONLY COPY OF THE DATE. A document written before `date:` existed keeps
    its capture date nowhere but that basename, so the fold has to move it into the
    frontmatter in the SAME step that drops it. Dropping first loses the fact; adding first
    and dropping later leaves two copies free to disagree in between. One function, both
    halves, so no caller can perform half of it.

    A document that already declares `date:` keeps its own — only the name was stale. The
    basename's copy is never allowed to win, because a human may have corrected the field and
    nobody ever renames an issue's marker to correct a date."""
    m = LEGACY_DATED_FILE_RE.match(filename)
    if not m:
        return None
    date, slug = m.group(1), m.group(2)
    if str(parse_frontmatter(text).get("date", "")).strip():
        return f"{slug}.md", text
    return f"{slug}.md", set_frontmatter_key(text, "date", date, after="title")


def _render_record(key: str, rec: dict) -> list[str]:
    """A record as frontmatter lines — flow where flow survives a round trip, block where
    it would not. A value carrying a comma cannot go in `{a: b, c: d}`, which
    `parse_frontmatter` splits on commas; a long one wraps in an editor and stops parsing
    as one line; a ` #` is a comment to any other YAML reader. All three are the block form's
    reason to exist, and there a value the reader would not return as written is quoted."""
    values = {k: str(v) for k, v in rec.items()}
    line = f"{key}: {{{', '.join(f'{k}: {v}' for k, v in values.items())}}}\n"
    if (len(line) <= 97 and not any("," in v or _has_comment(v) for v in values.values())
            and _reads_back(line, key, values)):
        return [line]
    out = [f"{key}:\n"]
    for k, v in values.items():
        plain = f"  {k}: {v}\n"
        ok = not _has_comment(v) and _reads_back(f"{key}:\n{plain}", key, {k: v})
        out.append(plain if ok else f"  {k}: {_quoted(v)}\n")
    return out


def _has_comment(value: str) -> bool:
    return value.startswith("#") or " #" in value or "\t#" in value


def _reads_back(lines: str, key: str, values: dict) -> bool:
    return parse_frontmatter(f"---\n{lines}---\n").get(key) == values


def set_frontmatter_record(text: str, key: str, rec: dict) -> str:
    """Replace ONE record, its continuation lines included, preserving every other line.

    `set_frontmatter_key` writes one scalar line; a record is rendered here in flow or block
    form, and a block record already written occupies continuation lines this replaces with it.
    The resulting document is read again before it is returned: a record that does not come back
    equal raises `RecordNotReadBack`."""
    for v in rec.values():
        _refuse_line_break(str(v))
    out = _place_record(text, key, rec)
    if parse_frontmatter(out).get(key) != {k: str(v) for k, v in rec.items()}:
        raise RecordNotReadBack(key)
    return out


def _place_record(text: str, key: str, rec: dict) -> str:
    new_lines = _render_record(key, rec)
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return "---\n" + "".join(new_lines) + "---\n\n" + text
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if close is None:
        raise UnclosedFence(key)
    for i in range(1, close):
        if _top_level_key(lines[i]) == key:
            return "".join(lines[:i] + new_lines + lines[_continuation_end(lines, i, close):])
    return "".join(lines[:close] + new_lines + lines[close:])


def drop_frontmatter_record(text: str, key: str) -> str:
    """`text` without ONE top-level record, its continuation lines included; unchanged when the
    record is absent. Every other line is preserved as authored."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return text
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if close is None:
        raise UnclosedFence(key)
    for i in range(1, close):
        if _top_level_key(lines[i]) == key:
            return "".join(lines[:i] + lines[_continuation_end(lines, i, close):])
    return text


# The four STATE frontmatter keys — never records, each with a faithful native counterpart
# in at least one backend (`spec-backend.md` §A native value is the same fact).
FIELD_KEYS = ("tags", "assignee", "start", "target")
