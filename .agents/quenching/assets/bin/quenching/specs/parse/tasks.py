"""The `## Tasks` grammar — the checkbox line, its indented metadata, and the block
each task owns.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import re
from functools import lru_cache

from quenching.specs.parse.refs import member_key
from quenching.specs.parse.sections import parse_sections
from quenching.specs.parse.text import FENCE_RE, HEADING_RE, mask_comments


# `- [ ]` / `- [x]` / `- [!]` — the third is a BLOCKED task, visible and human-legible,
# which is what replaced v1's hidden five-attempt counter in `.specs.json`.
CHECKBOX_RE = re.compile(r"^(\s*)-\s\[( |x|X|!)\]\s+(.*)$")
# THE ONE ITEM GRAMMAR. A checkbox whose text carries `— spec: #<id>` (or
# `— spec: <owner>/<repo>#<id>`) is a SPEC ITEM: it names another document instead of
# describing work to do here. Everything else is a TASK item. `after:` is read on both:
# on a task it orders work inside this document, on a spec item it orders the member.
SPEC_REF_RE = re.compile(r"(?:^|\s)—\s*spec\s*:\s*#?([^\s—]+)", re.IGNORECASE)
AFTER_RE = re.compile(r"(?:^|\s)—\s*after\s*:\s*([^—]*?)\s*(?=—|$)", re.IGNORECASE)
# Everything from the first reserved tail (`— spec:`, `— after:`, `— blocked:`,
# `— descoped:`) on, which is metadata rather than the item's title.
TAIL_RE = re.compile(r"\s—\s*(?:spec|after|blocked|descoped)\s*:.*$", re.IGNORECASE)
# `— files: a, b — verify: cmd` written on the checkbox line itself. A value runs to the next
# reserved tail marker or the end of the line; an indented line of the same key wins.
# ANY `— <key>:` ends a value (artifacts.md: "up to the next `— <key>:` marker"): the six reserved
# keys in either case, or a lowercase word with hyphens.
INLINE_META_RE = re.compile(
    r"\s—\s*((?i:files|verify|spec|after|blocked|descoped)|[a-z][a-z-]*)\s*:\s*")
# A list marker followed by a task box, in any spelling. A line that matches this and not
# `CHECKBOX_RE` is a task no counter reads: another marker (`* [ ] x`), an empty or padded box
# (`- [] x`, `- [  ] x`), a missing space (`-[ ] x`, `- [ ]x`) or a box with no title. The box
# holds nothing but spaces and one state; `[x](u)` and `[x][ref]` are links, `*[x]*` is emphasis.
TASK_BOX_RE = re.compile(
    r"^\s*(?!\*\[[^\]]*\]\*)(?:[-*+]|\d{1,9}[.)])\s*\[\s*[xX!]?\s*\](?![(\[])")
LIST_ITEM_RE = re.compile(r"(?P<marker>[-*+]|\d{1,9}[.)])(?P<gap>\s+|$)")
# A fence at any indent, or opened on a list item's own line (`  - ```). A backtick fence carries
# no backtick after the mark: that is inline code.
ITEM_FENCE_RE = re.compile(
    r"^\s*(?:(?:[-*+]|\d{1,9}[.)])\s+)*(?P<mark>`{3,}(?=[^`]*$)|~{3,})")
MALFORMED_TASK_REMEDY = ("write each task as `- [ ] <id> <title>`: replace the list marker with `- `, "
                         "put one space, `x` or `!` in the box and a space after it; an example goes "
                         "in a closed fence, indented at least as far as the fence")
TASK_ID_RE = re.compile(r"^(\d+(?:\.\d+)*)\b")
# A composite's spec-item label (`S1`, `S2`…) written at the head of a TASK item. The label is
# reserved for `— spec:` items; on a task it hides the id the commit subjects carry.
SPEC_LABEL_RE = re.compile(r"^S\d+\b")
TASK_META_KEYS = ("files", "pattern", "cwd", "verify", "constraint", "subject", "commit")
TASK_META_RE = re.compile(rf"^\s+(-\s+)?({'|'.join(TASK_META_KEYS)})\s*:\s*(.+?)\s*$",
                          re.IGNORECASE)
# An optional `- ` bullet before the key is the same line: a `  - files:` that the parser
# dropped turned the verifier's scope check into a silent `n/a`. The bullet form is the
# lowercase key only and never overrides a bare line of the same key: `  - Verify: by hand`
# is prose, and must not replace the real `verify:`.
# `constraint:` is INERT by design: the grammar admits it and `next` hands it through, but no
# command reads it. Its only consumer would be an executor sub-agent briefing itself, and the
# decision to dispatch one belongs to another spec — so the field lands first and the decision
# stays untouched. A field nobody reads costs one alternation and moves no turn.
#
# The anchor is written into a one-line grammar and read back, so the only hard requirement
# is that it holds text and stays on its line. `commit:` is both the legacy form of the same
# field — still READ from specs written before the anchor became the subject — AND, since
# `task --commit`, a form written again on purpose: a real git sha, upserted by the CLI once
# the commit that implements the task already exists. `subject:` stays the default `--check`
# writes; `commit:` is opt-in via the new flag. See `task --commit`'s help and `## Design`
# ("Decisão: o anchor task→commit é o sha") for why both anchors coexist for now.
SUBJECT_RE = re.compile(r"^[^\r\n]+$")
# A git object id, short or full — hex only. Loose on purpose (git accepts abbreviations down
# to a repo-dependent minimum well below 7), but tight enough to catch an obvious mistake like
# passing a commit MESSAGE where a sha was meant.
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
DEFAULT_META_INDENT = "      "
PARALLEL_RE = re.compile(r"^\[P\](?:\s|$)")
# `(dropped → 1.6)` — an ABANDONED task names the task that replaced it. The task id after
# the arrow is the whole payload; `->` is accepted for a keyboard without the arrow.
DROPPED_RE = re.compile(r"\(\s*dropped\s*(?:→|->)\s*(\d+(?:\.\d+)*)\s*\)", re.IGNORECASE)
BLOCKED_REASON_RE = re.compile(r"—\s*blocked\s*:\s*(.+?)\s*$", re.IGNORECASE)
# The suffix `task --descope` writes: the task was closed out of scope, its reason in `## Outcome`.
DESCOPED_RE = re.compile(r"—\s*descoped\s*:", re.IGNORECASE)


FILES_QUOTES = "\"'`"
_QUOTED_ENTRY_RE = re.compile(r"^([\"'`])(.*)\1(\s*\([^()]*\))?$")


def _unquote(entry: str) -> str:
    """`"a.py"`, `'a.py'` or `` `a.py` `` → `a.py`, the annotation kept: `"a.py" (new)` →
    `a.py (new)`. Only a quote that wraps the whole path is removed."""
    m = _QUOTED_ENTRY_RE.match(entry)
    if not m:
        return entry
    return m.group(2).strip() + (" " + m.group(3).strip() if m.group(3) else "")


def files_unreadable(entry: str) -> str | None:
    """Why one parsed `files:` entry cannot be read as a path, or None.

    What `_split_files` could not normalise is left here: a `[` or `]` without its pair (a
    list bracket the line did not close) or a quote at either end. `app/[id].tsx` is
    balanced and reads as a path."""
    if entry.count("[") != entry.count("]"):
        return "an unpaired `[` or `]`"
    path = FILES_ANNOTATION_RE.sub("", entry)
    if path[:1] in FILES_QUOTES or path[-1:] in FILES_QUOTES:
        return "a stray quote"
    return None


def verify_pipe_masked(verify: str | None) -> str | None:
    """Why a task's `verify:` hides its own exit behind a pipe, or None.

    A pipeline returns the last stage's exit, so `make test | tail -1` is green over a red
    suite (spec 750's commit 397b23e). A single `|` outside quotes and outside `||` is a
    pipe; `pipefail` or `PIPESTATUS` anywhere in the command is the declared way to read the
    exit that matters, and quoted alternations (`grep -E 'a|b'`) are not pipes. Static and
    conservative on purpose: heredocs and `$(…)` are not parsed."""
    if not verify:
        return None
    if "pipefail" in verify or "PIPESTATUS" in verify:
        return None
    quote = None
    i = 0
    while i < len(verify):
        ch = verify[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "\\":
            i += 1
        elif ch == "|":
            if verify[i + 1:i + 2] == "|":
                i += 1
            else:
                return ("a pipe returns the last stage's exit, so the `verify:` can be green "
                        "over a red command")
        i += 1
    return None


# The form both pipe findings name: it reads its input to the end, so no stage dies of SIGPIPE.
PIPE_FORM = "`grep … >/dev/null`, not `grep -q`"
_PIPE_LEADERS = ("!", "if", "elif", "while", "until")
PIPE_REMEDY = ("run it with no pipe, or start the command with `set -o pipefail;` and end the "
               f"pipe in {PIPE_FORM}")


def _pipelines(command: str) -> list[tuple[list[list[str]], str]]:
    """`command` as `[(stages, operator after)]`, each stage its words with the quotes removed.
    Operators are read outside quotes only; `$(…)` and backticks stay inside their word."""
    out, stages, words = [], [], []
    word, quote, depth, i = None, None, 0, 0

    def end_word():
        nonlocal word
        if word is not None:
            words.append(word)
        word = None

    while i < len(command):
        ch, two = command[i], command[i:i + 2]
        if quote:
            if ch == "\\" and quote != "'":
                word, i = word + command[i + 1:i + 2], i + 1
            elif ch == quote:
                quote = None
            else:
                word += ch
        elif ch in "'\"`":
            quote, word = ch, word or ""
        elif ch == "\\":
            word, i = (word or "") + command[i + 1:i + 2], i + 1
        elif two == "$(" or (depth and ch == "("):
            depth += 1
            word, i = (word or "") + two[:1 + (two == "$(")], i + (two == "$(")
        elif depth:
            depth -= ch == ")"
            word += ch
        elif ch == "#" and word is None:
            break
        elif two in ("&&", "||") or ch == ";" or (ch == "&" and ">" not in (
                command[i - 1:i], command[i + 1:i + 2])):
            end_word()
            operator = two if two in ("&&", "||") else ch
            stages.append(words)
            out.append((stages, operator))
            stages, words, i = [], [], i + len(operator) - 1
        elif ch == "|" and command[i - 1:i] != ">":
            end_word()
            stages.append(words)
            words, i = [], i + (two == "|&")
        elif ch.isspace() or ch in "()":
            end_word()
        else:
            word = (word or "") + ch
        i += 1
    end_word()
    stages.append(words)
    out.append((stages, ""))
    return out


def _early_closer(words: list[str]) -> str | None:
    """The reader in one pipe stage that may exit before the end of its input, or None."""
    words = list(words)
    while words and (words[0] in ("{", "then", "do", "else", "command", *_PIPE_LEADERS)
                     or re.match(r"\w+=", words[0])):
        words.pop(0)
    if not words:
        return None
    name, args = words[0].rsplit("/", 1)[-1], words[1:]
    if name == "head":
        counts = " ".join(args)
        return None if re.search(r"(?:-[nc]\s*|--(?:lines|bytes)[= ])-\d", counts) else "head"
    if name not in ("grep", "egrep", "fgrep"):
        return None
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--":
            break
        elif arg in ("--quiet", "--silent"):
            return "grep -q"
        elif arg.split("=")[0] == "--max-count":
            return "grep -m"
        elif arg in ("--regexp", "--file"):
            skip = True
        elif arg.startswith("-") and not arg.startswith("--"):
            for at, flag in enumerate(arg[1:], 1):
                if flag in "qm":
                    return f"grep -{flag}"
                if flag in "efABCDd":
                    skip = at == len(arg) - 1
                    break
    return None


def verify_pipe_early_close(verify: str | None) -> str | None:
    """Why a task's `verify:` can exit 141 with its target present, or None.

    Execute runs every `verify:` under `pipefail`, so a reader that closes the pipe early
    (`grep -q`, `grep -m1`, `head`) kills the producer with SIGPIPE and the pipeline fails at
    random. Answers only for what `verify_pipe_masked` lets through, and only where the
    pipeline's status decides the result."""
    if not verify or verify_pipe_masked(verify) or re.search(r"\bset\s+\+o\s+pipefail\b", verify):
        return None
    pipelines = _pipelines(verify)
    errexit = any(
        words[:1] == ["set"] and ("errexit" in words
                                  or any(re.match(r"-[a-zA-Z]*e", w) for w in words))
        for stages, _ in pipelines for words in stages)
    for index, (stages, _) in enumerate(pipelines):
        reader = next(filter(None, map(_early_closer, stages[1:])), None)
        if not reader:
            continue
        conditional = stages[0][:1] and stages[0][0] in _PIPE_LEADERS
        if not conditional and _status_discarded(pipelines[index:], errexit):
            continue
        return (f"`{reader}` closes the pipe before its input ends, so the producer can die of "
                "SIGPIPE and the pipeline exit 141 under `pipefail` with the target present")
    return None


def _status_discarded(rest: list[tuple[list[list[str]], str]], errexit: bool) -> bool:
    """Whether the status of the first pipeline in `rest` never reaches the command's exit."""
    for index, (_, operator) in enumerate(rest):
        after = rest[index + 1][0] if index + 1 < len(rest) else [[]]
        if operator == "||" and after in ([["true"]], [[":"]]):
            return True
        if operator in (";", "&"):
            return not errexit and after[0][:1] not in ([], ["}"], ["fi"], ["done"])
    return False


def _split_files(val: str) -> list[str]:
    """Comma-split that respects parentheses: a comma inside `(…)` belongs to the same
    entry, so a comment like `a.md (descartável, revertido ao fim)` reads as ONE path
    instead of two invented ones the executor could not tell from real paths. Depth is
    tracked, never counted: an unbalanced `(` simply keeps the rest of the line one
    entry. Stdlib-only.

    The list form `[a, b]` is read too: a value wrapped whole in `[` `]` loses them before
    the split, and each entry loses the quotes that wrap it (`"a"`, `'a'`, `` `a` ``).
    Without it the first path carried the `[` and the last the `]`. What still cannot be
    read is reported by `files_unreadable`."""
    val = val.strip()
    if val.startswith("[") and val.endswith("]"):
        val = val[1:-1]
    return [_unquote(e) for e in _split_paren(val)]


def _split_paren(val: str) -> list[str]:
    out: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(val):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            piece = val[start:i].strip()
            if piece:
                out.append(piece)
            start = i + 1
    piece = val[start:].strip()
    if piece:
        out.append(piece)
    return out


FILES_ANNOTATION_RE = re.compile(r"\s*\(([^()]*)\)\s*$")

# THE RESERVED `files:` ANNOTATIONS — a closed grammar owned HERE and nowhere else, so no
# consumer re-derives the set. `new` marks a path about to be created, which `repo_path`
# (`quenching.common.paths`) strips for comparisons. `operational` declares a task that writes no repository file at
# all: its proof is the `verify:`. Read the pair through `is_operational` and
# `operational_entries` rather than spelling either name again.
FILES_ANNOTATIONS = ("new", "operational")
OPERATIONAL_ANNOTATION = "operational"


def _annotation(entry: str) -> str | None:
    """The trailing parenthetical of one entry, trimmed; `None` when the entry carries
    none. The reserved names are matched exactly — the grammar is closed, not a wording."""
    m = FILES_ANNOTATION_RE.search(entry)
    return m.group(1).strip() if m else None


def _files_bad_annotation(entry: str) -> str | None:
    """Any trailing parenthetical that is NOT reserved is a human comment; kept inside
    the entry, the executor receives a path that exists nowhere with the same confidence
    as a real one — the silent failure this rule closes. Return the annotation text so
    the caller can refuse the entry."""
    note = _annotation(entry)
    return None if note in FILES_ANNOTATIONS else note


def operational_entries(files: list[str]) -> list[str]:
    """Every entry that carries `(operational)` — non-empty beside a path means a MIXED
    declaration, which `validate` refuses (`sp-files-operational`)."""
    return [e for e in files if _annotation(e) == OPERATIONAL_ANNOTATION]


def is_operational(files: list[str]) -> bool:
    """A task that writes no repository file: `(operational)` IS its whole `files:`.

    Exclusive on purpose. Beside a path the marker would hide that path from the
    verifier's scope union — the one guard that makes the annotation safe — so the
    declaration is either the annotation alone or plain paths."""
    return len(files) == 1 and bool(operational_entries(files))


def _inline_meta(body: str) -> dict[str, str]:
    marks = list(INLINE_META_RE.finditer(body))
    # What follows `— descoped:` / `— blocked:` is the REASON, written after approval by the task
    # verbs: never contract, so a `files:`/`verify:` there (a forged or an already-saved one) is
    # not read.
    for n, m in enumerate(marks):
        if m.group(1).lower() in ("blocked", "descoped"):
            marks = marks[:n + 1]
            break
    found: dict[str, str] = {}
    for n, m in enumerate(marks):
        key = m.group(1).lower()
        if key not in ("files", "verify") or key in found:
            continue
        end = marks[n + 1].start() if n + 1 < len(marks) else len(body)
        val = body[m.end():end].strip()
        if val:
            found[key] = val
    return found


def parse_tasks(text: str) -> list[dict]:
    """Every checkbox under `## Tasks`, in order: index, explicit id, state, text, line
    number, the `[P]` marker, the optional indented metadata (`files`/`pattern`/`verify`),
    and — for a blocked task — the reason written right in the line.

    Each row also carries `kind`: `task` for a checkbox that describes work, `link` for one
    that names another spec (`— spec: #<id>`). A link carries its `label` (`S1`), its clean
    `title`, the member key in `spec` and its `after:` labels; both kinds carry `after`.

    `state` is `" "` (open), `"x"` (done) or `"!"` (blocked). The blocked marker is
    deliberately IN THE FILE rather than in sidecar state: it is what a human reads when
    they come to unblock it, and v1's hidden attempt counter was read by nobody."""
    sections = parse_sections(mask_comments(text), compute_filled=False)
    if "Tasks" not in sections:
        return []
    base = sections["Tasks"]["lineno"] + 1
    lines = sections["Tasks"]["lines"]
    out = []
    idx = 0
    section = 0
    for i, line in enumerate(lines):
        hm = HEADING_RE.match(line)
        if hm and len(hm.group(1)) == 3:
            section += 1          # a `### N.` heading starts a new task section
            continue
        m = CHECKBOX_RE.match(line)
        if not m:
            continue
        idx += 1
        state = m.group(2).lower()
        body = m.group(3).strip()
        idm = TASK_ID_RE.match(body)
        rest = body[idm.end():].lstrip() if idm else body
        parallel = bool(PARALLEL_RE.match(rest))
        blocked = BLOCKED_REASON_RE.search(body)
        spec_m = SPEC_REF_RE.search(body)
        kind = "link" if spec_m else "task"
        label = title = None
        spec = None
        after: list[str] = []
        if kind == "link":
            head = TAIL_RE.sub("", body).strip()
            label, _, title = head.partition(" ")
            spec = member_key(spec_m.group(1))
        am = AFTER_RE.search(body)
        if am:
            after = [a.strip() for a in am.group(1).split(",") if a.strip()]
        files: list[str] = []
        pattern = cwd = verify = subject = commit = None
        subject_off = commit_off = last_meta_off = files_off = None
        meta_indent = None
        bare_keys: set[str] = set()
        block_end = i + 1
        for off, cont in enumerate(lines[i + 1:], start=i + 1):
            # the task's block ends at a blank line, a non-indented line, or another
            # checkbox; anything else indented is scanned, so a wrapped prose line between
            # the checkbox and its `verify:` does not hide it.
            if not cont.strip() or cont[:1] not in (" ", "\t") or CHECKBOX_RE.match(cont):
                break
            block_end = off + 1
            mm = TASK_META_RE.match(cont)
            if not mm:
                continue
            bullet, raw_key = mm.group(1), mm.group(2)
            key, val = raw_key.lower(), mm.group(3).strip()
            if bullet and (raw_key != key or key in bare_keys):
                continue
            if not bullet:
                bare_keys.add(key)
            if meta_indent is None:
                meta_indent = cont[:len(cont) - len(cont.lstrip())]
            last_meta_off = off
            if key == "files":
                files, files_off = _split_files(val), off
            elif key == "pattern":
                pattern = val
            elif key == "cwd":
                cwd = val
            elif key == "subject":
                subject, subject_off = val, off
            elif key == "commit":
                commit, commit_off = val, off
            elif key == "verify":
                verify = val
            # `constraint:` is admitted by the grammar and read by nothing — the inert field.
            # This arm is why the dispatch is exhaustive rather than an `else: verify = val`:
            # under the open form, a `constraint:` line following `verify:` overwrote it, and
            # the loop would have run that prose as the task's shell command.
        if kind == "task":
            inline = _inline_meta(body)
            if "files" in inline and not files:
                files = _split_files(inline["files"])
            if "verify" in inline and verify is None:
                verify = inline["verify"]
        operational = is_operational(files)
        dropped_m = DROPPED_RE.search(body)
        out.append({
            "index": idx,
            "id": idm.group(1) if idm else None,
            "state": state,
            "checked": state == "x",
            "blocked": state == "!",
            "reason": blocked.group(1) if blocked else None,
            "text": body,
            # THE SPLIT THE REST OF THE TOOL READS. `kind` is `link` for an item that names
            # another spec and `task` for one that describes work; `derive_info` puts the
            # first in `info["links"]` and the second in `info["tasks"]`, so a composite's
            # progress can count both without any caller re-parsing the line.
            "kind": kind,
            "label": label,
            "title": title,
            "spec": spec,
            "after": after,
            "lineno": base + i,
            "section": section,
            "parallel": parallel,
            # THE DECLARATION IS NORMALISED HERE, ONCE. An operational task declares no
            # repository file, so every consumer receives `files: []` and the flag beside
            # it — the `files:` line keeps its grammar, the chain "no files: → tick with no
            # commit" keeps its single path, and no reader has to know the annotation.
            "files": [] if operational else files,
            "operational": operational,
            "dropped": dropped_m.group(1) if dropped_m else None,
            "descoped": bool(DESCOPED_RE.search(body)),
            "pattern": pattern,
            "cwd": cwd,
            "verify": verify,
            "subject": subject,
            "commit": commit,
            # ONE PAST the task's own last line — checkbox plus every indented metadata
            # line under it, exactly the span `block_end` already tracked to find the
            # metadata. Exists so a caller can slice `lines[lineno:blockEndLineno]` and get
            # the task's literal source text, verbatim, with nothing re-rendered. The
            # `github` backend is the first reader: a task's raw block IS what a sub-issue
            # stores, so `checked`/`blocked` round-trip by re-parsing the same text through
            # THIS function again on read, rather than the backend inventing its own
            # encoding of state.
            "blockEndLineno": base + block_end,
            # where the anchor line is, and where one would go — so `task` upserts it
            # mechanically instead of the caller doing string surgery on the file. Both
            # forms are tracked because both are read AND, as of `task --commit`, both can be
            # written: `subject:` by `--check --subject`, `commit:` by `--check --commit` once
            # the real sha exists. A spec written before either form applied to it carries
            # only whichever one it has, and `--uncheck` must still be able to drop it.
            "filesLineno": (base + files_off) if files_off is not None else None,
            "subjectLineno": (base + subject_off) if subject_off is not None else None,
            "commitLineno": (base + commit_off) if commit_off is not None else None,
            # After the last metadata line when there is one; otherwise after the WHOLE
            # block, not under the checkbox's first physical line. A task with no `files:`
            # or `verify:` whose text wraps was being cut in half by its own `subject:`.
            "metaInsertAt": base + ((last_meta_off + 1) if last_meta_off is not None
                                    else block_end),
            "metaIndent": meta_indent or DEFAULT_META_INDENT,
        })
    return out


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _open_items(line: str, items: list[int]) -> list[int]:
    """The content columns of the list items open after `line`, given those open before it. A
    marker four columns or more inside its container is text, not an item."""
    at = _indent(line)
    items = [n for n in items if n <= at]
    while (m := LIST_ITEM_RE.match(line, at)) and at - (items[-1] if items else 0) < 4:
        gap = len(m.group("gap"))
        at = m.end("marker") + (gap if 0 < gap < 5 and m.end() < len(line) else 1)
        items.append(at)
    return items


def _fence_end(lines: list[str], at: int, items: list[int]) -> tuple[int, bool] | None:
    """Where the fence opened at `lines[at]` stops: the index of the next line to read, and
    whether the lines before it are an example. None when the line opens no fence. `items` holds
    the content columns of the list items open above it.

    Within three spaces `FENCE_RE` decides, the rule `parse_sections` holds. Deeper, or on a list
    item's own line, a line indented less than the opening mark, other than a closing mark, makes
    the fence hide nothing."""
    if m := FENCE_RE.match(lines[at]):
        mark = m.group(1)
        if not ITEM_FENCE_RE.match(lines[at]):      # inline code
            return at + 1, False
        for i in range(at + 1, len(lines)):
            m = FENCE_RE.match(lines[i])
            if m and m.group(1)[0] == mark[0] and len(m.group(1)) >= len(mark):
                return i + 1, True
        return at + 1, False
    m = ITEM_FENCE_RE.match(lines[at])
    if not m:
        return None
    mark, opening = m.group("mark"), m.start("mark")
    inner = _open_items(lines[at], items)
    column = max((n for n in inner if n <= opening), default=0)
    # Four columns or more inside its item, markdown reads the mark as text: the lines under it
    # are text too, up to one that reaches an item still open deeper than the line.
    is_text = opening - column > 3
    start = _indent(lines[at])
    deeper = min((n for n in items if n > start), default=None) if is_text else None
    example = True
    for i in range(at + 1, len(lines)):
        line, indent = lines[i].strip(), _indent(lines[i])
        if not line:
            continue
        if len(line) >= len(mark) and not line.strip(mark[0]):
            if is_text or indent < column:
                # A mark that markdown reads as a new opening is read again as one.
                return i + (indent - column > 3), example
            if indent - column <= 3:
                return i + 1, example
        if indent < opening or (deeper is not None and indent >= deeper):
            example = False
            if is_text:
                return at + 1, False
        if indent < column:
            return i, False
    return (at + 1 if is_text else len(lines)), False


def _section_fenced(lines: list[str]) -> set[int]:
    """The indexes `parse_sections` reads inside a fence: `FENCE_RE` marks alone, in order."""
    out: set[int] = set()
    fence: str | None = None
    for i, line in enumerate(lines):
        if m := FENCE_RE.match(line):
            mark = m.group(1)
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence):
                fence = None
        elif fence is not None:
            out.add(i)
    return out


