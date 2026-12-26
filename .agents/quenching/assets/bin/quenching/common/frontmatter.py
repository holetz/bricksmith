"""The one frontmatter parser — the union of the three that preceded it.

`/docs/standards/code/frontmatter-parser.md` owns the comment rule, the canonical case list and
the anomaly set. Until this module it also owned a lockstep obligation — EDIT ALL THREE, OR NONE —
resting on a premise stated in the pre-refactor specs script: each script installed standalone
into a target repo's `.claude/hooks/`, "so none may import the others". Nothing installs any
more, so the premise is gone and the three copies collapse into this one.

NORMALIZING UPWARD, NOT PICKING A WINNER
----------------------------------------
The three never read the same YAML subset, and no two read the same one:

    form                          specs   skills   okf
    key: scalar, quotes, comment    yes     yes     yes
    inline list  [a, b]             yes     yes     no  — kept the literal "[a, b]"
    block list   - item             yes     yes     no  — read as ""
    block record (indented k: v)    yes     no      no
    flow map     {a: b}             yes     no      no  — kept the literal "{a: b}"
    block scalar | / >              no      yes     no  — kept the bare indicator

Nobody read the union: `specs` read records and flow maps but no block scalars, `skills` the
reverse. This parser reads every row, so the `knowledge` pillar (the pre-refactor OKF validator
script) gains the four forms it used to flatten and `components` (the pre-refactor components
script) gains records and flow maps.

WHAT THAT COSTS, DELIBERATELY
-----------------------------
`frontmatter_anomalies` had three divergent bodies, each a carve-out for what its own parser could
not read: `okf` reported every indented run because it read none of them, `skills` exempted block
lists and `hooks`, `specs` tested its own parse result. Only the last criterion survives a parser
that reads everything — **an anomaly is a key the parser could not turn into a value** — so
`knowledge` and `components` now report FEWER anomalies than they did. Nothing became invisible:
they stopped denouncing forms they can now read.
"""

import re

# The block-scalar header. Matched before the comment rule is applied, because a header carries no
# value for a `#` to trail.
BLOCK_SCALAR_RE = re.compile(r"^([|>])(?:[+-]?)(?:\d*)\s*$")
# The name most keys have, read as one with no space after its colon too; `https://x` is a URL.
PLAIN_KEY_RE = re.compile(r"\w[\w.-]*\s*:(?!//)")
KNOWN_FRONTMATTER_KEYS = {
    "name", "description", "argument-hint", "allowed-tools", "disallowed-tools",
    "user-invocable", "disable-model-invocation", "effort", "context", "agent",
    "background", "paths", "hooks",
}

# `hooks:` is read by `parse_frontmatter_hooks`, which is the `components` pillar's own reader for
# a nested block no generic top-level parser resolves. Whatever this parser makes of that block —
# today a flattened record — is not evidence either way, so the key is not this sidecar's to judge.
# It is a module constant and not a parameter: the exemption is a property of the dialect (a key
# with a dedicated reader in this same package), not a caller's policy. Handing each caller its own
# exemption set is how the three copies diverged in the first place.
ANOMALY_EXEMPT_KEYS = {"hooks"}


def _frontmatter_body(text: str) -> list[str] | None:
    """The lines between the leading `---` fences; `None` when there is no closed block."""
    if not text.startswith("---"):
        return None
    lines = text.splitlines()
    if lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i]
    return None


def _unquote(val: str) -> str:
    """Strip ONE matching pair of surrounding quotes, undoing the only escapes a writer needs.

    `''` inside single quotes and a backslash before `"` or `\\` inside double quotes; any other
    backslash stays, so a Windows path in double quotes is read as written.

    A lone opening quote is kept verbatim — the same answer the canonical `unterminated-quote` row
    demands from the scalar path, which is why every value in this module unquotes through here
    rather than through a `strip("'\\"")` that would eat it."""
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        inner = val[1:-1]
        if val[0] == "'":
            return inner.replace("''", "'")
        return re.sub(r'\\(["\\])', r"\1", inner)
    return val


def _indented_run(body: list[str], start: int) -> tuple[list[str], int]:
    """The blank-or-indented lines beginning at `start` with trailing blanks dropped, and the index
    of the first line that is neither — i.e. everything belonging to the value above, and where the
    next top-level key begins."""
    run: list[str] = []
    j = start
    while j < len(body) and (not body[j].strip() or body[j][:1] in (" ", "\t")):
        run.append(body[j])
        j += 1
    while run and not run[-1].strip():
        run.pop()
    return run, j


