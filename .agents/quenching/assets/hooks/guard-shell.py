"""PreToolUse(Bash|PowerShell) guard for the git flow rules a shell call can break.

Denies:

* `git push --force`/`-f` without `--force-with-lease`;
* `gh pr merge --admin`, and `az repos pr update|create --bypass-policy true`;
* under `shared.git.worktreeGuard`, a `git switch` or `git checkout` that moves the primary
  checkout off its branch (`judge_switch`): the default, integration and release branches, a new
  branch (`-b`, `-c`, `--orphan`, `--track`), a file restore and any linked worktree pass; `-B`, `-C`
  and `--force-create` over a branch that already exists are denied, and `--force` creates nothing;
* `git clean` with `-f` twice in a primary checkout that holds slots in `.worktrees/`, also run by
  `env`, `sudo`, `xargs`, `sh -c`, `eval` and their like (`judge_wrapped`);
* in the integration flow (`shared.git.integrationBranch` declared), `gh pr edit --base <release>`,
  whose head the command does not say, and `gh pr create --base <release>` (or its alias `pr new`)
  and `az repos pr create --target-branch <release>` from any branch but the integration one;
  under `shared.git.promotion: selective` the head the command declares (`--head`,
  `--source-branch`), else the checked-out branch, passes when every merge base it has with
  `origin/<integration>` is in `origin/<release>` (git calls of 5 s, asked only for such a PR; a
  head that does not resolve, or git that does not answer, denies).
  There the integration branch is never the head, nor is a detached checkout with none declared, nothing but a plain `git push` may run
  before the PR in the same command (`plain_push`) and bash may expand nothing in it (`expands`):
  the head is judged before the command runs, from its text.

Asks before (`ask`; denied where no one can answer, `can_ask`):

* `git push` that publishes, a `--force-with-lease` one and a remote branch deletion included;
* `git branch -d`/`-D`/`--delete`.

These two are also read inside `sh -c`, `pwsh -Command`, `cmd /c`, `eval`, `env`, `xargs`, `sudo`
and their like, where a forced push is denied.

Warns on:

* a raw `gh pr merge`, and a raw `az repos pr update --status completed` or `--auto-complete true`;
* `git worktree add` to a place that is not a `<repo>-slot-N` slot of the repository, or with
  `--detach`: denied instead when `shared.git.worktreeGuard` is true;
* `cp`, `ln`, `rsync`, `install` or `mv` of a `.env*` file (not an `.example` template) to a
  place outside the checkout;
* a branch created outside `shared.git.branchPattern` (opt-in);
* `git commit --amend` or `git rebase` when `HEAD` is already in its upstream (the one process this
  body starts, only when the text matches);
* a `git commit -m` subject matching none of `shared.git.subjectPatterns`;
* a loop left in the background: `nohup`, a final `&`, or `while`/`until` with `sleep` and no
  `timeout`.

The command is tokenized after a quote-aware pass drops comments and heredoc bodies, so text that
only mentions a flag (an echo, a quoted message) stays silent. The checked-out branch is read from
`HEAD` without a process, in the event's `cwd` as moved by a preceding `cd` or `git -C`. It is not
a security boundary: it reads the command text, so an alias or a variable goes unseen. A command
that does not tokenize is read once more line by line, its unpaired quotes as plain characters, and
only that reading's denials count. Fails open: an unreadable configuration or any crash prints `{}`.

Runs under `python3 -I` and imports nothing of `cq`.
"""
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time

FAST = re.compile(r"git|gh|az[\s\S]*repos|nohup|sleep|&|\.env")
CONTINUATION = re.compile(r"\\\r?\n")  # a `\`+newline joined by the verdict and by FAST, `\r\n` included
CR_MARK = "\x01"  # stands for the CR that `\` escapes in the split reading: not whitespace
RED = os.path.join(".quenching", "red")
SECRET_PROGRAMS = ("cp", "ln", "rsync", "install", "mv")
SECRET = re.compile(r"^\.env(\..+)?$")
SECRET_TEMPLATES = (".example", ".sample", ".template", ".dist")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
HEREDOC = re.compile(r"<<-?[ \t]*(\\?)(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")  # the fallback of heredoc_at
METACHARACTERS = " \t\n;&|<>()"  # what ends bash's here-document delimiter word
PREFIXES = ("then", "do", "else", "elif", "if", "!", "{", "time", "sudo", "env", "nohup",
            "command", "exec", "while", "until")
# The programs among them, with `timeout`: also read when called by path or as `.exe`.
WRAPPERS = ("time", "sudo", "env", "nohup", "command", "timeout")
SEPARATORS = ";&|()\n"
# git's global options that take their value as the next word; every other `-x`/`--x` is a flag.
GLOBAL_VALUE_OPTIONS = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
                        "--config-env")


# The seconds the extra readings may run, counted from the start of `judge`: well under the
# dispatcher's `--deadline=25`, which prints `{}` when it is reached. The base reading has no budget.
EXTRAS_BUDGET = 10.0
_deadline: float | None = None  # set only while the extra readings run


class Overrun(Exception):
    """The budget of the extra readings ran out: the reading that raises it is discarded."""


def budget_spent() -> bool:
    return _deadline is not None and time.monotonic() > _deadline


def spent() -> bool:
    """Whether the budget ran out; a budget that fails, or answers anything but True, has not, so the
    extra readings run as they did with no budget."""
    try:
        return budget_spent() is True
    except Exception:
        return False


def check() -> None:
    if _deadline is not None and spent():
        raise Overrun()


# --- reading the command -------------------------------------------------------------------------

ANSI_ESCAPES = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": CR_MARK,
                "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}


def ansi_word(command: str, position: int) -> tuple[int, str] | None:
    """`(end, word)` of the `$'...'` at `position` as bash expands it in a delimiter: `\\n`, `\\t`,
    `\\'`, octal, `\\x`, `\\u`, `\\c` and the rest of its escapes. An escaped CR is the CR marker,
    which no line of the `igncr` reading carries, so that body never closes. None when it never closes."""
    position += 2
    word = []
    while position < len(command) and command[position] != "'":
        char = command[position]
        if char != "\\" or position + 1 >= len(command):
            word.append(char)
            position += 1
            continue
        following = command[position + 1]
        position += 2
        if following in ANSI_ESCAPES:
            word.append(ANSI_ESCAPES[following])
        elif following in "01234567":
            digits = re.match(r"[0-7]{0,2}", command[position:]).group()
            word.append(chr(int(following + digits, 8) & 0xFF))
            position += len(digits)
        elif following in "xuU":
            size = {"x": 2, "u": 4, "U": 8}[following]
            digits = re.match(r"[0-9A-Fa-f]{0,%d}" % size, command[position:]).group()
            if digits:
                word.append(chr(min(int(digits, 16), 0x10FFFF)))
                position += len(digits)
            else:
                word.append("\\" + following)
        elif following == "c" and position < len(command):
            word.append(chr(ord(command[position].upper()) ^ 0x40) if command[position] != "\\" else "\x1c")
            position += 1
        else:
            word.append("\\" + following)
    return (position + 1, "".join(word)) if position < len(command) else None


def heredoc_at(command: str, index: int) -> tuple[int, str] | None:
    """`(end, delimiter)` of the here-document opened by the `<<` at `index`, else None. The
    delimiter is bash's word after its quote removal: up to the next unquoted metacharacter; `'...'`
    literal; `"..."` where `\\` escapes only `\\`, `$`, `` ` ``, `"` and the newline; `$'...'` with
    its escapes expanded and `$"..."` read as `"..."`; an unquoted `\\` escaping the next character.
    The CR marker glued to it is part of it (`<<EOF\\r` closes on `EOF\\r` in the Linux reading). A
    word that starts with a digit opens nothing, so `$((1<<2))` stays arithmetic."""
    if not command.startswith("<<", index) or command[index - 1:index] == "<" \
            or command.startswith("<", index + 2):
        return None
    position = index + 3 if command.startswith("-", index + 2) else index + 2
    while position < len(command) and command[position] in " \t":
        position += 1
    start, word = position, []
    while position < len(command) and command[position] not in METACHARACTERS:
        char = command[position]
        if char == "\\":
            if command.startswith("\n", position + 1):
                position += 2
                continue
            word.append(command[position + 1:position + 2])
            position += 2
        elif command.startswith("$'", position):
            found = ansi_word(command, position)
            if found is None:
                return None
            position, text = found
            word.append(text)
        elif char == "'":
            close = command.find("'", position + 1)
            if close < 0:
                return None
            word.append(command[position + 1:close])
            position = close + 1
        elif char == '"' or command.startswith('$"', position):
            position += 1 if char == '"' else 2
            while position < len(command) and command[position] != '"':
                if command[position] == "\\" and position + 1 < len(command):
                    following = command[position + 1]
                    if following != "\n":
                        word.append(following if following in "\\$`\"" else "\\" + following)
                    position += 2
                else:
                    word.append(command[position])
                    position += 1
            if position >= len(command):
                return None
            position += 1
        else:
            word.append(char)
            position += 1
    if position == start or command[start].isdigit():
        return None
    return position, "".join(word)


def plain_word_at(command: str, index: int) -> tuple[int, str] | None:
    """`(end, delimiter)` of the opener at `index` read as bash's word with its quotes dropped and
    nothing inside them unescaped (`"E\\\\F"` is `E\\\\F`, `$'EOF'` is `$EOF`): the reading of the
    delimiter before `heredoc_at`, kept as one more reading, since a word that closes later than
    bash's leaves its lines to the extra reading of the text the heredoc swallowed."""
    if not command.startswith("<<", index) or command[index - 1:index] == "<" \
            or command.startswith("<", index + 2):
        return None
    position = index + 3 if command.startswith("-", index + 2) else index + 2
    while position < len(command) and command[position] in " \t":
        position += 1
    start, word = position, []
    while position < len(command) and command[position] not in METACHARACTERS:
        char = command[position]
        if char == "\\":
            if command.startswith("\n", position + 1):
                position += 2
                continue
            word.append(command[position + 1:position + 2])
            position += 2
        elif char in "'\"":
            close = command.find(char, position + 1)
            if close < 0:
                return None
            word.append(command[position + 1:close])
            position = close + 1
        else:
            word.append(char)
            position += 1
    if position == start or command[start].isdigit():
        return None
    return position, "".join(word)


def legacy_heredoc_at(command: str, index: int) -> tuple[int, str] | None:
    """The opener as read before bash's word: the fallback when `heredoc_at` raises."""
    found = HEREDOC.match(command, index)
    if not found or command[index - 1:index] == "<":
        return None
    end = found.end()
    while command.startswith(CR_MARK, end):
        end += 1
    return end, found.group(3) + command[found.end():end]


RECURSION_REASON = ("the command nests more heredocs than the guard can read (the reading hit Python's "
                    "recursion limit), so what runs after them is never judged: split it into smaller commands.")
# How deep the readings of heredocs that never close may nest before the command is denied as
# unreadable (`RECURSION_REASON`): each level reads the rest of the command again, so the recursion
# limit alone is reached only after seconds that a loaded host can stretch past `--deadline=25`.
TAIL_DEPTH = 64
_depth = 0
DELIMITERS = ("regex", "bash", "word")  # the readings of the heredoc delimiter, in the order they run