def example_lines(lines: list[str]) -> set[int]:
    """The indexes of `lines` inside a closed code fence at any indent. A fence never closed
    hides nothing."""
    lines = [ln.expandtabs(4) for ln in lines]
    out: set[int] = set()
    fenced = _section_fenced(lines)
    items: list[int] = []
    i = 0
    while i < len(lines):
        end, example = _fence_end(lines, i, items) or (i + 1, False)
        if example:
            # A fence within three spaces hides only what the section parser also reads as fenced.
            out |= fenced & set(range(i, end)) if FENCE_RE.match(lines[i]) else set(range(i, end))
        if lines[i].strip():
            items = _open_items(lines[i], items)
        i = end
    return out


@lru_cache(maxsize=4096)
def _malformed_lines(text: str) -> tuple[tuple[int, str], ...]:
    """What `malformed_tasks` answers, kept per document: every composite asks of each member."""
    tasks = parse_sections(mask_comments(text), compute_filled=False).get("Tasks")
    if not tasks:
        return ()
    lines, first = [ln.expandtabs(4) for ln in tasks["lines"]], tasks["lineno"] + 2
    hidden = example_lines(lines)
    return tuple((first + n, tasks["lines"][n].strip()) for n, line in enumerate(lines)
                 if n not in hidden and TASK_BOX_RE.match(line) and not CHECKBOX_RE.match(line))