def _quote_end(val: str) -> int | None:
    """Index just past the closing quote of a quoted scalar; `0` when the value is not quoted,
    `None` when the quote never closes.

    A quote opens a scalar only in the first position — mid-value it is an ordinary character,
    which is why `at the first '#'` is a plain scalar and its `#` is not inside quotes."""
    if not val or val[0] not in ("'", '"'):
        return 0
    quote, i = val[0], 1
    while i < len(val):
        if quote == '"' and val[i] == "\\":
            i += 2
            continue
        if val[i] == quote:
            if quote == "'" and val[i + 1:i + 2] == "'":   # YAML doubles a literal '
                i += 2
                continue
            return i + 1
        i += 1
    return None


def _list_elements(inner: str) -> list[str]:
    """The elements of an inline list's inside, split on the commas outside quotes. A quote
    opens only at an element's first position, as in `_quote_end`; an unterminated one keeps the
    rest of the text as one element."""
    out: list[str] = []
    rest = inner
    while True:
        lead = len(rest) - len(rest.lstrip())
        end = _quote_end(rest[lead:])
        scan_from = lead + end if end else lead
        if end is None:
            out.append(rest)
            return out
        comma = rest.find(",", scan_from)
        if comma < 0:
            out.append(rest)
            return out
        out.append(rest[:comma])
        rest = rest[comma + 1:]


def _split_list_comment(val: str) -> tuple[str, str]:
    """`_split_comment` for a value opening `[`: the quote rule applies to each element, so a
    ` #` inside `"sprint #3"` stays in the value."""
    pos = 1
    while pos <= len(val):
        lead = pos
        while lead < len(val) and val[lead] in " \t":
            lead += 1
        end = _quote_end(val[lead:])
        if end is None:
            return val, ""
        i = lead + end
        while i < len(val) and val[i] not in ",]":
            if val[i] == "#" and val[i - 1] in " \t":
                return val[:i].rstrip(), val[i:]
            i += 1
        if i >= len(val) or val[i] == "]":
            for j in range(i + 1, len(val)):
                if val[j] == "#" and val[j - 1] in " \t":
                    return val[:j].rstrip(), val[j:]
            return val, ""
        pos = i + 1
    return val, ""


def _split_map_comment(val: str) -> tuple[str, str]:
    """`_split_comment` for a value opening `{`: a ` #` opens a comment only after the map closed,
    so `{subject: Merge #7, pr: 7}` is read whole. The map closes at the first `}` before a ` #`
    that balances the braces; with none balanced, at the first such `}`. A map that never closes is
    cut at its first ` #`, and the comment it reports is what names the misread."""
    cuts = [i for i in range(1, len(val)) if val[i] == "#" and val[i - 1] in " \t"]
    closed = [i for i in [*cuts, len(val)] if val[:i].rstrip().endswith("}")]
    if not closed:
        at = cuts[0] if cuts else len(val)
    else:
        at = next((i for i in closed if val.count("{", 0, i) == val.count("}", 0, i)), closed[0])
    return (val[:at].rstrip(), val[at:]) if at < len(val) else (val, "")


def _split_comment(val: str) -> tuple[str, str]:
    """Split a scalar into (value, comment).

    A `#` opens a comment only when it is the first character of the value or is preceded by
    whitespace, and never inside a quoted scalar. The `val.split("#")[0]` this replaced honoured
    none of the three, so it cut every value at its first `#` — including this workspace's own spec
    titles, in every `status --json` call.

    An unterminated quote strips nothing: the scalar's extent is unknowable, so the value is kept
    verbatim and `frontmatter_anomalies` reports it rather than the parser guessing a boundary."""
    if val.startswith("["):
        return _split_list_comment(val)
    if val.startswith("{"):
        return _split_map_comment(val)
    start = _quote_end(val)
    if start is None:
        return val, ""
    for i in range(start, len(val)):
        if val[i] == "#" and (i == 0 or val[i - 1] in " \t"):
            return val[:i].rstrip(), val[i:]
    return val, ""