def opener(command: str, index: int, delimiter: str = "bash") -> tuple[int, str] | None:
    """The opener at `index` in one reading of the delimiter: `regex`, the regex of the base reading
    alone, which every verdict keeps; `bash`, bash's word after its quote removal (`heredoc_at`);
    `word`, the word with its quotes only dropped (`plain_word_at`). The last two fall back to the
    regex when they fail."""
    if delimiter == "regex":
        return legacy_heredoc_at(command, index)
    try:
        found = (plain_word_at if delimiter == "word" else heredoc_at)(command, index)
        if found is None or (isinstance(found, tuple) and len(found) == 2
                             and isinstance(found[0], int) and isinstance(found[1], str)):
            return found
    except Exception:  # the new reading of the delimiter failing discards it alone
        pass
    return legacy_heredoc_at(command, index)  # as does one that returns anything but its pair


def ansi_quote(command: str, index: int) -> tuple[int, str] | None:
    """`(end, word)` of the ANSI-C quote `$'...'` at `index`, else None when it never closes: `\\`
    escapes the next character, so `$'it\\'s'` is the word `it's`."""
    end, word = index + 2, []
    while end < len(command) and command[end] != "'":
        if command[end] == "\\" and end + 1 < len(command):
            following = command[end + 1]
            word.append(following if following in "'\\\"" else command[end:end + 2])
            end += 2
        else:
            word.append(command[end])
            end += 1
    return (end + 1, "".join(word)) if end < len(command) else None


def closing(command: str, index: int, delimiter: str, paren: bool) -> tuple[bool, int]:
    """`(closed, index)` after the body that starts at `index`: the first line that is the
    delimiter (blanks around it ignored), or with `paren` that starts with the delimiter and `)`.
    Only a line holding the delimiter can close, so the search jumps between its occurrences."""
    if not delimiter:  # every position holds the empty word: read line by line
        while index < len(command):
            end = command.find("\n", index)
            end = len(command) if end < 0 else end
            line, index = command[index:end], end + 1
            stripped = line.strip()
            if stripped == delimiter:
                return True, index
            if paren and stripped.startswith(")"):
                return True, end - len(line) + line.index(delimiter)
        return False, index
    found = command.find(delimiter, index)
    while found >= 0:
        start = command.rfind("\n", index, found) + 1 or index
        end = command.find("\n", found)
        end = len(command) if end < 0 else end
        line = command[start:end]
        stripped = line.strip()
        if stripped == delimiter:
            return True, end + 1
        if paren and stripped.startswith(delimiter + ")"):
            return True, start + line.index(delimiter) + len(delimiter)
        found = command.find(delimiter, end)
    return False, len(command)


def strip_noise(command: str, split: bool = False, tails: list | None = None, ansi: bool = False,
                inline: bool = False, deferred: bool = False, paren: bool = False,
                delimiter: str = "bash") -> str:
    """The command without comments, heredoc bodies and line continuations, in one of two readings
    of the CR. By default `igncr`: every CR is removed, so `\\`+CRLF is a continuation. With `split`,
    bash on Linux: every CR (raw, glued to a word, or escaped by `\\`) is a literal character of the
    word (here the non-blank `CR_MARK`, never whitespace) and an LF after it ends the command.
    A heredoc that never closes swallows the rest, as bash reads it; the swallowed text is appended
    to `tails`, a reading of its own that the caller judges apart. With `ansi`, a `$'...'` is read
    as bash's ANSI-C quote (`\\'` does not close it) and written back as a single-quoted word. With
    `inline`, a heredoc that never closes swallows nothing: its lines stay in the text, read as
    commands. With `deferred`, the bodies start at the first newline outside quotes, as bash reads
    them, never at a newline inside a quote opened on the `<<` line. With `paren`, a line that is
    the delimiter followed by `)` also closes the body, as bash 5.2 reads `EOF)` in a `$(...)`. With
    `delimiter`, the reading of the heredoc delimiter `opener` takes: bash's word by default."""
    command = command.replace("\r", CR_MARK if split else "")
    out: list[str] = []
    quote, pending, substitution, index = None, [], False, 0
    while index < len(command):
        char = command[index]
        if char == "\n":
            check()
        if char == "\\" and quote != "'":
            if index + 1 >= len(command):
                index += 1  # a dangling `\` ends the command: it must not fail the reading and hide what precedes it
            elif command[index + 1] == "\n":
                index += 2
            else:
                out.append(command[index:index + 2])
                index += 2
            continue
        if ansi and quote is None and command.startswith("$'", index):
            found = ansi_quote(command, index)
            if found:
                index, word = found
                out.append("'" + word.replace("'", "'\\''") + "'")
                continue
        if quote:
            if char == quote:
                quote, substitution = None, False
            elif quote == '"' and command.startswith("$(", index):
                substitution = True
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or command[index - 1] in " \t\n;&|("):
            end = command.find("\n", index)
            index = len(command) if end < 0 else end
            continue
        if char == "<" and (quote is None or (quote == '"' and substitution)):
            found = opener(command, index, delimiter)
            if found:
                end, word = found
                pending.append(word)
                out.append(command[index:end])
                index = end
                continue
        out.append(char)
        index += 1
        if char == "\n" and pending and not (deferred and quote and not (quote == '"' and substitution)):
            for word in pending:
                start = index
                closed, index = closing(command, index, word, paren)
                if not closed and inline:
                    index = start
                    break
                if not closed and tails is not None and command[start:]:
                    tails.append(command[start:])
            pending = []
    return "".join(out)


def lex(text: str, literal: bool = False) -> list[str]:
    """`shlex` posix with the separators as punctuation; `literal` reads quotes and `\\` as plain
    characters, which never raises."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=SEPARATORS + "<>")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    if literal:
        lexer.quotes, lexer.escape = "", ""
    return list(lexer)


def substitution_end(command: str, index: int) -> int:
    """The index of the `)` closing the `$(` whose text starts at `index`, reading quotes and nested
    parentheses; `len(command)` when none closes it, as bash reads the rest into it."""
    depth, quote = 1, None
    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(command)


def quoted_substitutions(command: str) -> list[str]:
    """The text of each `$(...)` inside double quotes: the lexer reads it as part of one word, and
    bash runs it as a command. `$((` is arithmetic and runs nothing; a comment is skipped."""
    found, quote, index = [], None, 0
    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote == "'":
            if char == "'":
                quote = None
        elif quote == '"':
            if char == '"':
                quote = None
            elif command.startswith("$(", index) and not command.startswith("$((", index):
                end = substitution_end(command, index + 2)
                found.append(command[index + 2:end])
                index = end + 1
                continue
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or command[index - 1] in " \t\n;&|("):
            end = command.find("\n", index)
            if end < 0:
                break
            index = end
            continue
        index += 1
    return found


def backtick_substitutions(text: str) -> list[str]:
    """The text of each backtick substitution outside single quotes; `text` has no comment and no
    heredoc body."""
    found, quote, index, opened = [], None, 0, None
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if char == "`" and quote != "'":
            if opened is None:
                opened = index + 1
            else:
                found.append(text[opened:index])
                opened = None
        elif opened is None and char in "'\"":
            quote = None if quote == char else quote or char
        index += 1
    return found


def bare_shell(words: list[str]) -> bool:
    """Whether the segment is a shell that runs what it reads: no script and no `-c`."""
    words = command_words(without_redirects(words))
    return bool(words) and program(words[0]) in SHELLS and all(
        word == "-" or (word.startswith("-") and not re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", word))
        for word in words[1:])


def heredoc_free(command: str) -> tuple[list[str], list[str]]:
    """`(lines outside a heredoc body, the bodies a shell reads)`."""
    lines, outside, fed, index = command.split("\n"), [], [], 0
    while index < len(lines):
        line = lines[index]
        outside.append(line)
        index += 1
        opened = HEREDOC.search(line) if "<<" in line else None
        if not opened:
            continue
        try:
            tokens = lex(line)
        except ValueError:
            continue
        if not any(token.startswith("<<") and token != "<<<" for token in tokens):
            continue  # a `<<` inside quotes opens nothing
        body = []
        while index < len(lines) and lines[index].lstrip("\t") != opened[3]:
            body.append(lines[index])
            index += 1
        index += 1
        if any(bare_shell(words) for words in segments(tokens)):
            fed.append("\n".join(body))
    return outside, fed


def fed_scripts(command: str) -> list[str]:
    """The literal text the command hands to a shell's input: a here-string, a heredoc, or an
    `echo`/`printf` piped into it."""
    if "<<" not in command and "|" not in command:
        return []
    outside, fed = heredoc_free(command)
    try:
        tokens = lex(strip_noise("\n".join(outside)))
    except ValueError:
        return fed
    previous, words, piped = [], [], False
    for token in [*tokens, "\n"]:
        if not is_separator(token):
            words.append(token)
            continue
        if words:
            if bare_shell(words):
                if "<<<" in words[:-1]:
                    fed.append(words[words.index("<<<") + 1])
                elif piped:
                    said = command_words(without_redirects(previous))
                    if said and program(said[0]) in ("echo", "printf"):
                        args = said[1:]
                        while args and args[0] in ("-n", "-e", "-E", "--"):
                            args = args[1:]
                        glue = " " if program(said[0]) == "echo" else "\n"
                        fed.append(glue.join(args).replace("\\n", "\n"))
            previous, words = words, []
        piped = token in ("|", "|&")
    return fed


def indirect_scripts(command: str, split: bool, ansi: bool, **mode) -> list[str]:
    """What the command runs besides its own words: `$(...)` inside double quotes, backticks and
    the literal text fed to a shell."""
    found = quoted_substitutions(command)
    if "`" in command:
        found += backtick_substitutions(strip_noise(command, split, ansi=ansi, **mode))
    return found + fed_scripts(command)


def tokens_of(command: str, split: bool = False, tails: list | None = None,
              ansi: bool = False, **mode) -> list[str]:
    return lex(strip_noise(command, split, tails, ansi, **mode))


def tolerant_tokens(command: str, split: bool = False, ansi: bool = False, **mode) -> list[str]:
    """The tokens of a command that does not tokenize whole, one logical line at a time (the
    continuations joined, closed heredoc bodies removed): a line that still fails reads its quotes
    and `\\` as plain characters."""
    tokens: list[str] = []
    for line in strip_noise(command, split, ansi=ansi, **mode).split("\n"):
        check()
        try:
            tokens += lex(line)
        except ValueError:
            tokens += lex(line, literal=True)
        tokens.append("\n")
    return tokens


def prefix_tokens(command: str, split: bool = False, ansi: bool = False, **mode) -> list[str]:
    """The tokens a reading that does not tokenize yields before the word it fails on: what precedes
    an unclosed quote, read with no line splitting and no literal quotes, apart from `tolerant_tokens`."""
    lexer = shlex.shlex(strip_noise(command, split, ansi=ansi, **mode), posix=True,
                        punctuation_chars=SEPARATORS + "<>")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    tokens: list[str] = []
    try:
        for token in lexer:
            tokens.append(token)
            if "\n" in token:
                check()
    except ValueError:
        pass
    return tokens


def is_separator(token: str) -> bool:
    return bool(token) and set(token) <= set(SEPARATORS)


def segments(tokens: list[str]) -> list[list[str]]:
    found: list[list[str]] = [[]]
    for token in tokens:
        if is_separator(token):
            found.append([])
        else:
            found[-1].append(token)
    return [words for words in found if words]


def program(word: str) -> str:
    return os.path.basename(word).lower().removesuffix(".exe")


def command_words(words: list[str], by_path: bool = True) -> list[str]:
    """The segment from its program on: assignments, shell keywords and wrappers skipped. `by_path`
    also reads a wrapper by its program name (`/usr/bin/env`, `env.exe`); a caller that would allow
    more because of it (a `cd`, a `timeout`) reads the bare form only."""
    while words:
        head = words[0]
        if by_path and not ASSIGNMENT.match(head) and program(head) in WRAPPERS:
            head = program(head)
        if ASSIGNMENT.match(head) or head in PREFIXES:
            words = words[1:]
        elif head == "timeout":
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[2:] if words[0] in ("-s", "-k", "--signal", "--kill-after") \
                    else words[1:]
            words = words[1:]  # the duration
        else:
            break
    return words


def without_redirects(words: list[str]) -> list[str]:
    """The segment's words, each redirection dropped with its descriptor and its target."""
    kept: list[str] = []
    skip = False
    for word in words:
        if word and set(word) <= set("<>&|") and set(word) & set("<>"):
            if kept and kept[-1].isdigit():
                kept.pop()
            skip = True
        elif skip:
            skip = False
        else:
            kept.append(word)
    return kept