def malformed_tasks(text: str) -> list[dict]:
    """The `## Tasks` lines of a spec document that carry a task box the grammar does not
    read, as `{line, text}` with a 1-based document line. `parse_tasks` skips every one, so
    each reader that reports work as finished asks this first. A commented example is not a
    task, nor one in a closed fence at any indent; a fence never closed hides nothing."""
    return [{"line": line, "text": raw} for line, raw in _malformed_lines(text)]


def malformed_tasks_error(info: dict, refused: str) -> dict | None:
    """The refusal a verb answers with while `info` holds a malformed task, or None."""
    bad = malformed_tasks(info["text"])
    if not bad:
        return None
    named = "; ".join(f"line {t['line']}: `{t['text']}`" for t in bad)
    return {"code": "sp-task-malformed", "exit": 2, "id": info.get("id"), "malformedTasks": bad,
            "message": f"{refused} — {len(bad)} line(s) of ## Tasks carry a task box "
                       f"not written as `- [ ] `, so they are not read as tasks ({named}); "
                       f"{MALFORMED_TASK_REMEDY}"}


def spec_label_tasks(tasks: list[dict]) -> list[dict]:
    """The task items of a spec with NO member that are written as `S<n> …`: the shape reserved
    for a composite's spec items. The parser reads the item as a task with no id, so `next`
    returns no task and `task --check 1.1` refuses it. A spec with at least one `— spec:` item
    is a composite and is not judged here."""
    if any(t["kind"] == "link" for t in tasks):
        return []
    return [t for t in tasks if t["kind"] == "task" and t["id"] is None
            and SPEC_LABEL_RE.match(t["text"])]