def _read_block_scalar(body: list[str], start: int, style: str) -> tuple[str, int]:
    """Consume the indented run at `start` and return (value, index after it).

    `>` folds: consecutive non-empty lines join with a single space and a blank line becomes a
    newline — which is what Claude Code ultimately reads, so a character count taken here is the
    count the model pays for. `|` keeps the newlines."""
    raw, j = _indented_run(body, start)
    if not raw:
        return "", j
    indent = min(len(ln) - len(ln.lstrip()) for ln in raw if ln.strip())
    stripped = [ln[indent:] if len(ln) >= indent else ln.lstrip() for ln in raw]
    if style == "|":
        return "\n".join(stripped), j
    out: list[str] = []
    for ln in stripped:
        if not ln.strip():
            out.append("\n")
        elif out and out[-1] != "\n":
            out.append(" " + ln.rstrip())
        else:
            out.append(ln.rstrip())
    return "".join(out).strip(), j


def _skip_to_indented(body: list[str], start: int, indent: int | None = None) -> int:
    """`start`, or the next indented line when only blank and comment lines stand before it: YAML
    ends a block at the next unindented key, never at either. A `#` deeper than `indent` continues
    the value above it and is not skipped."""
    j = start
    while j < len(body) and (not body[j].strip() or (
            body[j].lstrip().startswith("#")
            and (indent is None or len(body[j]) - len(body[j].lstrip()) <= indent))):
        j += 1
    return j if j < len(body) and body[j][:1] in (" ", "\t") else start


def is_list_item(line: str) -> bool:
    """Whether the line opens a `- item`. In a mapping an unindented one has no other meaning."""
    cur = line.strip()
    return cur == "-" or cur.startswith(("- ", "-\t"))


def _read_block_list(body: list[str], start: int,
                     notes: list[tuple[str, str]]) -> tuple[list[str] | None, int]:
    """The `- item` run beginning at `start`, indented or not, and the index after it; `None` when
    no item is there. An item goes on over the lines deeper than its dash, takes the comment and
    quote rule of a scalar, and is skipped when empty."""
    items: list[list[str]] = []
    indent, quote = 0, ""
    j = end = start
    while j < len(body):
        line, cur = body[j], body[j].strip()
        j += 1
        opens, column = is_list_item(line), len(line) - len(line.lstrip())
        if opens:
            _name_open_item(items, quote, notes)
            indent = column
            cur = cur[1:].strip()
            items.append([])
        elif not cur or cur.startswith("#"):
            continue
        if opens or (items and not any(items[-1]) and column > indent):
            text, comment = _split_comment(cur)
            quote = cur[0] if _quote_end(cur) is None else ""
            items[-1] = [text]
        elif items and column > indent:
            # Judged line by line, so an item of many lines is read in one pass.
            closed = _quote_end(quote + cur) if quote else 1
            comment = ""
            if closed is not None:
                at = closed - 1
                text, comment = _split_comment(f"_{cur[at:]}")
                cur, quote = cur[:at] + text[1:], ""
            items[-1].append(cur)
        else:
            break
        if comment:
            notes.append(("comment-stripped", comment))
        end = j
    if not items:
        return None, start
    _name_open_item(items, quote, notes)
    return [_unquote(item) for item in (" ".join(lines).strip() for lines in items) if item], end


def _name_open_item(items: list[list[str]], quote: str, notes: list[tuple[str, str]]) -> None:
    if quote:
        notes.append(("unterminated-quote", items[-1][0]))


def _read_flow_list(body: list[str], start: int, first: str,
                    notes: list[tuple[str, str]]) -> tuple[str, int] | None:
    """The text of the list `first` opens, up to the `]` that balances it, and the index after it.
    `""` when more text follows that `]` on the key's own line; `None` when no line closes it. The
    next top-level key ends the search, so an open list never takes one and each line is searched for
    one list only."""
    out: list[str] = []
    comments: list[str] = []
    depth, quote, fresh = 0, "", True
    for j in range(start, len(body)):
        if j > start and _key_end(body[j]) >= 0:
            return None
        cur = first if j == start else body[j].strip()
        i = 0
        while i < len(cur):
            ch = cur[i]
            if quote:
                if (ch == "\\" and quote == '"') or (ch == quote == "'" == cur[i + 1:i + 2]):
                    i += 1
                elif ch == quote:
                    quote = ""
            elif ch == "#" and (i == 0 or cur[i - 1] in " \t"):
                if j > start:
                    comments.append(cur[i:])
                cur = cur[:i].rstrip()
            elif ch == "]" and depth == 1:
                rest, comment = _split_comment(cur[i + 1:])
                if rest.strip():
                    if j == start:
                        return "", start + 1
                    notes.append(("unread-text", rest.strip()))
                if comment and j > start:
                    comments.append(comment)
                notes += [("comment-stripped", c) for c in comments]
                return " ".join([*out, cur[:i + 1]]), j + 1
            elif ch in "\"'" and fresh:
                quote, fresh = ch, False
            elif ch not in " \t":
                depth += (ch == "[") - (ch == "]")
                fresh = ch in "[,"
            i += 1
        out.append(cur)
    return None