def git_call(words: list[str], directory):
    """`(subcommand, arguments, directory)` of a `git` invocation, else None."""
    if not words or os.path.basename(words[0]) != "git":
        return None
    rest = words[1:]
    while rest and rest[0].startswith("-"):
        if rest[0] in GLOBAL_VALUE_OPTIONS:
            if rest[0] == "-C" and len(rest) > 1:
                directory = moved(directory, rest[1])
            rest = rest[2:]
        else:
            rest = rest[1:]
    return (rest[0], rest[1:], directory) if rest else None


def gh_call(words: list[str]) -> list[str] | None:
    """The words after `gh`, its `-R`/`--repo` option dropped and the two words of the command first
    (`subcommand_first`), else None."""
    if not words or os.path.basename(words[0]) != "gh":
        return None
    rest, kept = words[1:], []
    while rest:
        if rest[0] in ("-R", "--repo"):
            rest = rest[2:]
        elif rest[0].startswith(("--repo=", "-R")):
            rest = rest[1:]
        else:
            kept.append(rest[0])
            rest = rest[1:]
    return subcommand_first(kept)


def subcommand_first(args: list[str]) -> list[str]:
    """`pr -B main create` as `pr create -B main`: gh takes an option before the subcommand and, as
    the group does not know it, reads the next word as its value unless it has a `=` or is a longer
    short option (`-Bmain`)."""
    names: list[str] = []
    options: list[str] = []
    index = 0
    while index < len(args) and len(names) < 2:
        arg = args[index]
        size = 1
        if not arg.startswith("-"):
            names.append(arg)
        else:
            if "=" not in arg and (arg.startswith("--") or len(arg) == 2):
                size = 2
            options += args[index:index + size]
        index += size
    return names + options + args[index:]


def az_call(words: list[str]) -> list[str] | None:
    """The words after `az repos pr` of an `az repos pr <subcommand>` call, else None. The call is `az repos pr`
    when ANY position after `az` holds `repos` followed by `pr`: a global option (`--only-show-errors`,
    `-o json`, `--query repos`) may sit between them, and its value may itself be the word `repos`, so the
    call is read by the most restrictive case."""
    if len(words) < 4 or os.path.basename(words[0]) != "az":
        return None
    for index in range(1, len(words) - 2):
        if words[index:index + 2] == ["repos", "pr"]:
            return words[index + 1:]
    return None


def option_value(args: list[str], long: str, short: str) -> str | None:
    """The value of `--long x`, `--long=x`, `-s x` or `-sx`; the last one wins."""
    value = None
    for index, arg in enumerate(args):
        if arg in (long, short):
            value = args[index + 1] if index + 1 < len(args) else None
        elif arg.startswith(long + "="):
            value = arg[len(long) + 1:]
        elif arg.startswith(short) and not arg.startswith("--") and len(arg) > len(short):
            value = arg[len(short):].lstrip("=")
    return value


# --- reading the repository ----------------------------------------------------------------------

def moved(directory, target: str):
    """The directory after `cd target`, or None when the target cannot be known from the text."""
    if "$" in target or "`" in target or target == "-":
        return None
    target = os.path.expanduser(target)
    if os.path.isabs(target):
        return target
    return None if directory is None else os.path.join(directory, target)