def task_contract(t: dict) -> tuple:
    """What a task promises: its words, its proof and its scope. State and `subject:` are the
    task verbs' to write, so they are not part of it."""
    return (TAIL_RE.sub("", t["text"]).strip(), t["verify"], t["files"], t["operational"],
            t["cwd"])


def verify_pipe_write_error(old: list[dict], new: list[dict], refused: str) -> dict | None:
    """The refusal of a write that leaves a new or changed open task with a `verify:` the commit
    would refuse, or None. An open task the write does not touch and a checked one pass, so a
    spec that already carries either stays writable."""
    untouched = [task_contract(t) for t in old if not t["checked"]]
    bad = []
    for t in new:
        if t["kind"] == "link" or t["checked"]:
            continue
        if (contract := task_contract(t)) in untouched:
            untouched.remove(contract)
        elif why := verify_pipe_masked(t["verify"]):
            bad.append((t["id"] or f"#{t['index']}", t["verify"], why))
    if not bad:
        return None
    named = "; ".join(f"task {ident} declares `verify: {verify}`" for ident, verify, _ in bad)
    return {"code": "sp-verify-pipe-masked", "exit": 2, "tasks": [ident for ident, _, _ in bad],
            "message": f"{refused} — {named} — {bad[0][2]}; {PIPE_REMEDY}"}


def task_progress(tasks: list[dict]) -> tuple[int, int, int]:
    """(checked, blocked, total)."""
    return (sum(1 for t in tasks if t["checked"]),
            sum(1 for t in tasks if t["blocked"]),
            len(tasks))


def spec_progress(info: dict) -> tuple[int, int, int]:
    """`task_progress` of a whole spec: each malformed line counts in the total as not done, so no
    reader of the count calls the spec complete over it."""
    checked, blocked, total = task_progress(info.get("tasks") or [])
    return checked, blocked, total + len(info.get("malformed") or [])


def malformed_lines(info: dict) -> list[str]:
    """One reason per malformed task line of an open spec, naming the line."""
    return [f"sp-task-malformed: line {t['line']} `{t['text']}` is not read as a task"
            for t in info.get("malformed") or []]


def malformed_field(info: dict) -> dict:
    """`{"malformedTasks": [...]}` for a payload, or `{}` when there is none to name."""
    return {"malformedTasks": info["malformed"]} if info.get("malformed") else {}