def _read_block_record(body: list[str], start: int) -> tuple[dict, int]:
    """The indented `k: v` mapping beginning at `start`, and the index after it.

    Indent decides, exactly as YAML does: a line deeper than the record's own keys continues the
    value above it rather than starting a new one, which is what lets a spec's explicit-none reason
    run past a single line.

    Beneath a blank or comment line only a flat mapping is read: a nested one (`hooks:`) has never
    been, and flattening it would hide it from `frontmatter_anomalies`."""
    rec: dict = {}
    last = None
    base_indent = None
    j = _skip_to_indented(body, start)
    gap = j != start
    while j < len(body) and body[j][:1] in (" ", "\t") and body[j].strip():
        indent = len(body[j]) - len(body[j].lstrip())
        cur = body[j].strip()
        if base_indent is None:
            base_indent = indent
        if indent > base_indent and last is not None:
            if gap and not rec[last]:
                return {}, start
            rec[last] = f"{rec[last]} {cur}".strip()
        elif indent == base_indent and ":" in cur:
            v2 = cur.partition(":")[2]
            last = sub_key_name(cur)
            rec[last] = _unquote(v2)
        else:
            break
        j = _skip_to_indented(body, j + 1, base_indent)
    return rec, j


def _key_end(line: str) -> int:
    """The index of the colon that ends the top-level key beginning here, `-1` when none does: the
    one rule of the parse, of the anomalies and of the end of an open list. Any key YAML takes
    (`cost (USD):`, `"on" :`) has a space or the line end after its colon; a colon in quotes, in a
    closed `(…)` or in a comment is text, so `Bash(git log:*)` ends none."""
    plain = PLAIN_KEY_RE.match(line)
    if plain:
        return plain.end() - 1
    if ":" not in line or line[0] in " \t#[]{}," or is_list_item(line):
        return -1
    if line[0] in "\"'":
        end = _quote_end(line)
        return line.index(":", end) if end and line[end:].lstrip().startswith(":") else -1
    colons: list[int] = []
    opened: list[int] = []
    for i, ch in enumerate(line):
        if ch == "(":
            opened.append(len(colons))
        elif ch == ")" and opened:
            del colons[opened.pop():]
        elif ch == "#" and line[i - 1] in " \t":
            break
        elif ch == ":" and i and not line[i + 1:i + 2].strip():
            colons.append(i)
    return colons[0] if colons else -1


def _name(raw: str) -> str:
    """The name `raw` spells as a key: a quoted scalar without its quotes, as YAML names it. Any
    other text, and a double-quoted one holding an escape `_unquote` does not decode, is kept."""
    raw = raw.strip()
    if raw[:1] not in ("'", '"') or _quote_end(raw) != len(raw):
        return raw
    if raw[0] == '"' and "\\" in re.sub(r'\\["\\]', "", raw[1:-1]):
        return raw
    return _unquote(raw)


def sub_key_name(part: str) -> str:
    """The name of a sub-key, in a block record or a flow map: what stands before the FIRST colon
    of `part`, unquoted as `_name` does. Not `split_key`, which answers for a top-level line."""
    return _name(part.partition(":")[0])


def split_key(line: str) -> tuple[str, str] | None:
    """`(name, the text after its colon)` of the top-level key this line opens; `None` when it
    opens none. The one answer to "which key is this line", for readers and writers alike."""
    at = _key_end(line)
    return None if at < 0 else (_name(line[:at]), line[at + 1:])


def key_name(line: str) -> str | None:
    """`split_key`'s name alone."""
    found = split_key(line)
    return found[0] if found else None