def repository(directory) -> str | None:
    if directory is None:
        return None
    path = os.path.abspath(directory)
    while True:
        if os.path.exists(os.path.join(path, ".git")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def _rules():
    """`_rules.py` beside this body, loaded once per process by path."""
    module = sys.modules.get("quenching_hook_rules")
    if module is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_rules.py")
        spec = importlib.util.spec_from_file_location("quenching_hook_rules", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules["quenching_hook_rules"] = module
    return module


def git_settings(directory) -> dict:
    """The `shared.git` keys of the repository holding `directory`, as its `rules.json` resolved
    them; `{}` when it has none."""
    root = repository(directory)
    return {} if root is None else _rules().git(root)


def current_branch(directory) -> str | None:
    """The checked-out branch read from `HEAD`, following a linked worktree's `gitdir:` file."""
    root = repository(directory)
    if root is None:
        return None
    git = os.path.join(root, ".git")
    try:
        if os.path.isfile(git):
            with open(git, encoding="utf-8") as handle:
                git = os.path.join(root, handle.read().partition("gitdir:")[2].strip())
        with open(os.path.join(git, "HEAD"), encoding="utf-8") as handle:
            head = handle.read().strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    return head[len(prefix):] if head.startswith(prefix) else None


PUBLISHED = ("merge-base", "--is-ancestor", "HEAD", "@{u}")
_answers: dict | None = None  # the git answers of one `judge`, by (directory, arguments)
_command = ""  # the whole command of one `judge`, which `expands` reads


def recalled(key):
    """The memorized answer to one git question of this `judge`, else None."""
    return _answers.get(key) if isinstance(_answers, dict) else None


def remember(key, answer) -> None:
    if isinstance(_answers, dict):
        _answers[key] = answer


def published(directory) -> bool:
    """Whether `HEAD` is already contained in its upstream; False without one. The question is asked
    once per directory in one `judge`, however many readings ask it; a memory that fails or answers
    anything but a bool is skipped and git is asked."""
    if repository(directory) is None:
        return False
    key = (directory, PUBLISHED)
    try:
        known = recalled(key)
        if isinstance(known, bool):
            return known
    except Exception:  # the memory failing leaves the question to git
        pass
    try:
        done = subprocess.run(["git", "-C", directory, *PUBLISHED], capture_output=True, timeout=5)
        answer = done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        answer = False
    try:
        remember(key, answer)
    except Exception:
        pass
    return answer


# --- the rules -----------------------------------------------------------------------------------

def forces_push(args: list[str]) -> bool:
    """`--force`/`-f`, even beside `--force-with-lease` (git lets it win), `--mirror` (it force
    updates every ref) or a `+` refspec; an abbreviation git may resolve to `--force` (`--for`,
    `--forc`) or `--mirror` (`--m` .. `--mirro`) counts as the option."""
    forced, skip, positional = False, False, False
    for arg in args:
        if skip:
            skip = False
        elif positional or not arg.startswith("-"):
            forced = forced or arg.startswith("+")
        elif arg == "--":
            positional = True
        elif ((len(arg) >= 5 and "--force".startswith(arg))
              or (len(arg) >= 3 and "--mirror".startswith(arg))):
            forced = True
        elif arg in ("-o", "--push-option", "--repo", "--receive-pack", "--exec"):
            skip = True
        elif arg.startswith("-") and not arg.startswith("--"):
            for letter in arg[1:]:
                if letter == "o":
                    break
                forced = forced or letter == "f"
    return forced


def mirrors_remote(subcommand: str, args: list[str]) -> bool:
    """Whether the call makes a remote push-mirrored, so a plain `git push` to it forces every ref:
    `remote add --mirror[=push]` (an abbreviation counts) or `config remote.<x>.mirror <true>`."""
    if subcommand == "remote":
        if args[:1] != ["add"]:
            return False
        for arg in args[1:]:
            name, _, value = arg.partition("=")
            if len(name) >= 5 and "--mirror".startswith(name) and value in ("", "push"):
                return True
        return False
    if subcommand == "config":
        positional = [arg for arg in args if not arg.startswith("-")]
        if positional[:1] == ["set"]:
            positional = positional[1:]
        if any(arg in ("--unset", "--unset-all", "--get", "--get-all") for arg in args):
            return False
        key = positional[0].lower() if positional else ""
        value = positional[1].lower() if len(positional) > 1 else ""
        return (key.startswith("remote.") and key.endswith(".mirror")
                and value in ("true", "yes", "on", "1"))
    return False


def new_branch(subcommand: str, args: list[str]) -> str | None:
    """The name of the branch this call creates, else None."""
    if subcommand == "worktree":
        if args[:1] != ["add"]:
            return None
        subcommand, args = "checkout", args[1:]
    if subcommand in ("checkout", "switch"):
        longs = ("--create", "--force-create") if subcommand == "switch" else ()
        letters = "cC" if subcommand == "switch" else "bB"
        for index, arg in enumerate(args):
            if arg == "--":
                return None
            if arg in longs or (arg.startswith("-") and not arg.startswith("--")
                                and arg[-1] in letters):
                return args[index + 1] if index + 1 < len(args) else None
            if arg.startswith(tuple(long + "=" for long in longs)):
                return arg.partition("=")[2]
    elif subcommand == "branch":
        options = [arg for arg in args if arg.startswith("-")]
        if all(arg in ("-f", "--force", "-t", "--track", "--no-track", "-q", "--quiet")
               for arg in options):
            names = [arg for arg in args if arg not in options]
            return names[0] if names else None
    return None


def commit_subject(args: list[str]) -> str | None:
    """The first line of the first `-m`/`--message`, None when absent or built by the shell."""
    message = None
    for index, arg in enumerate(args):
        following = args[index + 1] if index + 1 < len(args) else None
        if arg == "--":
            break
        if arg == "--message":
            message = following
        elif arg.startswith("--message="):
            message = arg.partition("=")[2]
        else:
            cluster = re.match(r"-[aeinopqsvz]*m(.*)", arg, re.S)
            if cluster:
                message = cluster.group(1) or following
        if message is not None:
            break
    if message is None or "$(" in message or "${" in message or "`" in message:
        return None
    return next((line.strip() for line in message.splitlines() if line.strip()), None)


def matches_any(patterns, text: str) -> bool:
    """True when `text` matches one pattern, or when the declaration cannot judge it."""
    if not (isinstance(patterns, list) and patterns):
        return True
    try:
        return any(re.search(pattern, text) for pattern in patterns)
    except (re.error, TypeError):
        return True


def in_modules(git: str) -> bool:
    """Whether a git directory is a submodule's: under the `modules/` of another git directory."""
    path = os.path.realpath(git)
    while os.path.dirname(path) != path:
        path, name = os.path.split(path)
        if name == "modules" and os.path.exists(os.path.join(path, "HEAD")):
            return True
    return False


def primaries_of(directory) -> tuple[str | None, str | None]:
    """The primary checkout of the repository holding `directory`, read from `.git` and its
    `commondir` without a process, as `(literal, resolved)`: by the path as written and with its
    links followed, which differ when `.git` or a folder above it is a link. A `.git` file whose git
    directory has no `commondir` (`--separate-git-dir`) is in the primary itself, unless it is a
    submodule's. None where that reading does not end in a `.git`."""
    root = repository(directory)
    if root is None:
        return None, None
    git = os.path.join(root, ".git")
    try:
        if os.path.isfile(git):
            with open(git, encoding="utf-8") as handle:
                git = os.path.join(root, handle.read().partition("gitdir:")[2].strip())
            if not os.path.exists(os.path.join(git, "commondir")):
                own = os.path.exists(os.path.join(git, "HEAD")) and not in_modules(git)
                return (root, os.path.realpath(root)) if own else (None, None)
            with open(os.path.join(git, "commondir"), encoding="utf-8") as handle:
                git = os.path.join(git, handle.read().strip())
    except OSError:
        return None, None
    literal, resolved = (os.path.dirname(common) if os.path.basename(common) == ".git" else None
                         for common in (os.path.normpath(git), os.path.realpath(git)))
    return literal, resolved


def is_slot_path(primary: str, path: str) -> bool:
    """The same rule as `quenching.git.slots._slot_pattern`, copied because a hook body imports
    nothing of `cq`: `<primary>-slot-N`, beside the primary or in its `.worktrees/`."""
    primary, path = os.path.realpath(primary), os.path.realpath(path)
    pattern = re.escape(os.path.basename(primary)) + r"-slot-(\d+)$"
    parents = (os.path.dirname(primary), os.path.realpath(os.path.join(primary, ".worktrees")))
    return (re.match(pattern, os.path.basename(path)) is not None
            and os.path.dirname(path) in parents)


def judge_clean(args: list[str], directory, found: dict, wrapped: bool = False) -> None:
    """Denies a doubly forced `git clean` in a primary checkout that holds slots: a single `-f`
    skips a nested checkout, two delete `.worktrees/` with every slot in it, locked or not. A
    `wrapped` one (`judge_wrapped`) is also denied where its directory is not known."""
    args = args[:args.index("--")] if "--" in args else args
    short = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
    if short.count("f") + args.count("--force") < 2 or "n" in short or "--dry-run" in args:
        return
    if wrapped and directory is None:
        found["deny"].append(UNREAD_CLEAN)
        return
    root = repository(directory)
    homes = [home for home in primaries_of(directory) if home]
    if root is None or os.path.realpath(root) not in map(os.path.realpath, homes):
        return
    nested = os.path.join(root, ".worktrees")
    try:
        names = os.listdir(nested)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError:
        names = None  # it cannot be told that there is no slot
    # A slot may be named after the link the primary is reached through, or after its own folder.
    called = "|".join(re.escape(os.path.basename(path))
                      for home in homes for path in (home, os.path.realpath(home)))
    if names is None or any(
            re.match(rf"(?:{called})-slot-\d+$", name)
            or any(is_slot_path(home, os.path.join(nested, name)) for home in homes)
            for name in names):
        found["deny"].append("`git clean` with `-f` twice deletes the worktree slots in "
                             "`.worktrees/`, held ones included: use a single `-f`, which skips "
                             "them, or `-n` to see what would go.")


def worktree_add(args: list[str]) -> tuple[str | None, bool]:
    """`(destination, detached)` of the arguments after `git worktree add`."""
    destination, detached, skip = None, False, False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("-b", "-B", "--reason"):
            skip = True
        elif arg in ("--detach", "-d"):
            detached = True
        elif not arg.startswith("-") and destination is None:
            destination = arg
    return destination, detached


def judge_worktree(args: list[str], directory, found: dict) -> None:
    if args[:1] != ["add"]:
        return
    destination, detached = worktree_add(args[1:])
    root = repository(directory)
    target = moved(directory, destination) if destination else None
    if root and target and os.path.realpath(target) == os.path.realpath(os.path.join(root, RED)):
        return  # the base worktree the RED proof of a regression test is measured in
    problems = []
    if detached:
        problems.append("`git worktree add --detach` leaves a worktree with no branch and no "
                        "`branch:` record")
    literal, resolved = primaries_of(directory)
    primary = resolved or literal
    if primary and target and not is_slot_path(primary, target):
        problems.append(f"`{destination}` is not a `{os.path.basename(primary)}-slot-N` slot "
                        "of this repository")
    if problems:
        guard = git_settings(directory).get("worktreeGuard") is True
        found["deny" if guard else "warn"].append(
            " and ".join(problems) + ": take a slot with `/quenching-git branch` "
            "(`cq git worktree acquire`), which links, sets up and records it"
            + ("" if guard else " (`shared.git.worktreeGuard` denies this)") + ".")


def copies_secret(words: list[str], directory, found: dict) -> None:
    """Warns on `cp`, `ln`, `rsync`, `install` or `mv` of a `.env*` file to a place outside the
    checkout; a destination or source the text does not fix is left alone."""
    if not words or os.path.basename(words[0]) not in SECRET_PROGRAMS:
        return
    args, target, skip = [], None, False
    for index, arg in enumerate(words[1:], 1):
        if skip:
            skip = False
        elif arg in ("-t", "--target-directory"):
            target = words[index + 1] if index + 1 < len(words) else None
            skip = True
        elif arg.startswith("--target-directory="):
            target = arg.partition("=")[2]
        elif not arg.startswith("-"):
            args.append(arg)
    sources, destination = (args, target) if target else (args[:-1], args[-1] if args else None)
    secret = next((os.path.basename(source) for source in sources
                   if SECRET.match(os.path.basename(source))
                   and not os.path.basename(source).endswith(SECRET_TEMPLATES)), None)
    root = repository(directory)
    if not (secret and destination and root):
        return
    where = moved(directory, destination)
    remote = ":" in destination and not destination.startswith(("/", ".", "~"))
    if where is not None and not remote:
        root, where = os.path.realpath(root), os.path.realpath(where)
        if os.path.commonpath([root, where]) == root:
            return
    elif where is None and not remote:
        return
    found["warn"].append(f"`{secret}` holds secrets and leaves the checkout: declare it in "
                         "`shared.sharedPaths` or `worktreeSetup`, which `cq git worktree link` "
                         "applies to a slot.")


SHA = re.compile(r"[0-9a-f]{7,40}")


def switch_target(subcommand: str, args: list[str]) -> tuple[str, bool, str | None] | None:
    """`(target, detach, reset)` of a `git switch`/`checkout`: `reset` is the name `-B`, `-C` or
    `--force-create` points `HEAD` at, new or not. None for a call that only creates a branch
    (`-b`, `-c`, `--orphan`, `--track`) or restores files."""
    words, detach, track, skip, reset = [], False, False, False, None
    force = "C" if subcommand == "switch" else "B"
    stops = "c" if subcommand == "switch" else "bp"
    for index, arg in enumerate(args):
        following = args[index + 1] if index + 1 < len(args) else ""
        if skip:
            skip = False
        elif arg == "--" and subcommand == "checkout":
            if following:
                return None
            break
        elif arg == "--":
            continue
        elif arg.startswith("--"):
            option, equals, value = arg.partition("=")
            if option == "--conflict":
                skip = not equals
            elif option.startswith("--force-") and "--force-create".startswith(option):
                reset, skip = value if equals else following, not equals
            elif len(option) >= 4 and "--track".startswith(option):
                track = True
            elif len(option) >= 4 and any(long.startswith(option) for long in (
                    "--create", "--orphan", "--patch", "--ours", "--theirs", "--pathspec-from-file")):
                return None
            elif len(option) >= 4 and "--detach".startswith(option):
                detach = True
        elif len(arg) > 1 and arg.startswith("-"):
            for position, letter in enumerate(arg[1:], 1):
                if letter == force:
                    attached = arg[position + 1:]
                    reset, skip = attached or following, not attached
                    break
                if letter in stops:
                    return None
                track = track or letter == "t"
                detach = detach or letter == "d"
                if letter == "t" and arg[position + 1:] in ("direct", "inherit"):
                    break
        else:
            words.append(arg)
    if reset is not None:
        return reset, False, reset
    if track or (subcommand == "checkout" and len(words) > 1):  # `<tree> <path>...` restores files
        return None
    target = words[0] if words else ""
    return (target, detach, None) if target or detach else None


def git_folder(root: str) -> str:
    """The git directory of a checkout, following a `.git` file."""
    git = os.path.join(root, ".git")
    if os.path.isfile(git):
        with open(git, encoding="utf-8") as handle:
            git = os.path.join(root, handle.read().partition("gitdir:")[2].strip())
    return git


def ref_exists(git: str, name: str) -> bool:
    """Whether `name` is a local branch, a tag or a remote's branch, read from the files."""
    if ".." in name or name.startswith("/"):
        return False
    try:
        with open(os.path.join(git, "packed-refs"), encoding="utf-8") as handle:
            packed = {parts[1] for parts in map(str.split, handle) if len(parts) == 2}
    except (OSError, ValueError):
        packed = set()
    try:
        remotes = set(os.listdir(os.path.join(git, "refs", "remotes")))
    except OSError:
        remotes = set()
    remotes |= {ref.split("/")[2] for ref in packed if ref.startswith("refs/remotes/")}
    candidates = [f"refs/heads/{name}", f"refs/tags/{name}", f"refs/remotes/{name}",
                  *(f"refs/remotes/{remote}/{name}" for remote in remotes)]
    if name.startswith("refs/"):
        candidates.append(name)
    return any(ref in packed or os.path.isfile(os.path.join(git, *ref.split("/"))) for ref in candidates)


def moves_head(subcommand: str, name: str, directory: str, root: str) -> bool:
    """Whether `name`, which is not a free branch, moves `HEAD`: `switch` takes nothing else, and
    `checkout` may take a path, so only a commit the files name counts."""
    if "$" in name or "`" in name:
        return False
    if subcommand == "switch" or name == "-" or name.startswith("@{-"):
        return True
    if name in ("HEAD", "@"):
        return False
    base = re.split(r"[~^]|@\{", name)[0]
    if base != name and base in ("HEAD", "@"):
        return True
    if SHA.fullmatch(base):
        return not os.path.exists(os.path.join(directory, name))
    return ref_exists(git_folder(root), base)


def judge_switch(subcommand: str, args: list[str], directory, found: dict) -> None:
    """Denies, under `shared.git.worktreeGuard`, moving the primary checkout off its branch."""
    target = switch_target(subcommand, args)
    root = repository(directory)
    if target is None or root is None or git_settings(directory).get("worktreeGuard") is not True:
        return
    homes = [os.path.realpath(home) for home in primaries_of(directory) if home]
    if os.path.realpath(root) not in homes:
        return
    name, detach, reset = target
    if not detach:
        settings = git_settings(directory)
        declared = [settings.get(key) for key in ("integrationBranch", "releaseBranch")]
        default = remote_default(directory)
        free = {current_branch(directory), default, *(b for b in declared if isinstance(b, str))}
        if default is None and not (isinstance(declared[1], str) and declared[1]):
            free |= {"main", "master"}
        if name in free:
            return
        if reset is not None:  # a new name only creates; an existing branch is also rewritten
            if not ref_exists(git_folder(root), f"refs/heads/{name}"):
                return
        elif not moves_head(subcommand, name, directory, root):
            return
    found["deny"].append(
        f"`git {subcommand}` here changes what the primary checkout has checked out, under every "
        "session working in it: take a worktree with `/quenching-git branch` (`cq git worktree "
        "acquire`) and switch there (`shared.git.worktreeGuard`).")


class Ask(str):
    """A reason that needs a person's confirmation: it travels with the warnings, apart from them."""


PUSH_ASK = "`git push` needs a person's confirmation: load `/quenching-git push`, or `/quenching-git pr-create` to open a PR."
LEASE_ASK = "a push over the remote branch needs a person's confirmation: load `/quenching-git push`."
RELEASE_ASK = "a release push needs a person's confirmation: load `/quenching-git release`."
DELETE_ASK = "deleting a branch needs a person's confirmation: load `/quenching-git cleanup`; never `-D`."
NOBODY = ("No one can be asked in this session, so it is denied: use that flow, or a person runs the "
          "command in their own terminal.")
FORCE_REASON = ("`git push --force`, `-f`, `--mirror` or a `+` refspec overwrites the r"
                "emote unchecked: load `/quenching-git push` (it uses `--force-with-lease`).")


PUSH_VALUE_OPTIONS = ("--push-option", "--receive-pack", "--exec", "--repo", "--recurse-submodules")


def publishes_nothing(args: list[str]) -> bool:
    """A `git push` that is a dry run or only asks for help. Anything not read for sure (an
    expansion, an unknown short letter) is taken as a push that publishes."""
    if any("$" in arg or "`" in arg for arg in args):
        return False
    dry = skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--":
            break
        elif arg in ("-h", "--help"):
            return True
        elif arg.startswith("--"):
            name, equals, _ = arg.partition("=")
            if not equals and len(name) >= 5 and "--dry-run".startswith(name):
                dry = True
            elif len(name) >= 6 and "--no-dry-run".startswith(name):
                dry = False
            elif not equals:
                skip = any(option.startswith(name) for option in PUSH_VALUE_OPTIONS)
        elif arg.startswith("-"):
            for index, letter in enumerate(arg[1:], 1):
                if letter == "n":
                    dry = True
                elif letter == "o":
                    skip = index == len(arg) - 1
                    break
                elif letter not in "vqdfu46":
                    return False
    return dry


def deletes_branch(args: list[str]) -> bool:
    """`git branch -d`, `-D`, `--delete` (also grouped, as `-fd`, or abbreviated)."""
    for arg in args:
        if arg == "--":
            break
        if arg.startswith("--"):
            if len(arg) >= 4 and "--delete".startswith(arg):
                return True
        elif arg.startswith("-"):
            for letter in arg[1:]:
                if letter in "dD":
                    return True
                if letter in "ut":  # the rest of the cluster is this option's value
                    break
    return False


def deletes_remote(args: list[str]) -> bool:
    """`git push --delete`, `-d` or a `:branch` refspec."""
    for arg in args:
        if len(arg) > 1 and arg.startswith(":"):
            return True
        if arg.startswith("--"):
            if len(arg) >= 4 and "--delete".startswith(arg):
                return True
        elif arg.startswith("-") and "d" in arg.partition("o")[0]:
            return True
    return False


VERSION_REF = re.compile(r"(?:refs/tags/)?v?\d+\.\d+\.\d+(?:-[\w.]+)?")


def push_ask(args: list[str]) -> str:
    """The reason that names the verb for this push: a deletion, a lease, a release or a plain one."""
    if deletes_remote(args):
        return DELETE_ASK
    names = [arg.partition("=")[0] for arg in args]
    if any(len(name) >= 9 and "--force-with-lease".startswith(name) for name in names):
        return LEASE_ASK
    if any(arg in ("--tags", "--follow-tags") or VERSION_REF.fullmatch(arg.rpartition(":")[2]) for arg in args):
        return RELEASE_ASK
    return PUSH_ASK


SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "ash")
POWERSHELLS = ("pwsh", "powershell")
# Run another program named later in their words; `env`, `sudo` and the rest of `PREFIXES` are
# already skipped by `command_words`, which leaves their options at the head.
RUNNERS = ("xargs", "nice", "stdbuf", "setsid", "ionice", "doas")
SEARCHERS = ("grep", "egrep", "fgrep", "rg", "ag", "ack")  # `xargs grep git push` pushes nothing
NESTING = 4  # how deep `sh -c` inside `sh -c` is read


def inner_text(name: str, args: list[str]) -> str | None:
    """The command line a shell, PowerShell, `cmd` or `eval` call runs, else None."""
    if name == "eval":
        return " ".join(args)
    for index, arg in enumerate(args):
        if name in SHELLS and re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", arg):
            return next((word for word in args[index + 1:] if not word.startswith("-")), None)
        if (name in POWERSHELLS and arg.lower() in ("-c", "-command")) \
                or (name == "cmd" and arg.lower() == "/c"):
            return " ".join(args[index + 1:])
    return None


def judge_consent(words: list[str], found: dict, depth: int = 0) -> None:
    """What one segment publishes or deletes, through the wrappers that run it."""
    words = command_words(words)
    if words and (words[0].startswith("-") or program(words[0]) in RUNNERS):
        runs = ("git", "eval", "cmd", *SHELLS, *POWERSHELLS)
        words = next((words[index:] for index in range(1, len(words))
                      if program(words[index]) in runs
                      and not any(program(word) in SEARCHERS for word in words[1:index])), [])
    if not words:
        return
    name = program(words[0])
    if name != "git":
        text = inner_text(name, words[1:]) if depth < NESTING else None
        if text:
            try:
                tokens = tokens_of(text)
            except ValueError:
                tokens = tolerant_tokens(text)
            for segment in segments(tokens):
                judge_consent(without_redirects(segment), found, depth + 1)
        return
    call = git_call(["git", *words[1:]], None)
    if not call:
        return
    subcommand, args, _ = call
    if subcommand == "update-ref":
        if any(a in ("-d", "--delete") for a in args) and any(a.startswith("refs/heads/") for a in args):
            found["warn"].append(Ask(DELETE_ASK))
    elif subcommand in ("push", "send-pack"):
        if forces_push(args):
            found["deny"].append(FORCE_REASON)
        elif not publishes_nothing(args):
            found["warn"].append(Ask(push_ask(args)))
    elif subcommand == "branch" and deletes_branch(args):
        found["warn"].append(Ask(DELETE_ASK))


UNREAD_CLEAN = ("a wrapped `git clean` with `-f` twice, whose directory or text cannot be read, may delete "
                "the worktree slots in `.worktrees/`: run it directly in its checkout, with a single "
                "`-f`, or with `-n` to see what would go.")
WRAPPED_LIMIT = 32  # how many programs of one wrapped segment are read
WRAPPER_MOVES = {"env": re.compile(r"-[iv0]*C(.*)", re.S), "sudo": re.compile(r"-[ABbEeHiKklNnPSsVv]*D(.*)", re.S)}
ENV_SPLIT = re.compile(r"-[iv0]*S.*|--s[a-z-]*(=.*)?", re.S)
XARGS_REPLACE = re.compile(r"-[0oprtx]*[Ii].*|--replace(=.*)?", re.S)
CHANGES_DIRECTORY = ("cd", "chdir", "pushd", "popd", "sl", "set-location", "push-location", "pop-location")


def hides_clean(text: str) -> bool:
    """Whether a text that cannot be read as a command names a `git clean` with `-f` twice."""
    after = text.partition("clean")[2]
    return "git" in text and sum(option.count("f") for option in re.findall(r"-[A-Za-z]+", after)) >= 2


def judge_wrapped(words: list[str], directory, found: dict, depth: int = 0) -> None:
    """Denies the `git clean` of `judge_clean` run by another program: `env`, `sudo`, `xargs` and
    their like, or the text of a shell or `eval`, each read from the directory it moves to. What cannot
    be read is denied when it names one (`UNREAD_CLEAN`)."""
    inner = command_words(words, by_path=False)
    if not inner or (depth == 0 and os.path.basename(inner[0]) == "git"):  # `judge_git` read this one
        return
    # a wrapper called by path, or a script named like a keyword (`./do`), which `command_words` leaves alone
    while inner and not command_words([program(inner[0])]):
        inner = command_words([program(inner[0]), *inner[1:]])
    if not inner:
        return
    if not (inner[0].startswith("-") or program(inner[0]) in RUNNERS):
        words, last = inner, 1  # only the program of the segment runs
    else:
        last = len(words)
    base, wrapper, index, seen = directory, "", 0, 0
    while index < last:
        word, following = words[index], words[index + 1:index + 2]
        name = program(word)
        index += 1
        if name in SEARCHERS:
            return
        if name in ("env", "sudo") or name in RUNNERS:
            wrapper, base = name, directory
        elif name in ("git", "eval", "cmd", *SHELLS, *POWERSHELLS):
            seen += 1
            if seen > WRAPPED_LIMIT:
                if hides_clean(" ".join(words[index - 1:])):
                    found["deny"].append(UNREAD_CLEAN)
                return
            if name == "git":
                call = git_call(["git", *words[index:]], directory)
                if call and call[0] == "clean":
                    judge_clean(call[1], call[2], found, wrapped=True)
                    return
                continue
            text = inner_text(name, words[index:])
            if text:
                judge_wrapped_text(text, directory, found, depth)
                return
        elif wrapper == "env" and ENV_SPLIT.fullmatch(word):
            if hides_clean(" ".join(words[index - 1:])):
                found["deny"].append(UNREAD_CLEAN)
            return
        elif wrapper == "xargs" and XARGS_REPLACE.fullmatch(word):
            directory = None  # the words come from its input
        elif wrapper in WRAPPER_MOVES:
            option, equals, value = word.partition("=")
            short = WRAPPER_MOVES[wrapper].fullmatch(word)
            if len(option) > 2 and "--chdir".startswith(option):
                target = value if equals else None
            elif short:
                target = short.group(1) or None
            else:
                continue
            if target is None and following:
                target = following[0]
                index += 1
            directory = moved(base, target or "")


def judge_wrapped_text(text: str, directory, found: dict, depth: int) -> None:
    """The text a shell or `eval` runs, for `judge_wrapped`, its `cd` followed."""
    try:
        parts = segments(tokens_of(text)) if depth < NESTING else None
    except ValueError:
        parts = None
    if parts is None:
        if hides_clean(text):
            found["deny"].append(UNREAD_CLEAN)
        return
    for script in indirect_scripts(text, False, False):
        judge_wrapped_text(script, directory, found, depth + 1)
    for part in parts:
        part = without_redirects(part)
        words = command_words(part, by_path=False)  # `/usr/bin/env cd` moves nothing
        words = words[1:] if words[:1] == ["builtin"] else words
        if words and words[0].lower() in CHANGES_DIRECTORY:
            operands = [word for word in words[1:] if not (len(word) > 1 and word[0] == "-")]
            directory = moved(directory, operands[0]) if len(operands) == 1 else None
        else:
            judge_wrapped(part, directory, found, depth + 1)


def judge_git(call, found: dict) -> None:
    subcommand, args, directory = call
    if subcommand == "worktree":
        judge_worktree(args, directory, found)
    if subcommand == "clean":
        judge_clean(args, directory, found)
    if subcommand in ("switch", "checkout"):
        judge_switch(subcommand, args, directory, found)
    if subcommand == "push" and forces_push(args):
        found["deny"].append(FORCE_REASON)
    if mirrors_remote(subcommand, args):
        found["deny"].append("a push-mirrored remote makes every `git push` to it force-update "
                             "every ref, which `git push --mirror` is denied for: add the remote "
                             "without `--mirror` (or `--mirror=fetch`) and push with "
                             "`--force-with-lease`.")
    name = new_branch(subcommand, args)
    if name and "$" not in name:
        pattern = git_settings(directory).get("branchPattern")
        if isinstance(pattern, str) and not matches_any([pattern], name):
            found["warn"].append(f"the branch `{name}` is outside `shared.git.branchPattern` "
                                 f"(`{pattern}`): cut it with `/quenching-git branch`.")
    if subcommand == "commit":
        subject = commit_subject(args)
        if subject and not matches_any(git_settings(directory).get("subjectPatterns"), subject):
            found["warn"].append(f"the subject {subject!r} matches none of "
                                 "`shared.git.subjectPatterns`.")
    rewrites = ((subcommand == "commit" and "--amend" in args)
                or (subcommand == "rebase" and not set(args) & {
                    "--abort", "--continue", "--skip", "--quit", "--edit-todo",
                    "--show-current-patch"}))
    if rewrites and published(directory):
        found["warn"].append(f"`HEAD` is already published and `git {subcommand}` rewrites it: "
                             "prefer a new commit.")


def judge_background(tokens: list[str], found: dict) -> None:
    loops, sleeps, bounded, detached = False, False, False, False
    for words in segments(tokens):
        runs = command_words(words)
        wrappers = words[:len(words) - len(runs)]
        bare = words[:len(words) - len(command_words(words, by_path=False))]
        loops = loops or "while" in wrappers or "until" in wrappers
        detached = detached or any(program(word) == "nohup" for word in wrappers
                                   if not ASSIGNMENT.match(word))
        bounded = bounded or "timeout" in bare  # by path it does not lift the warning
        sleeps = sleeps or runs[:1] == ["sleep"]
    last = next((token for token in reversed(tokens) if token.strip("\n;")), "")
    ending = last.replace("\n", "").replace(";", "")
    final = is_separator(last) and ending.endswith("&") and not ending.endswith(("&&", "|&"))
    if detached or final or (loops and sleeps and not bounded):
        found["warn"].append("this leaves a process or a loop that can outlive the command "
                             "(`nohup`, a final `&`, or `while`/`until` with `sleep` and no "
                             "`timeout`): run it in the foreground or bound it with `timeout`.")


FALSE_FLAGS = ("0", "f", "F", "false", "FALSE", "False")  # what gh's `strconv.ParseBool` reads as false


def git_lines(directory, *args) -> list[str] | None:
    """The output lines of one git call of 5 s; None when it fails or does not answer."""
    try:
        done = subprocess.run(["git", "-C", directory, *args], capture_output=True, text=True,
                              timeout=5)
    except (OSError, ValueError, subprocess.SubprocessError):  # ValueError: a NUL in the head
        return None
    return done.stdout.splitlines() if done.returncode == 0 else None


def carries_only_release(directory, head: str, integration: str, release: str) -> bool:
    """Whether the branch `head` carries nothing only the integration branch has: every merge base
    of it with `origin/<integration>` is in `origin/<release>`. The PR is made of the remote branch
    and the local one may be ahead of it, so both are judged where they exist, and against the local
    integration branch too, which may be ahead of a stale `origin/<integration>`. False when the
    head does not exist, or when git does not answer. Asked once per head and directory in one
    `judge`."""
    if repository(directory) is None:
        return False
    key = (directory, "promotion", head, integration, release)
    known = recalled(key)
    if isinstance(known, bool):
        return known
    refs = (f"refs/heads/{head}", f"refs/remotes/origin/{head}")
    local = f"refs/heads/{integration}"
    # `show-ref` matches the end of a name, so its answer is filtered down to the exact ones
    known_refs = {name: sha for sha, _, name in (line.partition(" ") for line in
                  git_lines(directory, "show-ref", *refs, local) or ())}
    shas = [known_refs[ref] for ref in refs if ref in known_refs]
    sides = [f"refs/remotes/origin/{integration}"] + ([local] if local in known_refs else [])
    answer = bool(shas)
    for side in sides:
        bases = answer and git_lines(directory, "merge-base", "--all", side, *shas)
        answer = bool(bases) and git_lines(directory, "rev-list", "--max-count=1", *bases, "--not",
                                           f"refs/remotes/origin/{release}") == []
    remember(key, answer)
    return answer


# The options of a `git push` that sends the named branch as it is; any other makes it not plain.
PUSH_OPTIONS = ("-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "--progress",
                "--force-with-lease", "--no-verify")
PUSH_NAME = re.compile(r"[\w./@-]+")  # no `:` or `+` refspec, no expansion


def plain_push(words: list[str]) -> bool:
    """Whether one raw segment is a `git push` that changes neither `HEAD`, the directory, the
    repository nor another branch's content: no prefix, no global option, at most a remote and one
    name, never a `src:dst` refspec."""
    if words[:2] != ["git", "push"] or any(set(word) & set("($`") for word in words):
        return False
    args = without_redirects(words)[2:]
    names = [arg for arg in args if not arg.startswith("-")]
    return (all(arg in PUSH_OPTIONS for arg in args if arg.startswith("-"))
            and len(names) <= 2 and all(PUSH_NAME.fullmatch(name) for name in names))


def expands(command: str) -> tuple[bool, bool]:
    """`(any, braces)`: whether bash rewrites the command or runs something inside it before the
    program starts, so its text is not what runs (a `$`, a backtick, a glob, a process substitution,
    a brace, a heredoc, a CR or an unclosed quote), and whether a brace outside quotes may be an
    expansion. Quotes are read as bash reads them; what is not understood counts as an expansion."""
    found, braces = "\r" in command, False
    quote, fresh, index = None, True, 0  # fresh: a word may start here, so `#` opens a comment
    while index < len(command):
        char = command[index]
        if quote == "'":
            quote = None if char == "'" else quote
        elif char == "\\":
            fresh = fresh and command[index + 1:index + 2] == "\n"
            index += 1
        elif char in "$`":
            found, fresh = True, False
        elif quote:
            quote = None if char == quote else quote
        elif char == "#" and fresh:
            end = command.find("\n", index)
            index = len(command) if end < 0 else end
            continue
        else:
            if char in "'\"":
                quote = char
            elif char == "{" and command[index + 1:index + 2] not in ("", " ", "\t", "\n"):
                braces = True
            found = found or char in "*?[" or command.startswith(("<(", ">(", "<<"), index)
            fresh = char in METACHARACTERS
        index += 1
    return found or braces or quote is not None, braces


def in_place(words: list[str]) -> bool:
    """Whether the segment runs its program once and in the repository of its directory: no loop
    keyword and no `GIT_*`, `GH_REPO` or `GH_HOST` assignment before it."""
    wrappers = words[:len(words) - len(command_words(words))]
    return not any(word in ("while", "until") or re.match(r"(GIT_\w*|GH_REPO|GH_HOST)=", word)
                   for word in wrappers)


def tracks(directory, branch: str, integration: str) -> bool:
    """Whether `branch` has the integration branch as its upstream, which `gh pr create` without
    `--head` may take as the head."""
    return git_lines(directory, "config", "--get", f"branch.{branch}.merge") == [
        f"refs/heads/{integration}"]


def unreadable_keys(settings: dict) -> list[str]:
    """What is wrong with each flow key `cq` refuses to read (`git-config-value-invalid`): a branch
    key that is not text, or a `promotion` other than `merge` and `selective`. `null` and blank text
    are the default."""
    found = [f"`shared.git.{key}` must be a branch name (text)"
             for key in ("integrationBranch", "releaseBranch")
             if not isinstance(settings.get(key), (str, type(None)))]
    promotion = settings.get("promotion")
    if promotion is not None and not (isinstance(promotion, str)
                                      and promotion.strip() in ("", "merge", "selective")):
        found.append("`shared.git.promotion` must be `merge` or `selective`")
    return found


def remote_default(directory) -> str | None:
    """The branch `origin/HEAD` points at, read from the files without a process; None when the
    clone does not say."""
    root = repository(directory)
    if root is None:
        return None
    git = os.path.join(root, ".git")
    try:
        if os.path.isfile(git):
            with open(git, encoding="utf-8") as handle:
                git = os.path.join(root, handle.read().partition("gitdir:")[2].strip())
            common = os.path.join(git, "commondir")
            if os.path.isfile(common):
                with open(common, encoding="utf-8") as handle:
                    git = os.path.join(git, handle.read().strip())
        with open(os.path.join(git, "refs", "remotes", "origin", "HEAD"), encoding="utf-8") as handle:
            head = handle.read().strip()
    except (OSError, ValueError):
        return None
    prefix = "ref: refs/remotes/origin/"
    return head[len(prefix):] if head.startswith(prefix) else None


def config_file(directory) -> str:
    """The configuration `cq deploy` reads to write the `rules.json` judged by: the legacy
    `.claude/quenching.json` while it exists."""
    rules = _rules()
    path = rules._walk(repository(directory))
    legacy = ".claude/quenching.json"
    if path and os.path.isfile(os.path.join(path[:-len(rules.RELATIVE)], legacy)):
        return legacy
    return ".agents/quenching.json"


def unreadable_reason(wrong: list[str], what: str, config: str) -> str:
    """The denial of a PR under a flow that cannot be read; `what` names what is denied."""
    return (f"the branch flow cannot be read ({'; '.join(wrong)}), so {what} is "
            f"denied: correct the key in `{config}`, run `cq deploy "
            "--write` (the guard reads `rules.json`) and open it again; a PR into "
            "another branch, a commit and a push are not affected.")


def judge_unreadable(bases, directory, found: dict, implicit: bool) -> bool:
    """The rule of a flow that cannot be read, which stands in for the ones that read it: a PR into
    the primary is denied from any head. The primary may be the remote's default branch (`main` and
    `master` when unknown) or the declared `releaseBranch` (`main` when that is not a name); the
    default is left out when it is the declared integration branch, so the correction can reach it.
    `implicit` says the call may name no base, and so go into the default branch. False, and nothing judged,
    when the flow can be read."""
    settings = git_settings(directory)
    wrong = unreadable_keys(settings)
    if not wrong:
        return False
    default = remote_default(directory)
    primaries = {default} if default else {"main", "master"}
    integration, release = settings.get("integrationBranch"), settings.get("releaseBranch")
    if isinstance(integration, str):
        primaries.discard(integration)
    if not (isinstance(release, str) and release.strip()):
        primaries.add("main")
    if isinstance(release, str) and release:
        primaries.add(release.removeprefix("refs/heads/"))
    named = [base.removeprefix("refs/heads/") for base in bases if base]
    hit = next((base for base in named if base in primaries), None)
    if hit is None and not implicit:
        return True
    target = f"into `{hit}`" if hit else "with no base, which goes into the remote's default branch,"
    found["deny"].append(unreadable_reason(wrong, f"a PR {target}", config_file(directory)))
    return True


def selective(directory) -> bool:
    settings = git_settings(directory)
    return bool(settings.get("integrationBranch")) and settings.get("promotion") == "selective"


def braces_matter(directory) -> bool:
    """Whether a base hidden by a brace expansion could open a PR the flow rules deny."""
    return bool(unreadable_keys(git_settings(directory))) or selective(directory)


def judge_release_pr(bases, directory, found: dict) -> None:
    """A PR into the release branch in the integration flow, under `promotion: merge`: only the
    promote reaches it, from the integration branch. `bases` is what each reading of the options
    declares; one that names the release is enough."""
    settings = git_settings(directory)
    integration = settings.get("integrationBranch")
    release = settings.get("releaseBranch") or "main"
    branch = current_branch(directory)
    if integration and release in bases and branch and branch != integration:
        found["deny"].append(f"a PR from `{branch}` targets `{integration}`, not `{release}`: "
                             f"only `/quenching-git promote` carries `{integration}` to "
                             f"`{release}`.")


def judge_selective_pr(bases, heads, directory, found: dict, settled: bool) -> None:
    """The same PR under `promotion: selective`: it passes from a head that carries nothing only the
    integration has (a promotion or a hotfix branch). `bases` and `heads` are what each reading of
    the options declares, None where one declares none; the strictest reading decides. Without a
    declared head the checked-out branch is the head, and a detached checkout, which names none, is
    denied.

    The integration branch is never the head, declared or checked out, even when the local refs say
    the release already has it (they may be stale), and the PR passes only when it is `settled` and
    nothing in the command `expands`: what was judged here is then what runs."""
    settings = git_settings(directory)
    integration = settings.get("integrationBranch")
    release = settings.get("releaseBranch") or "main"
    if release not in bases:
        return
    branch = current_branch(directory)
    for head in dict.fromkeys(heads):
        if head is None:
            clean = bool(branch) and branch != integration \
                and not tracks(directory, branch, integration)
            head = branch or "HEAD"
        else:
            head = head.removeprefix("refs/heads/")
            clean = head != integration
        if not (clean and carries_only_release(directory, head, integration, release)):
            found["deny"].append(f"a PR from `{head}` into `{release}` carries commits only "
                                 f"`{integration}` has (or git could not tell): under the selective "
                                 f"promotion build the head with `cq git promotion-branch` from "
                                 f"`origin/{release}` (`/quenching-git promote`).")
            break
    if not settled or expands(_command)[0]:
        head = next((head for head in heads if head is not None), None) or branch or "HEAD"
        found["deny"].append(f"a PR from `{head}` into `{release}` {OWN_COMMAND}")


# What a PR refused for the shape of its command is told.
OWN_COMMAND = ("is judged before the command runs, and this one may change the branch, the directory, "
               "the repository or the options first: open the PR in a command of its own, written "
               "literally (only a plain `git push` may come before it; no `$`, backtick, heredoc, "
               "glob or brace outside single quotes; pass a long text with `--body-file <file>`), or "
               "with `cq git pr create`.")


def judge_braces(words: list[str], directory, found: dict) -> None:
    """Under `promotion: selective`, a `pr create` or `pr new` with a brace expansion among its
    words: the options, the base included, are not the ones the text shows."""
    if not words or not any("{" in word for word in words) or not braces_matter(directory):
        return
    text = " ".join(words)
    if (os.path.basename(words[0]) in ("gh", "az") or words[0].startswith("{")) \
            and re.search(r"\b(gh|az)\b", text) \
            and (re.search(r"\bpr\b.*\bcreate\b|\bpr[\s,{}]+new\b", text, re.S)
                 or (gh_call(words) or [])[:2] == ["pr", "new"]) \
            and expands(_command)[1]:
        wrong = unreadable_keys(git_settings(directory))
        if wrong:
            found["deny"].append(unreadable_reason(
                wrong, "a PR with a brace expansion, which hides its base,", config_file(directory)))
            return
        branch = current_branch(directory) or "HEAD"
        release = git_settings(directory).get("releaseBranch") or "main"
        found["deny"].append(f"a PR from `{branch}` into `{release}` {OWN_COMMAND}")


# The options of `gh pr create` that take a value: what follows one is text, never an option.
GH_CREATE_VALUES = ("--assignee", "--base", "--body", "--body-file", "--head", "--label",
                    "--milestone", "--project", "--recover", "--repo", "--reviewer", "--template",
                    "--title")
GH_CREATE_LETTERS = "aBbFHlmpRrTt"
# The same with `--attach`, newer than some gh, and the ones only `gh pr edit` has.
GH_VALUES = GH_CREATE_VALUES + ("--attach", "--add-assignee", "--add-label", "--add-project",
                                "--add-reviewer", "--remove-assignee", "--remove-label",
                                "--remove-project", "--remove-reviewer")


def gh_option(args: list[str], long: str, short: str, values=GH_CREATE_VALUES) -> str | None:
    """The value `gh pr create` reads for an option: `--head x`, `--head=x`, `-H x`, `-Hx`, `-H=x` or
    the end of a cluster (`-dH x`); the last one wins, None without one and `""` when its value is
    missing."""
    head, index = None, 0
    while index < len(args):
        name, equals, value = args[index].partition("=")
        if not name.startswith("--"):
            found = re.match(rf"-[^{GH_CREATE_LETTERS}=]*([{GH_CREATE_LETTERS}])(=?)(.*)",
                             args[index], re.S)
            if not found:
                index += 1
                continue
            name, value = "-" + found.group(1), found.group(3)
            equals = found.group(2) or value
        elif name not in values:
            index += 1
            continue
        if not equals:
            index += 1
            value = args[index] if index < len(args) else ""
        if name in (long, short):
            head = value
        index += 1
    return head


def az_option(args: list[str], long: str, short: str) -> str | None:
    """The value `az repos pr create` reads for `--source-branch` or `--target-branch`: `--long x`,
    `--long=x`, an abbreviation argparse resolves to it (`--so`, `--ta` on), `-s x`, `-sx` or `-s=x`;
    the last one wins, None without one and `""` when its value is missing."""
    head = None
    for index, arg in enumerate(args):
        name, equals, value = arg.partition("=")
        if len(name) >= 4 and long.startswith(name):
            pass
        elif arg.startswith(short):
            equals = value = arg[2:].removeprefix("=")
        else:
            continue
        head = value if equals else args[index + 1] if index + 1 < len(args) else ""
    return head


def gh_readings(args: list[str], whole: list[str], long: str, short: str) -> list[str | None]:
    """What each reading of the call declares for an option: with and without its `-R`, and with
    either table of the options that take a value."""
    return [gh_option(words, long, short, values)
            for words in (args, whole) for values in (GH_CREATE_VALUES, GH_VALUES)]


def judge_retarget(bases, directory, found: dict) -> None:
    """`gh pr edit --base <release>` in the integration flow: the command does not say which head the
    open PR has, so it is denied from every checkout and under every `promotion`."""
    if judge_unreadable(bases, directory, found, implicit=False):
        return
    settings = git_settings(directory)
    integration = settings.get("integrationBranch")
    release = settings.get("releaseBranch") or "main"
    if integration and release in bases:
        found["deny"].append(f"`gh pr edit --base {release}` retargets an open PR whose head the "
                             f"command does not say: only `/quenching-git promote` carries "
                             f"`{integration}` to `{release}`.")


def judge_gh(args: list[str], directory, found: dict, settled: bool = True,
             words: list[str] | None = None) -> None:
    """`args` is the call without its `-R`; `words`, the call as written, where a `-R` may also be
    the value of the option before it (`--title -R`)."""
    if args[:2] == ["pr", "merge"]:
        if any(arg == "--admin" or (arg.startswith("--admin=") and arg[8:] not in FALSE_FLAGS)
               for arg in args):
            found["deny"].append("`gh pr merge --admin` skips the branch protection and the "
                                 "required checks: merge with `cq git pr merge`.")
        else:
            found["warn"].append("a raw `gh pr merge` skips `shared.ci.enforce`: merge with "
                                 "`cq git pr merge`.")
        return
    if args[:2] not in (["pr", "create"], ["pr", "new"], ["pr", "edit"]):
        return
    whole = args if words is None else words[1:]
    bases = gh_readings(args[2:], whole, "--base", "-B")
    if args[1] == "edit":
        judge_retarget(bases, directory, found)
        return
    bases.append(option_value(args[2:], "--base", "-B"))
    # the last one is the naive reading, which may take another option's value for the base
    if judge_unreadable(bases, directory, found, implicit=not all(bases[:-1])):
        return
    if selective(directory):
        judge_selective_pr(bases, gh_readings(args[2:], whole, "--head", "-H"), directory, found,
                           settled)
    else:
        judge_release_pr(bases, directory, found)


AZ_FALSE = ("false", "f", "no", "n", "0")  # what az reads as a false boolean


def az_flag(args: list[str], names, *, prefix: str = "") -> bool | str | None:
    """None when absent; else the value of the last `--name value` / `--name=value`, and True for a bare
    flag. `prefix` also accepts the unambiguous argparse abbreviations that start with it."""
    value = None
    for index, arg in enumerate(args):
        name, equals, given = arg.partition("=")
        if name not in names and not (prefix and name.startswith(prefix) and any(n.startswith(name) for n in names)):
            continue
        if equals:
            value = given
        elif index + 1 < len(args) and not args[index + 1].startswith("-"):
            value = args[index + 1]
        else:
            value = True
    return value


def az_true(value) -> bool:
    return value is True or (isinstance(value, str) and value.lower() not in AZ_FALSE)


def judge_az(args: list[str], directory, found: dict, settled: bool = True) -> None:
    if args[:2] not in (["pr", "update"], ["pr", "create"]):
        return
    rest = args[2:]
    if az_true(az_flag(rest, ("--bypass-policy",), prefix="--bypass-p")):
        found["deny"].append(f"`az repos pr {args[1]} --bypass-policy` skips the branch policies and the "
                             + ("required checks: merge with `cq git pr merge`." if args[1] == "update"
                                else "required checks: open the PR without the flag."))
    elif args[1] == "update":
        status = az_flag(rest, ("--status",))
        if (isinstance(status, str) and status.lower() == "completed") \
                or az_true(az_flag(rest, ("--auto-complete",))):
            found["warn"].append("a raw `az repos pr update` completion skips `shared.ci.enforce`: merge "
                                 "with `cq git pr merge`.")
    else:
        targets = [value.removeprefix("refs/heads/") for value in
                   (option_value(rest, "--target-branch", "-t"),
                    az_option(rest, "--target-branch", "-t")) if value]
        if judge_unreadable(targets, directory, found,
                            implicit=not az_option(rest, "--target-branch", "-t")):
            return
        if selective(directory):
            judge_selective_pr(targets, (az_option(rest, "--source-branch", "-s"),), directory, found,
                               settled)
        else:
            judge_release_pr(targets, directory, found)


def judge(command: str, directory) -> dict:
    """`{"deny": [...], "warn": [...]}` for one shell command run from `directory`.

    A CR has two readings and the guard judges both: removed (`igncr`) and a literal character of
    the word (bash on Linux: `\\`+CRLF leaves the LF to end the command). A command holding `$'`
    also has an ANSI-C reading of each (`judge_ansi`). Each reading judges apart the text a heredoc
    that never closes swallowed (`judge_extra`), and a reading that does not tokenize adds the
    denials of its tolerant reading (`judge_tolerant`) and of its prefix (`judge_prefix`). Two more
    readings back the first one up: the heredoc that never closes left in the text
    (`judge_inline`) and the bodies started outside quotes (`judge_deferred`). Every reading only
    adds to the verdict, the strictest wins, and one that raises is discarded alone, so no denial
    hangs on a single part.

    The heredoc delimiter has three readings (`opener`): the regex of the base reading
    (`legacy_heredoc_at`), bash's word (`heredoc_at`) and the word with its quotes only dropped
    (`plain_word_at`). The base reading, `judge_base` (the first reading with the regex, every CR
    reading), always runs first and has no budget. The extra readings run after it in a fixed order,
    each with the regex and with every other reading of the delimiter that reads some `<<` otherwise
    (`other_delimiters`); they stop at the first denial and when `EXTRAS_BUDGET` runs out, so an overrun only drops
    extra readings and the verdict is never looser than the base reading's."""
    global _answers, _command, _deadline
    found: dict = {"deny": [], "warn": []}
    splits = (False, True) if "\r" in command else (False,)
    _answers, _command, _deadline = {}, command, None
    began = time.monotonic()
    try:
        for split in splits:
            merge(found, judge_base, command, split, directory)
        if found["deny"]:
            return found
        _deadline = began + EXTRAS_BUDGET
        for part, split, delimiter in extra_readings(command, splits):
            if spent():
                break
            merge(found, part, command, split, directory, delimiter=delimiter)
            if found["deny"]:
                break
    finally:
        _answers, _command, _deadline = None, "", None
    return found


def other_delimiters(command: str, split: bool) -> list[str]:
    """The readings of the delimiter beyond the regex that read some `<<` of the command otherwise
    than the ones before them: a reading that would repeat one already run is left out."""
    text = command.replace("\r", CR_MARK if split else "")
    positions, index = [], text.find("<<")
    while index >= 0:
        positions.append(index)
        index = text.find("<<", index + 1)
    seen = [[legacy_heredoc_at(text, at) for at in positions]]
    others = []
    for delimiter in DELIMITERS[1:]:
        reading = [opener(text, at, delimiter) for at in positions]
        if reading not in seen:
            seen.append(reading)
            others.append(delimiter)
    return others


def extra_readings(command: str, splits) -> list:
    """`(part, split, delimiter)` of each extra reading, in the order they run: the first reading with
    the other readings of the delimiter, then the inline, deferred, paren and ANSI-C readings with the
    regex and with them. A delimiter check that fails, or answers anything but a list of readings,
    runs every reading of the delimiter."""
    others = []
    for split in splits:
        try:
            found = other_delimiters(command, split)
            if not (isinstance(found, list) and set(found) <= set(DELIMITERS[1:])):
                raise TypeError(found)
        except Exception:
            found = list(DELIMITERS[1:])
        others.append((split, found))
    parts = [judge_main, judge_inline, judge_deferred, judge_paren]
    if "$'" in command:
        parts.append(judge_ansi)
    readings = []
    for part in parts:
        for split, found in others:
            if part is not judge_main:
                readings.append((part, split, "regex"))
            readings += [(part, split, delimiter) for delimiter in found]
    return readings


def read(found: dict, command: str, split: bool, ansi: bool, directory, **mode) -> None:
    """One reading: its tokens, the extra readings of the heredocs it leaves open and of each `$(...)`
    inside double quotes, and its tolerant reading and its prefix when it does not tokenize; it stops
    at its first denial."""
    check()
    tails: list = []
    try:
        tokens = tokens_of(command, split, tails, ansi, **mode)
    except ValueError:  # a reading that does not tokenize leaves the others standing
        tokens = None
        merge(found, judge_tolerant, command, split, directory, ansi, **mode)
        if not found["deny"]:
            merge(found, judge_prefix, command, split, directory, ansi, **mode)
    if tokens is not None:
        judge_reading(tokens, directory, found)
    for tail in tails:
        if found["deny"]:
            return
        check()
        merge(found, judge_extra, tail, split, directory, ansi, **mode)
    for text in indirect_scripts(command, split, ansi, **mode):
        if found["deny"]:
            return
        check()
        merge(found, judge_extra, text, split, directory, ansi, **mode)


def merge(found: dict, part, *args, **mode) -> None:
    """Adds what one reading found; a reading that raises, or returns anything but a dict with a
    `deny` and a `warn` list, adds nothing, except a reading that hits the recursion limit, which
    denies (`RECURSION_REASON`). The result is consumed inside the guard, so no error of
    one reading reaches `decide`."""
    try:
        extra = part(*args, **mode)
        if not isinstance(extra, dict):
            return
        deny, warn = extra.get("deny"), extra.get("warn")
        if not isinstance(deny, list) or not isinstance(warn, list):
            return
        deny = [item for item in deny if isinstance(item, str)]
        warn = [item for item in warn if isinstance(item, str)]
    except RecursionError:  # an input too deep to read whole hides what follows: it is denied, never dropped
        deny, warn = [RECURSION_REASON], []
    except Exception:
        return
    found["deny"] += deny
    found["warn"] += warn


def judge_base(command: str, split: bool, directory) -> dict:
    """The base reading: the first reading with the delimiter of the regex alone, the one every
    verdict keeps. It runs before every other reading and has no budget."""
    found: dict = {"deny": [], "warn": []}
    read(found, command, split, False, directory, delimiter="regex")
    return found


def judge_main(command: str, split: bool, directory, delimiter: str = "bash") -> dict:
    """The first reading: a heredoc that never closes swallows the rest, as bash reads it."""
    found: dict = {"deny": [], "warn": []}
    read(found, command, split, False, directory, delimiter=delimiter)
    return found


def judge_inline(command: str, split: bool, directory, delimiter: str = "bash") -> dict:
    """The reading where a heredoc that never closes swallows nothing: its lines are read as
    commands in the same text, which backs up `judge_extra` (bash 5.2 closes `EOF)` early)."""
    found: dict = {"deny": [], "warn": []}
    read(found, command, split, False, directory, inline=True, delimiter=delimiter)
    return found


def judge_deferred(command: str, split: bool, directory, delimiter: str = "bash") -> dict:
    """The reading where the heredoc bodies start at the first newline outside quotes, as bash
    reads a quote left open on the `<<` line (`cat <<END && it's` reads its body after `it's`)."""
    found: dict = {"deny": [], "warn": []}
    read(found, command, split, False, directory, deferred=True, delimiter=delimiter)
    return found


def judge_paren(command: str, split: bool, directory, delimiter: str = "bash") -> dict:
    """The reading where a line that is the delimiter followed by `)` closes the body, as bash 5.2
    closes `$(cat <<EOF … EOF)`; what follows the `)` is read as commands."""
    found: dict = {"deny": [], "warn": []}
    read(found, command, split, False, directory, paren=True, delimiter=delimiter)
    return found


def judge_extra(command: str, split: bool, directory, ansi: bool = False, **mode) -> dict:
    """The lines a heredoc that never closes swallowed, judged as a command of their own: the
    worst case, since bash runs none of them."""
    global _depth
    if _depth >= TAIL_DEPTH:
        raise RecursionError("the heredoc tails nest past TAIL_DEPTH")
    found: dict = {"deny": [], "warn": []}
    _depth += 1
    try:
        read(found, command, split, ansi, directory, **mode)
    finally:
        _depth -= 1
    return found


def judge_ansi(command: str, split: bool, directory, delimiter: str = "bash") -> dict:
    """The command with each `$'...'` read as bash's ANSI-C quote, which the first reading takes
    for a plain quote that `\\'` closes."""
    found: dict = {"deny": [], "warn": []}
    read(found, command, split, True, directory, delimiter=delimiter)
    return found


def judge_tolerant(command: str, split: bool, directory, ansi: bool = False, **mode) -> dict:
    """The denials of the tolerant reading of a reading that does not tokenize: only `deny`, so it
    adds a denial where that reading used to be dropped, and changes nothing else."""
    found: dict = {"deny": [], "warn": []}
    judge_reading(tolerant_tokens(command, split, ansi, **mode), directory, found)
    return {"deny": found["deny"], "warn": [w for w in found["warn"] if isinstance(w, Ask)]}


def judge_prefix(command: str, split: bool, directory, ansi: bool = False, **mode) -> dict:
    """The denials of what a reading that does not tokenize reads before the word it fails on: only
    `deny`, the backup of `judge_tolerant` for a command before an unclosed quote."""
    found: dict = {"deny": [], "warn": []}
    judge_reading(prefix_tokens(command, split, ansi, **mode), directory, found)
    return {"deny": found["deny"], "warn": [w for w in found["warn"] if isinstance(w, Ask)]}


def judge_reading(tokens: list[str], directory, found: dict) -> None:
    judge_background(tokens, found)
    # a text read apart from its command (`judge_extra`) does not know what runs before it
    following = _depth == 0
    for raw in segments(tokens):
        check()
        settled = following and in_place(raw)
        following = following and plain_push(raw)
        stripped = without_redirects(raw)
        words = command_words(stripped)
        if words[:1] == ["cd"] and len(words) > 1 and command_words(stripped, by_path=False) == words:
            operands = [word for word in words[1:] if word != "--" and not (len(word) > 1 and word[0] == "-")]
            # an escaped CR in any word, or more than one operand ("too many arguments"): the `cd` fails, the cwd stays
            if len(operands) < 2 and not any(CR_MARK in word for word in words):
                directory = moved(directory, words[1])
            continue
        copies_secret(words, directory, found)
        call = git_call(words, directory)
        if call:
            judge_git(call, found)
        judge_consent(stripped, found)
        judge_wrapped(stripped, directory, found)
        judge_braces(words, directory, found)
        args = gh_call(words)
        if args:
            judge_gh(args, directory, found, settled, words)
        az = az_call(words)
        if az:
            judge_az(az, directory, found, settled)


def event_of(raw: str) -> tuple[str | None, str | None]:
    """The shell command and directory, from Claude's `tool_input` or Copilot's `toolArgs`."""
    event = json.loads(raw)
    args = event.get("tool_input")
    if args is None:
        args = event.get("toolArgs")
        if isinstance(args, str):
            args = json.loads(args)
    command = args.get("command") if isinstance(args, dict) else None
    directory = event.get("cwd")
    return (command if isinstance(command, str) else None,
            directory if isinstance(directory, str) and directory else os.getcwd())


def can_ask(raw: str) -> bool:
    """Whether an `ask` reaches a person: the interactive Claude Code terminal, outside a subagent and
    in a mode that does not approve on its own. Anything else, another client included, is no."""
    event = json.loads(raw)
    return (event.get("permission_mode") in ("default", "acceptEdits") and not event.get("agent_id")
            and os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "cli")


def decide(raw: str) -> dict:
    try:
        command, directory = event_of(raw)
        # the quick filter reads the command with its continuations joined, never the event's JSON:
        # text that is not executed (a `description`) cannot change the verdict, and `a\<NL>z` matches
        if not command or not (FAST.search(CONTINUATION.sub("", command)) or FAST.search(command)
                               or FAST.search(command.replace("\r", ""))):
            return {}
        found = judge(command, directory)
    except (ValueError, AttributeError):
        return {}
    denies, notes = list(dict.fromkeys(found["deny"])), list(dict.fromkeys(found["warn"]))
    asks = [note for note in notes if isinstance(note, Ask)]
    warns = [note for note in notes if not isinstance(note, Ask)]
    if not (denies or asks or warns):
        return {}
    specific: dict = {"hookEventName": "PreToolUse"}
    out: dict = {"hookSpecificOutput": specific}
    if denies:
        specific["permissionDecision"] = "deny"
        specific["permissionDecisionReason"] = " ".join(denies)
    elif asks:
        answered = can_ask(raw)
        specific["permissionDecision"] = "ask" if answered else "deny"
        specific["permissionDecisionReason"] = " ".join(asks if answered else [*asks, NOBODY])
    if warns:
        out["systemMessage"] = "; ".join(warns)
        specific["additionalContext"] = " ".join(warns)
    return out


def main() -> None:
    try:
        out = decide(sys.stdin.read())
    except Exception:
        out = {}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