def _read_value(body: list[str], j: int, at: int,
                notes: list[tuple[str, str]]) -> tuple[object, int]:
    """The value of the key whose colon is at column `at` of line `j`, and the index after the last
    line it was read from. `notes` receives `(anomaly kind, text)` for what was lost beneath the key's own line."""
    val = body[j][at + 1:].strip()
    j += 1
    block = val[:1] in ("|", ">") and BLOCK_SCALAR_RE.match(val)
    if block:
        return _read_block_scalar(body, j, block.group(1))
    first, val = val, _split_comment(val)[0]
    if val.startswith("[") and not (val.endswith("]") and val.count("[") == val.count("]")):
        found = _read_flow_list(body, j - 1, first, notes)
        if found is None and not val.endswith("]"):
            notes.append(("unterminated-list", val))
        elif found and found[1] > j:
            val, j = found
    while (val.endswith(",") and j < len(body) and body[j][:1] in (" ", "\t")
           and body[j].strip()):
        # A comma-separated scalar continued on the indented line below it.
        val = f"{val} {_split_comment(body[j].strip())[0]}"
        j += 1
    if val == "":
        # A block list first: `- name: x` is a list item, not a record key, and testing the
        # record form first would read one as the other.
        items, end = _read_block_list(body, j, notes)
        if items is not None:
            return items, end
        rec, end = _read_block_record(body, j)
        return (rec, end) if rec else ("", j)
    if val.startswith("[") and val.endswith("]"):
        return [_unquote(x) for x in _list_elements(val[1:-1]) if x.strip()], j
    if val.startswith("{") and val.endswith("}"):
        # Flow splits on commas, so a record value that contains one — or is long enough to
        # wrap — can only be written as the indented form above.
        rec = {}
        for part in val[1:-1].split(","):
            if ":" in part:
                rec[sub_key_name(part)] = _unquote(part.partition(":")[2])
            elif part.strip():
                notes.append(("unread-text", part.strip()))
        return rec, j
    return ("" if val == "[" else _unquote(val)), j


def _unread_line(body: list[str], j: int) -> str | None:
    """The first line from `j` on that is neither blank nor a comment, when it opens no key: text of
    the value above that no form read."""
    while j < len(body) and (not body[j].strip() or body[j].lstrip().startswith("#")):
        j += 1
    return body[j].strip() if j < len(body) and _key_end(body[j]) < 0 else None


def value_end(body: list[str], j: int) -> int:
    """The index after everything that belongs to the key opening at line `j`: the lines its value
    is read from, and the indented ones under it that no form reads. What a writer replaces, so
    that rewriting a key leaves no orphan line."""
    end = _read_value(body, j, _key_end(body[j]), [])[1]
    for i in range(end, len(body)):
        if body[i][:1] in (" ", "\t") and body[i].strip():
            end = i + 1
        elif body[i].strip() and not body[i].startswith("#"):
            break
    return end


def parse_frontmatter(text: str) -> dict:
    """Top-level `key: value` pairs of a leading `---` block; empty dict when there is no block.

    Scalars come back as strings with surrounding quotes stripped and trailing comments removed;
    `[a, b]` and `- item` as lists; `{a: b}` and an indented `k: v` run as dicts; `|` and `>` as
    the folded or literal text beneath them. Nested structure below the first level is flattened —
    naming what that loses is `frontmatter_anomalies`' job, not this one's."""
    body = _frontmatter_body(text)
    if body is None:
        return {}
    fm: dict = {}
    j = 0
    while j < len(body):
        at = _key_end(body[j])
        if at >= 0:
            fm[_name(body[j][:at])], j = _read_value(body, j, at, [])
        else:
            j += 1
    return fm


def frontmatter_block(text: str) -> tuple[bool, bool]:
    """Return (has_block, well_formed) — whether the file opens a `---` fence, and whether that
    fence ever closes.

    A SIDECAR, for the same reason `frontmatter_anomalies` is one: only the `knowledge` pillar acts
    on these two bits, and folding them back into a `(fm, has_block, well_formed)` tuple — which is
    what the pre-refactor OKF validator script returned — would put a three-way unpack at every call site in three
    pillars to carry a signal one of them reads.

    An unclosed fence is the case the parse cannot express on its own: `parse_frontmatter` returns
    an empty dict for it exactly as it does for a file with no frontmatter at all, and only this
    function separates the two."""
    if not text.startswith("---"):
        return False, True
    lines = text.splitlines()
    if lines[0].strip() != "---":
        return False, True
    return True, any(ln.strip() == "---" for ln in lines[1:])


def frontmatter_anomalies(text: str) -> list[dict]:
    """What the frontmatter parse could not represent faithfully.

    A SIDECAR: `parse_frontmatter` keeps returning a bare dict, so none of its call sites change —
    `status`, `next` and `triage` never have to decide mid-cycle what an un-understood frontmatter
    means, which would be a behaviour change in commands that today refuse nothing.

    Every entry is a suspicion the tool cannot resolve, never a proven violation: a stripped comment
    and lost prose are byte-identical, and nothing here guarantees Claude Code's own loader resolves
    a duplicate key the way this one does. Callers surface them at WARN — see
    `/docs/standards/quality/parse-honesty.md`."""
    body = _frontmatter_body(text)
    if body is None:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    j = 0
    while j < len(body):
        at = _key_end(body[j])
        if at < 0:
            j += 1
            continue
        key, val = _name(body[j][:at]), body[j][at + 1:].strip()
        run, k = _indented_run(body, j + 1)

        if key in seen:
            out.append(_anomaly(key, "duplicate-key",
                                f"`{key}` is set more than once and the last one silently wins; "
                                "nothing guarantees another parser resolves it the same way"))
        seen.add(key)

        block = BLOCK_SCALAR_RE.match(val)
        if block:
            for offset, continuation in enumerate(run):
                swallowed_key = key_name(continuation.strip())
                if swallowed_key not in KNOWN_FRONTMATTER_KEYS:
                    continue
                out.append(_anomaly(
                    swallowed_key, "swallowed-key",
                    f"`{swallowed_key}` is indented under folded `{key}` and was absorbed into "
                    "its value; align it with the top-level frontmatter keys",
                    line=j + 3 + offset, parent=key))
            if stray := _unread_line(body, k):
                out.append(_anomaly(key, "unread-text", LOSS_DETAILS["unread-text"].format(
                    key=key, text=stray)))
            j = k
            continue

        value, comment = _split_comment(val)
        notes = [("comment-stripped", comment)] if comment else \
            [("unterminated-quote", val)] if _quote_end(val) is None else []
        got, end = _read_value(body, j, at, [] if key in ANOMALY_EXEMPT_KEYS else notes)
        if key not in ANOMALY_EXEMPT_KEYS and not any(kind.startswith("unterminated") for kind, _ in notes):
            # A plain scalar wrapped onto indented lines is read only up to its first line, unnamed
            # here; under an empty key those lines are `indented-continuation`.
            wrapped = (isinstance(got, str) and not got.endswith(",")
                       and val[:1] not in tuple("\"'[{") and not BLOCK_SCALAR_RE.match(value))
            if stray := _unread_line(body, max(k, end) if wrapped else end):
                notes.append(("unread-text", stray))
        out += [_anomaly(key, kind, LOSS_DETAILS[kind].format(key=key, text=lost))
                for kind, lost in notes]
        # The parse result is the test, not a re-derivation of it: every indented form this
        # parser reads comes back as a value, so what is left is what it read as nothing.
        if (value == got == "" and key not in ANOMALY_EXEMPT_KEYS
                and any(ln.strip() and not ln.lstrip().startswith("#") for ln in run)):
            out.append(_anomaly(key, "indented-continuation",
                                f"`{key}` has no inline value and the lines beneath it are in "
                                "no form this parser reads — it was read as empty"))
        j = max(k, end)
    return out


# `{text}` is what the parse took out or could not bound.
LOSS_DETAILS = {
    "comment-stripped": "`{text}` was read as a comment and removed from `{key}` — "
                        "a stripped comment and lost prose are byte-identical",
    "unterminated-quote": "`{key}` opens a quote that never closes, so the scalar's "
                          "extent is unknowable; nothing was stripped",
    "unterminated-list": "`{key}` opens a `[` list that never closes, so its items are unknowable",
    "unread-text": "`{text}` stands in the value of `{key}` and is in no form this parser reads — "
                   "it was left out",
}


def _anomaly(key: str, kind: str, detail: str, **extra) -> dict:
    anomaly = {"key": key, "kind": kind, "detail": detail}
    anomaly.update(extra)
    return anomaly
