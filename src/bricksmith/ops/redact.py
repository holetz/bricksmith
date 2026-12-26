"""Redaction: secrets and row contents never reach events, reports or alert payloads."""
# ruff: noqa: E501 - regular expressions stay on one line

from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter
from itertools import chain
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterable

REDACTED = "<redacted>"
MAX_TEXT = 500
_MAX_SCAN = 32_768  # patterns scan at most this many characters, whatever the limit
# A capital ``STR`` also opens a few ordinary words, and only those are let go: any other continuation, such as
# ``CONNSTRPROD``, stays a connection string, because in doubt the value is hidden. The exception is of the whole name:
# one with another secret word (``CONN_STRICT_TOKEN``) is still masked as a connection string (``_ordinary``).
_ORDINARY_STR = (
    r"(?-i:(?!(?<=STR)(?:ATEG(?:Y|IES|IC|ICAL|ICALLY|IST|ISTS|IZE|IZES|IZED|IZING)|EAM(?:S|ED|ING|ER|ERS)?"
    r"|UCTUR(?:E|ES|ED|ING|AL|ALLY)|ENGTH(?:S|EN|ENS|ENED|ENING|ENER)?|ESS(?:ES|ED|ING|FUL)?"
    r"|ICT(?:LY|NESS|ER|EST)?)(?![A-Za-z])))"
)
_SENSITIVE_KEY = re.compile(
    r"pass|pwd|secret|token|api[ _-]?key|credential|authorization|auth|private[ _-]?key|cookie|dsn"
    r"|(?:access|account|encryption|signing)[._ -]?key"
    rf"|conn(?:ection)?[._ -]?(?:string|str{_ORDINARY_STR}(?-i:(?![a-z]))|strs(?-i:(?![a-z])))"
    # "sas" only as a word of its own (snake, kebab or camel), never inside one such as "disaster"
    r"|(?-i:(?<![A-Za-z])[Ss][Aa][Ss](?![a-z])|(?<=[a-z])S(?:as|AS)(?![a-z]))",
    re.IGNORECASE,
)
_ROW_KEYS = frozenset(
    {"row", "rows", "record", "records", "sample", "samples", "values", "data", "payload", "content", "body", "frame"}
)
# Known non-secret words that are exactly ``<word>pass`` (``lowpass``, ``bypass``, ``compass``...). Any other
# concatenated ``<qualifier>pass`` (``storepass``, ``keypass``, ``firewallpass``, ``callpass``) is a credential key:
# the exemption needs the WHOLE letter run before ``pass`` to be one of these words, so a qualifier that merely ends
# in one fails closed. Fixed-width lookbehinds anchored at a non-letter or the text start keep the match linear.
_NON_SECRET_PASS_PREFIXES = (
    "low",
    "high",
    "band",
    "all",
    "multi",
    "com",
    "by",
    "over",
    "sur",
    "tres",
    "under",
    "im",
)
_OPEN_PASS = "(?<=[a-z])" + "".join(f"(?<!^{w})(?<![^a-z]{w})" for w in _NON_SECRET_PASS_PREFIXES) + "pass"
_STR_WORD = rf"str{_ORDINARY_STR}(?:ing)?s?(?-i:(?![a-z]))"
_CONNECTION_WORD = r"conn(?:ection)?[._-]?str(?:ing)?s?(?-i:(?![a-z]))"
_SAS_WORD = r"(?-i:(?<![A-Za-z])[Ss][Aa][Ss]|(?<=[a-z])S(?:as|AS))(?-i:(?![a-z]))"  # never "disaster"
_CONNECTION = re.compile(_CONNECTION_WORD, re.IGNORECASE)
_REST_OF_LINE = re.compile(r"[^\r\n]*")
_WORD_START = r"(?-i:(?<![a-z])|(?<=[a-z])(?=[A-Z]))"
_KEYWORD = (
    rf"(?:{_WORD_START}"
    r"(?:pass(?:word|wd|phrase|code)?s?|pwd|secrets?|token|credentials?|authorization|(?:api[ _-]?|private[_-]?)key"
    r"|(?:access|account|encryption|signing)[._-]?key)"
    rf"|{_OPEN_PASS}|(?<=[a-z])pwd"
    r"|(?:secrets?|token)(?:[_-]?key)?|secretkeys?|passwords?|passwds?|passphrases?|apikeys?"
    rf"|{_CONNECTION_WORD}|{_SAS_WORD})(?-i:(?![a-z]))"
)
_SEP = r"[ \t]*(?:=>|:=|==|=|:)[ \t]*"
_HEADER = re.compile(
    rf"(?P<qk>\\?[\"'`])(?=[\w .-]{{0,64}}?{_KEYWORD})[\w .-]{{1,64}}(?P=qk){_SEP}"
    rf"|(?<![\w.-])(?=[\w.-]*?{_KEYWORD})[\w.-]+[\"'`]?{_SEP}",
    re.IGNORECASE,
)
# The plural and the two-word spellings, masked in a second sweep over the already masked text: in one sweep a new
# name could take the next name as its value (``access key: password: x``) and leave the real secret visible.
_SPACED_WORD = (
    rf"(?:{_WORD_START}(?:(?:api|private|access|account|encryption|signing) keys?|secrets? keys?)"
    rf"|conn(?:ection)? {_STR_WORD})(?-i:(?![a-z]))"
)
_PLURAL_WORD = (
    rf"{_WORD_START}(?:(?:api|private)[_-]?|(?:access|account|encryption|signing)[._-]?|(?:secrets?|token)[_-]?)"
    r"keys(?-i:(?![a-z]))"
)
_MORE_WORD = rf"(?:{_PLURAL_WORD}|{_SPACED_WORD})"
_MORE_HEADER = re.compile(
    rf"(?P<qk>\\?[\"'`])(?=[\w .-]{{0,64}}?{_MORE_WORD})[\w .-]{{1,64}}(?P=qk){_SEP}"
    rf"|(?<![\w.-])(?=[\w.-]*?{_PLURAL_WORD})[\w.-]+[\"'`]?{_SEP}"
    rf"|(?<![\w.-])[\w.-]*?{_SPACED_WORD}[\w.-]*[\"'`]?{_SEP}",
    re.IGNORECASE,
)
_MORE_CONNECTION = re.compile(rf"conn(?:ection)?[._ -]?{_STR_WORD}", re.IGNORECASE)
_BLOCK = re.compile(r"[|>](?:[1-9][+-]?|[+-][1-9]?)?[ \t]*(#)?")
_BLOCK_EOL = re.compile(r"\r?\n|$")
_PREFIX = re.compile(r"[bBrRuUfF]{1,2}(?=[\"'`])")
_UNQUOTED = re.compile(r"[^\s,;'\"&)]+")
_SEMICOLON_VALUE = re.compile(r"[^;\r\n]+")
_PLAIN_QUOTES = frozenset({'"', "'", "`"})
_CURLY_CLOSERS = {"\u201c": "\u201d", "\u2018": "\u2019"}
_URL_USER = re.compile(r"://[^/\s:@]*:")
_NON_SPACE = re.compile(r"\S+")
_PORT = re.compile(r"\d{1,5}(?:[/?#]|$)")
_DATABRICKS_TOKEN = re.compile(r"\bdapi[0-9a-f]{12,}\b")
_SIGNATURE = re.compile(r"(?i)([?&;]sig=)[^&;\s\"'<]+")  # the signature of a shared access URL
_WEB_TOKEN = re.compile(r"\b(?:eyJ[A-Za-z0-9_-]{8,}\.){1,2}[A-Za-z0-9_-]{8,}\b")
_WEB_TOKEN_HEAD = re.compile(r"\beyJ(?=[A-Za-z0-9_-]{8})")
_WEB_TOKEN_PART = re.compile(r"[A-Za-z0-9_-]+")
_ROW = re.compile(r"\bRow\((?:[^()]|\([^()]*\))*\)")
# Row contents in brackets run to the first closing mark on their line that ends a word.
_ROWS_HEAD = re.compile(r"(?i)\b(?:rows?|records?|values|sample|data)\s*[=:]\s*[\[({]")
_ROWS_END = re.compile(r"[\])}](?=\s|$|[,;])|\n")
# A URL userinfo with no colon is a token. Up to four lowercase letters it is a user name (``git``, ``user``), and in
# the Azure storage schemes it names the container: both stay.
_URL_TOKEN = re.compile(
    r"(?<=://)(?<!(?i:abfs)://)(?<!(?i:abfss)://)(?<!(?i:wasb)://)(?<!(?i:wasbs)://)"
    r"(?![a-z]{1,4}@)[^/\s:?#;,\"'`<>\\]+(?=@)"
)
# The forms below run after every rule above has masked the text, never beside them: in the same sweep a new name could
# take the next name as its value and leave that one's secret in sight. Here they can only take more away.
_INDEX = r"\[\d{1,4}\]"  # ``access_keys[0]``
_TWO_SPACES = (
    rf"(?:{_WORD_START}(?:(?:api|private|access|account|encryption|signing) {{2}}keys?|secrets? {{2}}keys?)"
    rf"|conn(?:ection)? {{2}}{_STR_WORD})(?-i:(?![a-z]))"
)
# The same names for ``sensitive_key``, apart from ``_SENSITIVE_KEY``: the first sweep reads that one (``_ordinary``), and
# a name added there takes the next name as its value.
_WIDE_KEY = re.compile(
    r"(?:api|private|access|account|encryption|signing) {2}key"
    rf"|conn(?:ection)? {{2}}(?:string|str{_ORDINARY_STR}(?-i:(?![a-z]))|strs(?-i:(?![a-z])))",
    re.IGNORECASE,
)
_WIDE_HEADER = re.compile(
    rf"(?P<qk>\\?[\"'`])(?=[\w .-]{{0,64}}?{_TWO_SPACES})[\w .-]{{1,64}}(?P=qk){_SEP}"
    rf"|(?<![\w.-])(?=[\w.-]*?(?:{_KEYWORD}|{_PLURAL_WORD}))[\w.-]+{_INDEX}[\"'`]?{_SEP}"
    rf"|(?<![\w.-])[\w.-]*?{_TWO_SPACES}[\w.-]*(?:{_INDEX})?[\"'`]?{_SEP}",
    re.IGNORECASE,
)
_WIDE_CONNECTION = re.compile(rf"conn(?:ection)?(?:[._-]| {{1,2}})?{_STR_WORD}", re.IGNORECASE)
# Each further form scans the whole text again, so it runs only on a text that holds what it acts on: an index or two
# spaces for the further names, and for an extension a masked value with a separator after it or on an environment line.
_WIDE_SIGN = re.compile(r"\[\d{1,4}\]|  ")
_EXTEND_SIGN = re.compile(r"<redacted>[;,&]|^[ \t]*(?:export[ \t]+)?[A-Z][A-Z0-9_]*=<redacted>", re.MULTILINE)
# A key given to a flag with a space (``--access-keys <value>``). A plain word after it, a placeholder or a variable
# is help text, not a key.
_KEY_FLAG = re.compile(
    r"(?i)(--(?:[a-z0-9]+[_-])*?(?:access|account|encryption|signing|api|private|secret)[_-]?keys?[ \t]+)"
    r"(?-i:(?!-|=|:|<|\$[\w{(]|[A-Za-z][a-z]*[.,:;!?)]?(?:\s|$)))"
    r"(\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;'\"&)]+)"
)
# The next line of a connection text written under its name: a first setting that ends in ";".
_NEXT_LINE = re.compile(r"(\r?\n[ \t]*)[\"'`]?[A-Za-z][\w .]{0,39}=[^;\r\n]*;[^\r\n]*")
_GLUE = re.compile(r"[;,&]+")
# ``=`` with nothing but ``=`` behind it is the padding of a key, not the start of a setting.
_EQUALS = r"=(?!=*(?:[\s;,&\"']|$))"
_NEXT_SETTING = re.compile(rf"[\w.-]+[ \t]*(?:{_EQUALS}|:(?!//))")
_NEXT_IN_LINE = re.compile(rf"[;,&][ \t]*(?=[\w.-]+[ \t]*(?:{_EQUALS}|:))")
_NOT_A_VALUE = re.compile(r"[=:\[\]{}]|Row\(")  # a later part with one of these is not more of the same value
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*=")
# Where a part of an address after ``;`` or ``#`` names a secret. Bounded, so that a long text stays linear.
_ADDRESS = re.compile(r"(?<![\w+.-])[A-Za-z][\w+.-]{0,30}:/[^\s\"'`<>\\]*")
_PART = re.compile(r"(?<=[;#&])([\w.-]{1,64})=(?!<redacted>)([^;&#]+)")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
# The last stage (``_last_stage``) runs on the text that everything above has masked, and only takes more of it away. No
# rule above reads a name from here: a name added to an earlier sweep would take the next name as its value.
_AUTH_WORD = r"auth[._-]?keys?(?-i:(?![a-z]))"
_AUTH_SPACED = r"auth keys?(?-i:(?![a-z]))"
_AUTH_SIGN = re.compile(r"auth[._ -]?key", re.IGNORECASE)
_AUTH_HEADER = re.compile(
    rf"(?P<qk>\\?[\"'`])(?=[\w .-]{{0,64}}?(?:{_AUTH_WORD}|{_AUTH_SPACED}))[\w .-]{{1,64}}(?P=qk){_SEP}"
    rf"|(?<![\w.-])(?=[\w.-]*?{_AUTH_WORD})[\w.-]+[\"'`]?{_SEP}"
    rf"|(?<![\w.-])[\w.-]*?{_AUTH_SPACED}[\w.-]*[\"'`]?{_SEP}",
    re.IGNORECASE,
)
_NAMES = (
    (_HEADER, _CONNECTION),
    (_MORE_HEADER, _MORE_CONNECTION),
    (_WIDE_HEADER, _WIDE_CONNECTION),
    (_AUTH_HEADER, _CONNECTION),
)
# The block of a private key. The masking above may already have taken ``-----BEGIN`` as the value of a name.
_KEY_KIND = r" ?(?:[A-Z0-9]{1,20} ){0,6}PRIVATE KEY(?: BLOCK)? ?-{4,5}"
_KEY_BEGIN = re.compile(rf"-{{4,5}} ?BEGIN{_KEY_KIND}")
_KEY_BEGIN_LEFT = re.compile(rf"(?:-{{4,5}} ?BEGIN|<redacted>){_KEY_KIND}")
_KEY_END = re.compile(rf"-{{4,5}} ?END{_KEY_KIND}")
_LINE = re.compile(r"[^\r\n]+")
_LINE_END = re.compile(r"[\r\n]")
_SPACES = re.compile(r"[^\S\n]*")
# A value in brackets, or one that goes on after a backslash at the end of the line.
_OPENS = re.compile(r"[=:>][ \t]*[({]|[^\s\\]\\\r?\n")
_GOES_ON = re.compile(r"<redacted>[\")][^\W_]")  # a masked value with more of it past a mark
_CLOSERS = {"(": ")", "{": "}", "[": "]"}
_BRACKET_MARK = re.compile(r"[\"'`(){}\[\]\\]")
_QUOTED_REST = {
    '"': re.compile(r"(?:[^\"\\\r\n]|\\[^\r\n])*+\""),
    "`": re.compile(r"(?:[^`\\\r\n]|\\[^\r\n])*+`"),
    "'": re.compile(r"(?:[^'\\\r\n]|\\[^\r\n]|'(?=[^\W_]))*+'"),
}
_NEXT_WORD = re.compile(r"\r?\n[ \t]*[^\s,;'\"&)]+")
# A secret given to a flag with a space. The name ends in a secret word; ``--no-password`` takes no value.
_SECRET_FLAG = re.compile(
    rf"(?<![\w.-])--?+(?!no[_-])[\w.-]*?(?:{_KEYWORD}|{_PLURAL_WORD}|{_AUTH_WORD}"
    rf"|{_WORD_START}(?:auth|cookies?|dsn)(?-i:(?![a-z])))\d*[ \t]+(?:\\\r?\n[ \t]*)?",
    re.IGNORECASE,
)
_FLAG_VALUE = re.compile(r"[^\s,;'\"&)]+(?:(?:[;,&]+|[\"')](?=[^\W_]))[^\s,;'\"&)]+)*")
# What is no value: one ordinary word, a ``$VARIABLE``, marks alone, or a quote that closes the text around.
_PLAIN = (
    r"[(\[]?[A-Za-z][a-z]*(?:['\u2019][a-z]{1,2})?[\"'`.,:;!?)\]}]*(?:\s|$)"
    r"|\$(?:[A-Za-z_{(]|\d(?!\w))|[^\w\s\"'`\u201c\u2018\\]+(?:\s|$)"
    r"|\\?[\"'`][ \t]*+[}\])]*[ \t]*(?:,[ \t]*\\?[\"'{\[]|[\r\n]|$)"
    r"|([\"'])(?:\$\w+|\$\{\w+\}|<[\w .-]{1,64}>)\1"
)
_NO_FLAG_VALUE = re.compile(rf"{_PLAIN}|[-=:]|<(?!redacted>(?:[;,&]*[^\s,;'\"&)]|[\"')][^\W_]))")
_COOKIE = re.compile(rf"(?<![\w.-])[\w.-]{{0,64}}?cookie[\"'`]?{_SEP}", re.IGNORECASE)
_COOKIE_SIGN = re.compile(r"cookie", re.IGNORECASE)
_NO_COOKIE = re.compile(rf"{_PLAIN}|<[\w .-]{{1,64}}>(?![^\s,;'\"&)])")
_COOKIE_VALUE = re.compile(r"[^\s,;'\"&)]+(?:[\"')](?=[^\W_])[^\s,;'\"&)]+)*")
_COOKIE_PAIRS = re.compile(r"(?:;[ \t]*[\w.!#$%*+^|~-]{1,64}=[^\s;,\"']*)*")


def _quoted_value(text: str, start: int) -> tuple[str, int] | None:
    """Mask a quoted value starting at ``start``: return the replacement and the end index, or ``None``."""
    escaped = text[start : start + 1] == "\\" and text[start + 1 : start + 2] in {'"', "'"}
    opener = text[start : start + (2 if escaped else 1)]
    if not escaped and opener not in _PLAIN_QUOTES and opener not in _CURLY_CLOSERS:
        return None
    if not escaped and opener in _PLAIN_QUOTES and text.startswith(opener * 3, start):
        opener *= 3
    closer = _CURLY_CLOSERS.get(opener, opener)
    i = start + len(opener)
    if escaped:
        return _escaped_value(text, i, opener)
    while i < len(text):
        if text.startswith(closer, i):
            if len(closer) == 1 and text.startswith(closer, i + 1) and opener not in _CURLY_CLOSERS:
                i += 2  # doubled quote is an escape
                continue
            return f"{opener}{REDACTED}{closer}", i + len(closer)
        i += 2 if text[i] == "\\" else 1
    return f"{opener}{REDACTED}{closer}", len(text)


def _escaped_value(text: str, i: int, opener: str) -> tuple[str, int]:
    """Scan an escaped-quoted value: a lone backslash before the quote closes it; longer runs are escapes."""
    quote = opener[1]
    n = len(text)
    while i < n:
        if text[i] != "\\":
            i += 1
            continue
        j = i
        while j < n and text[j] == "\\":
            j += 1
        if j < n and text[j] == quote:
            if j - i == 1:
                return f"{opener}{REDACTED}{opener}", j + 1
            j += 1
        i = j
    return f"{opener}{REDACTED}{opener}", n


def _before_blanks(text: str, index: int) -> int:
    """Return where the spaces and tabs that end at ``index`` start."""
    while index > 0 and text[index - 1] in " \t":
        index -= 1
    return index


def _after_semicolon(text: str, index: int) -> bool:
    """Whether only spaces or tabs separate ``index`` from a preceding ``;``."""
    index = _before_blanks(text, index)
    return index > 0 and text[index - 1] == ";"


class _Lines:
    """Where the lines of a text start and end, asked in order: each question starts from a later index than the last.

    A search from each name to an end of its line that is far away would read the same characters once per name.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.asked = self.start = self.first = 0
        self.stop = -1

    def indent(self, at: int) -> int:
        """Count the spaces that open the line of ``at``, up to ``at``. Only a line feed ends a line here."""
        newline = self.text.rfind("\n", self.asked, at)
        if newline >= 0 or not self.asked:
            self.start = newline + 1
            self.first = _after_spaces(self.text, self.start)
        self.asked = at
        return min(self.first, at) - self.start

    def end(self, at: int) -> int:
        """Index of the first carriage return or line feed at or after ``at``, else the end of the text."""
        if at > self.stop:
            self.stop = _first_line_end(self.text, at)
        return self.stop


def _after_spaces(text: str, at: int) -> int:
    """Index of the first character at or after ``at`` that is a line feed or no space, else the end of the text."""
    return _SPACES.match(text, at).end()  # pyright: ignore[reportOptionalMemberAccess] - matches empty


def _before_spaces(text: str, end: int) -> int:
    """Return where ``text[:end]`` ends without the spaces that close it."""
    while end > 0 and text[end - 1].isspace():
        end -= 1
    return end


def _block_start(text: str, at: int, lines: _Lines) -> int:
    """Return the index past the first line of a YAML block scalar that starts at ``at``, or ``-1`` when none does."""
    mark = _BLOCK.match(text, at)
    if mark is None:
        return -1
    eol = _BLOCK_EOL.match(text, lines.end(mark.end()) if mark.group(1) else mark.end())
    return eol.end() if eol else -1


def _block_scalar_end(text: str, start: int, indent: int) -> int:
    """End of a YAML block scalar: the lines after ``start`` indented deeper than ``indent``, that of the key's line."""
    end = start
    pos = start
    while pos < len(text):
        newline = text.find("\n", pos)
        line = text[pos : len(text) if newline < 0 else newline]
        if line.strip():
            if len(line) - len(line.lstrip()) <= indent:
                break
            end = pos + len(line.rstrip())
        if newline < 0:
            break
        pos = newline + 1
    return end


def _first_line_end(text: str, start: int, stop: int | None = None) -> int:
    """Index of the first carriage return or line feed from ``start`` to ``stop``, else ``stop`` or the end of the text."""
    stop = len(text) if stop is None else stop
    found = _LINE_END.search(text, start, stop)
    return found.start() if found else stop


def _closes(text: str, i: int, quote: str) -> bool:
    """Whether the character at ``i`` closes a ``quote`` region: an apostrophe directly before a letter is prose (``it's``)."""
    return text[i] == quote and (quote != "'" or not text[i + 1 : i + 2].isalnum())


def _quote_step(text: str, i: int, quote: str) -> tuple[int, str]:
    """Advance one character through a quoted region: return the index of the character handled and the quote state.

    A quote region never crosses a newline: the line end closes it, and an escape never consumes a newline.
    """
    ch = text[i]
    if ch in "\r\n":
        return i, ""
    if ch == "\\" and text[i + 1 : i + 2] not in {"\r", "\n"}:
        return i + 1, quote
    return i, "" if _closes(text, i, quote) else quote


def _bracket_ends(text: str) -> dict[int, int]:
    """Map every ``[`` opened outside a quote to the index past its ``]``, or ``-1`` when it never closes.

    One forward pass with a bracket stack: each character is visited once, so the cost is linear whatever the text
    holds. A ``[`` inside a quote region has no entry (ambiguous: the caller treats it as unclosed).
    """
    ends: dict[int, int] = {}
    stack: list[int] = []
    quote = ""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            i, quote = _quote_step(text, i, quote)
        elif ch in _PLAIN_QUOTES and not (ch == "'" and i > 0 and text[i - 1].isalnum()):
            quote = ch
        elif ch == "[":
            stack.append(i)
        elif ch == "]" and stack:
            ends[stack.pop()] = i + 1
        i += 1
    for open_at in stack:
        ends[open_at] = -1
    return ends


def _unclosed_end(text: str, start: int, indent: int) -> int:
    """End of an unresolved bracket under a secret key: its line plus the indented lines after it.

    The continuation stops at a blank line, a line indented no deeper than ``indent``, that of the key's line, or the end
    of the text.
    """
    end = _first_line_end(text, start)
    while end < len(text) and text[end] in "\r\n":
        pos = end + 1 if text[end] == "\n" or text[end + 1 : end + 2] != "\n" else end + 2
        first = _after_spaces(text, pos)
        if first == len(text) or text[first] == "\n" or first - pos <= indent:
            break
        newline = text.find("\n", first)
        end = _before_spaces(text, len(text) if newline < 0 else newline)
        if newline < 0:
            break
    return end


def _ordinary(header: str) -> bool:
    """Whether only an ordinary word (``CONNECTION_STRATEGY``) makes the name in ``header`` look like a connection string."""
    return bool(_CONNECTION.search(header)) and not _SENSITIVE_KEY.search(header)


def _starts_setting(text: str, at: int) -> bool:
    """Whether another setting starts at ``at``, under a plain name or under one of the secret names."""
    return any(header.match(text, at) for header in (_NEXT_SETTING, _HEADER, _MORE_HEADER))


def _environment(text: str, at: int, header: str) -> bool:
    """Whether ``header``, which starts at ``at``, is the name of an environment line: capitals, after ``export`` or nothing."""
    if not _ENV_NAME.fullmatch(header):
        return False
    start = _before_blanks(text, at)
    if start < at and text.endswith("export", 0, start):
        start = _before_blanks(text, start - len("export"))
    return start == 0 or text[start - 1] == "\n"


def _value_end(text: str, header_start: int, header: str, end: int, *, environment: bool | None = None) -> int:
    """Return where the value of an ordinary secret name ends, when it goes on past ``;``, ``,`` or ``&``.

    ``MY_TOKEN=ab;cd`` is one value. It stops before another setting (``a=1;token=x;b=2``), and the query of an address
    keeps its parameters. An environment line (``NAME=value`` at the start, capitals) holds its spaces too; a caller that
    asks more than once for one name says whether it is on such a line (``_environment``).
    """
    if header_start > 0 and text[header_start - 1] in "?&":
        return end
    if _environment(text, header_start, header) if environment is None else environment:
        line_end = _first_line_end(text, end)
        setting = _NEXT_IN_LINE.search(text, end, line_end)
        return setting.start() if setting else _before_spaces(text, line_end)
    while glue := _GLUE.match(text, end):
        value = _UNQUOTED.match(text, glue.end())
        if value is None or _NOT_A_VALUE.search(value.group().rstrip("=")) or _starts_setting(text, glue.end()):
            break
        end = value.end()
    return end


def _extend_values(text: str, header: re.Pattern[str], connection: re.Pattern[str]) -> str:
    """Hide what still belongs to a value under one of ``header``'s names, in a text already masked.

    That is the rest of a value past its separators, and a connection text written on the line below its name.
    """
    out: list[str] = []
    pos = 0
    for match in header.finditer(text):
        if match.start() < pos or _ordinary(match.group()):
            continue
        at = match.end()
        if connection.search(match.group()) and (below := _NEXT_LINE.match(text, at)):
            out += (text[pos:at], below.group(1), REDACTED)
            pos = below.end()
        elif text.startswith(REDACTED, at) and not _after_semicolon(text, match.start()):
            end = at + len(REDACTED)
            stop = _value_end(text, match.start(), match.group(), end)
            if stop > end:
                out.append(text[pos:end])
                pos = stop
    out.append(text[pos:])
    return "".join(out)


def _mask_parts(match: re.Match[str]) -> str:
    """Mask ``name=value`` after ``;`` or ``#`` in an address when the name is a secret's (or ``sig``)."""
    address = match.group()
    start = min((i for i in (address.find(";"), address.find("#")) if i >= 0), default=-1)
    if start < 0:
        return address

    def part(found: re.Match[str]) -> str:
        name = found.group(1).lower()
        # ``auth`` inside a name (``AuthMech``, ``authType``, ``author``) says how, not what: only a name ending in it counts.
        other = sensitive_key(name.replace("authorization", "token").replace("auth", ""))
        secret = other or name == "sig" or name.endswith("auth")
        return f"{found.group(1)}={REDACTED}" if secret else found.group()

    return address[:start] + _PART.sub(part, address[start:])


def _mask_assignments(text: str, header: re.Pattern[str] = _HEADER, connection: re.Pattern[str] = _CONNECTION) -> str:
    """Mask the value of every sensitive-looking ``key SEP value`` in one left-to-right sweep."""
    out: list[str] = []
    pos = 0
    ends = _bracket_ends(text)
    lines = _Lines(text)
    for match in header.finditer(text):
        if match.start() < pos or _ordinary(match.group()):
            continue
        i = match.end()
        replacement: tuple[str, int] | None
        block = _block_start(text, i, lines)
        if block >= 0:
            replacement = (REDACTED, _block_scalar_end(text, block, lines.indent(match.start())))
        elif quoted := _quoted_value(text, prefix.end() if (prefix := _PREFIX.match(text, i)) else i):
            replacement = quoted
        elif connection.search(match.group()):  # its parts are split by ";": the whole line is the value
            end = _REST_OF_LINE.match(text, i).end()  # pyright: ignore[reportOptionalMemberAccess] - matches empty
            replacement = (REDACTED, end) if end > i else None
        elif _after_semicolon(text, match.start()):
            bare = _SEMICOLON_VALUE.match(text, i)
            replacement = (REDACTED, bare.end()) if bare else None
        elif text.startswith("[", i):
            closed = ends.get(i, -1)
            replacement = (REDACTED, closed if closed >= 0 else _unclosed_end(text, i, lines.indent(match.start())))
        else:
            bare = _UNQUOTED.match(text, i)
            replacement = (REDACTED, bare.end()) if bare else None
        if replacement is None:
            continue
        out += (text[pos:i], replacement[0])
        pos = replacement[1]
    out.append(text[pos:])
    return "".join(out)


def _credential_separator(rest: str) -> int:
    """Index of the ``@`` that ends the password in ``rest``, or ``-1`` when the text holds no credential.

    ``rest`` stops where the next URL starts. The separator is the rightmost ``@`` of the token, with no guess at
    the shape of what follows, so everything before it is the password, whatever ``@``, ``/``, ``?`` or ``#`` it
    holds: ambiguity masks more, never less. A leading ``1-5 digits`` then ``/``, ``?``, ``#`` or the end is
    ``host:port`` only when no ``@`` follows it, apart from ``/@alice`` path handles: any other ``@`` makes the
    digits the start of a password, so a port URL with an address in its path is masked as well.
    """
    port = _PORT.match(rest) is not None
    ats: list[int] = []
    at = rest.find("@")
    while at >= 0:
        if not (port and at > 0 and rest[at - 1] == "/"):
            ats.append(at)
        at = rest.find("@", at + 1)
    return ats[-1] if ats else -1


def _mask_url_credentials(text: str) -> str:
    """Keep the user and the host; mask the password, which may itself hold ``/`` or ``@``."""
    out: list[str] = []
    pos = 0
    scan = 0
    while match := _URL_USER.search(text, scan):
        start = match.end()
        nxt = text.find("://", start)
        if nxt >= 0:
            while nxt > start and (text[nxt - 1].isalnum() or text[nxt - 1] in "+.-"):
                nxt -= 1
        end = _NON_SPACE.match(text, start, len(text) if nxt < 0 else nxt)
        stop = end.end() if end else start
        at = _credential_separator(text[start:stop])
        if at < 0:
            scan = start  # not a credential: rescan the text it spans, a later URL may hold one
            continue
        out += (text[pos:start], REDACTED)
        pos = scan = start + at
    out.append(text[pos:])
    return "".join(out)


def _mask_web_tokens(text: str) -> str:
    """Mask what ``_WEB_TOKEN`` matches.

    A first part may hold ``eyJ`` many times over. When the token does not go on after that part, it does not from any
    later ``eyJ`` in it either, so the part is read once.
    """
    out: list[str] = []
    pos = read = 0
    for head in _WEB_TOKEN_HEAD.finditer(text):
        if head.start() < read:
            continue
        token = _WEB_TOKEN.match(text, head.start())
        if token:
            out += (text[pos : head.start()], REDACTED)
            pos = read = token.end()
        else:
            read = _WEB_TOKEN_PART.match(text, head.start()).end()  # pyright: ignore[reportOptionalMemberAccess] - one is there
    out.append(text[pos:])
    return "".join(out)


def _mask_rows(text: str) -> str:
    """Mask row contents in brackets. The search for the closing mark goes on from where the last one stopped."""
    out: list[str] = []
    pos = 0
    end: re.Match[str] | None = None
    for head in _ROWS_HEAD.finditer(text):
        if head.start() < pos:
            continue
        if end is None or end.start() < head.end():
            end = _ROWS_END.search(text, head.end())
        if end is None:
            break
        if end.group() != "\n":
            out += (text[pos : head.end() - 1], REDACTED)
            pos = end.end()
    out.append(text[pos:])
    return "".join(out)


def sensitive_key(name: str) -> bool:
    """Tell whether ``name`` looks like the name of a secret, so that its value is not to be shown."""
    return bool(_SENSITIVE_KEY.search(name) or _WIDE_KEY.search(name))


def _widened(text: str) -> str:
    """Apply the further forms to a text already masked; each only replaces more of it."""
    out = text
    if _WIDE_SIGN.search(out):
        out = _mask_assignments(out, _WIDE_HEADER, _WIDE_CONNECTION)
    out = _ADDRESS.sub(_mask_parts, out)
    out = _KEY_FLAG.sub(rf"\1{REDACTED}", out)  # late: the word after a flag may be the name of the next setting
    if not (_EXTEND_SIGN.search(out) or _NEXT_LINE.search(out)):
        return out
    out = _extend_values(out, _HEADER, _CONNECTION)
    out = _extend_values(out, _MORE_HEADER, _MORE_CONNECTION)
    return _extend_values(out, _WIDE_HEADER, _WIDE_CONNECTION) if _WIDE_SIGN.search(out) else out


def _hide(text: str, spans: list[tuple[int, int, str]], cut: int) -> tuple[str, int]:
    """Replace ``spans`` (in order, apart from each other) and return the text and where ``cut`` falls in it."""
    out: list[str] = []
    pos = moved = 0
    for start, end, mark in spans:
        out += (text[pos:start], mark)
        pos = end
        if end <= cut:
            moved += len(mark) - (end - start)
        elif start < cut:
            moved += start + len(mark) - cut
    out.append(text[pos:])
    return "".join(out), cut + moved


def _key_block_ends(text: str, begin: re.Pattern[str]) -> list[tuple[int, int, int]]:
    """Return start, end of the begin line's mark and end of each private key block: its end line, or the end of the text."""
    found: list[tuple[int, int, int]] = []
    for match in begin.finditer(text):
        if not found or match.start() >= found[-1][2]:
            last = _KEY_END.search(text, match.end())
            found.append((match.start(), match.end(), last.end() if last else len(text)))
    return found


def _key_spans(seen: str, text: str) -> list[tuple[int, int, str]]:
    """Find the private key blocks of ``text``.

    Where the masking took a whole begin line as a value, the lines of that block are known only from ``seen``.
    """
    blocks = _key_block_ends(seen, _KEY_BEGIN)
    if not blocks:
        return []
    spans = [(start, end, REDACTED) for start, _, end in _key_block_ends(text, _KEY_BEGIN_LEFT)]
    if len(_KEY_BEGIN.findall(text)) < len(_KEY_BEGIN.findall(seen)):
        lines = {line.strip() for _, begin, end in blocks for line in seen[begin:end].splitlines()[1:]} - {""}
        left = [m for m in _LINE.finditer(text) if m.group().strip() in lines]
        inside = 0
        apart: list[tuple[int, int, str]] = []
        for line in left:
            while inside < len(spans) and spans[inside][1] <= line.start():
                inside += 1
            if inside == len(spans) or line.end() <= spans[inside][0]:
                apart.append((line.start(), line.end(), REDACTED))
        spans = sorted(spans + apart)
    return spans


def _taken(text: str, match: re.Match[str], connection: re.Pattern[str]) -> int:
    """Where the masking stopped inside the unquoted value of the name in ``match``."""
    at = match.end()
    if connection.search(match.group()):
        return _first_line_end(text, at)
    if _after_semicolon(text, match.start()):
        bare = _SEMICOLON_VALUE.match(text, at)
        return bare.end() if bare else at
    bare = _UNQUOTED.match(text, at)
    return _value_end(text, match.start(), match.group(), bare.end()) if bare else at


def _left_open(value: str) -> str:
    """Return the brackets that ``value`` opens and does not close, and a backslash when it goes on on the next line."""
    stack: list[str] = []
    if value[:1] in {"(", "{"}:
        for ch in value:
            if ch in _CLOSERS:
                stack.append(ch)
            elif stack and ch == _CLOSERS[stack[-1]]:
                stack.pop()
    return "".join(stack) + ("\\" if re.search(r"[^\s\\]\\$", value) else "")


def _openings(seen: str) -> dict[tuple[int, str], list[str]]:
    """List what each secret name's value leaves open where the masking stopped, by name and in order.

    The masked text cannot tell: the opening mark is gone, and ``password=<redacted>, b)`` may be a value in brackets, a
    call or the argument of an outer call.
    """
    found: dict[tuple[int, str], list[str]] = {}
    for kind, (header, connection) in enumerate(_NAMES):
        pos = 0
        for match in header.finditer(seen):
            left = ""
            if match.start() >= pos:
                pos = _taken(seen, match, connection)
                left = _left_open(seen[match.end() : pos])
                if left.endswith("\\") and seen[pos : pos + 1] not in {"\r", "\n"}:
                    left = left[:-1]
            found.setdefault((kind, match.group()), []).append(left)
    return found


class _Opening:
    """What one value leaves open: its brackets, and whether it goes on on the next line.

    Many names may share one opening, so each keeps a reference to it and never a copy.
    """

    def __init__(self, left: str, rank: int) -> None:
        self.rank = rank  # its place among the openings of the text, in the order of ``left``
        self.goes_on = left.endswith("\\")
        self.size = len(left) - self.goes_on
        self.at: dict[str, list[int]] = {closer: [] for closer in _CLOSERS.values()}
        for i in range(self.size):
            self.at[_CLOSERS[left[i]]].append(i)

    def last(self, closer: str, size: int) -> int:
        """Index of the last of the first ``size`` brackets that ``closer`` closes, or ``-1``."""
        found = bisect_left(self.at[closer], size)
        return self.at[closer][found - 1] if found else -1


_SINGLE = {mark: _Opening(mark, 0) for mark in _CLOSERS}


class _Brackets:
    """The brackets open at a point of the text, and where the ones that belong to a secret value close.

    A group is the first ``size`` brackets of an opening. It is kept as that number, not as the brackets: a long opening
    that many names share would else be stored once per name.
    """

    def __init__(self) -> None:
        self.stack: list[tuple[_Opening, int, int]] = []
        self.waiting = dict.fromkeys(_CLOSERS.values(), 0)  # how many groups hold a bracket of each kind
        self.ends: dict[int, int] = {}

    def open(self, opening: _Opening, size: int, owner: int = -1) -> None:
        """Open the first ``size`` brackets of ``opening``; the first of them closes the value that starts at ``owner``."""
        if size:
            self.stack.append((opening, size, owner))
            for closer in self.waiting:
                self.waiting[closer] += opening.last(closer, size) >= 0

    def close(self, closer: str, past: int) -> None:
        """Close the last bracket that ``closer`` closes; the ones opened after it never close."""
        last = -1
        while last < 0 and self.waiting[closer]:
            opening, size, owner = self.stack.pop()
            for kind in self.waiting:
                self.waiting[kind] -= opening.last(kind, size) >= 0
            last = opening.last(closer, size)
            if last == 0 and owner >= 0:
                self.ends[owner] = past
            self.open(opening, max(last, 0), owner)


def _closings(text: str, opened: list[tuple[int, _Opening]]) -> dict[int, int]:
    """Map each index of ``opened`` to the index past the mark that closes the brackets open there, where one does.

    One forward pass. A quote hides the marks inside it; one that does not close on its line hides none.
    """
    brackets = _Brackets()
    plain: dict[str, int] = {}  # up to where a kind of quote is known not to close
    i = turn = 0
    while turn < len(opened) or brackets.stack:
        until = opened[turn][0] if turn < len(opened) else len(text)
        mark = _BRACKET_MARK.search(text, i, until)
        if mark is None:
            if turn == len(opened):
                break
            brackets.open(opened[turn][1], opened[turn][1].size, until)
            i, turn = max(i, until), turn + 1
            continue
        ch, i = mark.group(), mark.end()
        if ch == "\\":
            i += text[i : i + 1] in _PLAIN_QUOTES
        elif ch in _QUOTED_REST:
            if i > plain.get(ch, 0) and not (ch == "'" and text[mark.start() - 1 : mark.start()].isalnum()):
                rest = _QUOTED_REST[ch].match(text, i, until)
                plain[ch] = 0 if rest else _first_line_end(text, i, until)
                i = rest.end() if rest else i
        elif ch in _CLOSERS:
            brackets.open(_SINGLE[ch], 1)
        else:
            brackets.close(ch, i)
    return brackets.ends


def _past_marks(text: str, end: int) -> int:
    """Return where a value ends that goes on past ``"`` or ``)``: only when a letter or a digit follows directly."""
    while text[end : end + 1] in {'"', ")"} and text[end + 1 : end + 2].isalnum():
        end = _UNQUOTED.match(text, end + 1).end()  # pyright: ignore[reportOptionalMemberAccess] - one is there
    return end


class _Head(NamedTuple):
    """A secret name whose value was masked: where it starts, where the masked part ends, and what that leaves open."""

    start: int
    end: int
    name: str
    rank: int  # orders two names at one place, before ``left`` is asked
    left: _Opening


def _rest_end(text: str, head: _Head, closed: int, lines: _Lines) -> int:
    """Return where the value of ``head`` really ends; ``closed`` is past the mark that closes its bracket, or ``-1``."""
    start, end, name, _, left = head
    stop = end
    if left.size:
        close = closed if closed >= 0 else _unclosed_end(text, end, lines.indent(start))
        if text[end:close].strip("()[]{} \t\r\n"):  # an empty bracket keeps its marks
            stop = close
            if text[stop : stop + 1].isalnum():
                stop = _UNQUOTED.match(text, stop).end()  # pyright: ignore[reportOptionalMemberAccess] - one is there
    if left.goes_on:
        while word := _NEXT_WORD.match(text, stop):
            stop = word.end()
            if text[stop - 1] != "\\":
                break
    if _after_semicolon(text, start):
        return stop
    stop = _past_marks(text, stop)
    if stop == end or "\n" in text[end:stop]:
        return stop
    before = end
    environment = _environment(text, start, name)
    while stop > before:
        before = stop
        stop = _past_marks(text, _value_end(text, start, name, stop, environment=environment))
    return stop


def _rest_spans(seen: str, text: str) -> list[tuple[int, int, str]]:
    """Find what still belongs to a masked unquoted value: the rest of its brackets, of its lines, or past a mark."""
    opens = _OPENS.search(seen)
    if not opens and not _GOES_ON.search(text):
        return []
    openings = _openings(seen) if opens else {}
    kinds = {left: _Opening(left, i) for i, left in enumerate(sorted({"", *chain.from_iterable(openings.values())}))}
    heads: list[_Head] = []
    for kind, (header, _) in enumerate(_NAMES):
        matches = list(header.finditer(text))
        times = Counter(match.group() for match in matches)
        # A name that the masking took somewhere breaks the count: then the widest opening stands for all of them.
        widest = {name: kinds[max(lefts, key=len)] for (k, name), lefts in openings.items() if k == kind}
        turn: Counter[str] = Counter()
        for match in matches:
            name = match.group()
            lefts = openings.get((kind, name), [])
            left = kinds[lefts[turn[name]]] if len(lefts) == times[name] else widest.get(name, kinds[""])
            turn[name] += 1
            if text.startswith(REDACTED, match.end()) and not _ordinary(name):
                heads.append(_Head(match.start(), match.end() + len(REDACTED), name, left.rank, left))
    heads.sort()
    opened = {head.end: head.left for head in heads if head.left.size}
    closed = _closings(text, [(end, opened[end]) for end in sorted(opened)])
    spans: list[tuple[int, int, str]] = []
    pos = 0
    lines = _Lines(text)
    for head in heads:
        if head.start < pos:
            continue
        stop = _rest_end(text, head, closed.get(head.end, -1), lines)
        if stop > head.end:
            spans.append((head.end, stop, ""))
            pos = stop
    return spans


def _flag_spans(text: str) -> list[tuple[int, int, str]]:
    """Find the word, or the quoted text, after a flag with a secret name."""
    spans: list[tuple[int, int, str]] = []
    pos = 0
    for match in _SECRET_FLAG.finditer(text):
        at = match.end()
        if match.start() < pos or _NO_FLAG_VALUE.match(text, at):
            continue
        quoted = _quoted_value(text, at)
        end = quoted[1] if quoted else at
        if (not quoted or text[end : end + 1].isalnum()) and (word := _FLAG_VALUE.match(text, end)):
            end = word.end()
        if end > at:
            spans.append((at, end, REDACTED))
            pos = end
    return spans


def _cookie_spans(text: str) -> list[tuple[int, int, str]]:
    """Find the value of a cookie; after ``Cookie:`` it is a list of pairs."""
    matches = [match for match in _COOKIE.finditer(text) if not _NO_COOKIE.match(text, match.end())]
    opened = [(m.end() + 1, _SINGLE[text[m.end()]]) for m in matches if text[m.end() : m.end() + 1] in _CLOSERS]
    closed = _closings(text, opened)
    spans: list[tuple[int, int, str]] = []
    pos = 0
    for match in matches:
        at = match.end()
        if match.start() < pos:
            continue
        if text[at : at + 1] in _CLOSERS:
            end = closed.get(at + 1) or _first_line_end(text, at)
        elif quoted := _quoted_value(text, prefix.end() if (prefix := _PREFIX.match(text, at)) else at):
            end = quoted[1]
        elif word := _COOKIE_VALUE.match(text, at):
            end = word.end()
            if match.group().rstrip().endswith(":") or "=" in word.group():
                end = _COOKIE_PAIRS.match(text, end).end()  # pyright: ignore[reportOptionalMemberAccess] - matches empty
        else:
            continue
        spans.append((at, end, REDACTED))
        pos = end
    return spans


def _mask_auth_keys(text: str) -> str:
    """Mask the value of each name that ``_AUTH_HEADER`` finds."""
    return _extend_values(_mask_assignments(text, _AUTH_HEADER, _CONNECTION), _AUTH_HEADER, _CONNECTION)


def _last_stage(seen: str, text: str, cut: int) -> tuple[str, int]:
    """Take more away from ``text``, which every rule above has masked, and return where ``cut`` falls in the result.

    ``seen`` is the text before the masking: it tells what the masked text no longer shows, and nothing comes from it.
    Following ``cut`` keeps out of sight what lies past the limit, however much shorter the text gets.
    """
    if _AUTH_SIGN.search(text):
        # A value may close past the cut, and what follows it is not to come into view: only what the text up to the cut
        # gives on its own stays before the cut.
        before = _mask_auth_keys(text[:cut])
        text = _mask_auth_keys(text)
        cut = next((i for i, (one, two) in enumerate(zip(before, text, strict=False)) if one != two), len(before))
        cut = min(cut, len(text))
    text, cut = _hide(text, _key_spans(seen, text), cut)
    text, cut = _hide(text, _rest_spans(seen, text), cut)
    text, cut = _hide(text, _flag_spans(text), cut)
    return _hide(text, _cookie_spans(text), cut) if _COOKIE_SIGN.search(text) else (text, cut)


def redact_text(text: str, secrets: Iterable[str] = (), limit: int = MAX_TEXT) -> str:
    """Mask secret-looking assignments, tokens, credentials in URLs, ``Row(...)`` and literal ``secrets``; bound the length."""
    out = text
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        out = out.replace(secret, REDACTED)
    window = max(limit, _MAX_SCAN)
    cut = len(out) > window
    out = out[:window]
    seen = out
    out = _mask_url_credentials(_mask_assignments(_BEARER.sub(rf"\1 {REDACTED}", out)))
    out = _SIGNATURE.sub(rf"\1{REDACTED}", _DATABRICKS_TOKEN.sub(REDACTED, out))
    out = _mask_rows(_ROW.sub(f"Row({REDACTED})", _mask_web_tokens(out)))
    out = _URL_TOKEN.sub(REDACTED, out)  # after ``Row(...)``, whose closing parenthesis a userinfo could hold
    out = _mask_assignments(out, _MORE_HEADER, _MORE_CONNECTION)
    out = _widened(out)
    most = max(limit - 1, 0)
    cut = cut or len(out) > limit
    out, end = _last_stage(seen, out, min(most, len(out)) if cut else len(out))
    if cut or len(out) > limit:
        out = out[: min(end, most)] + "…"
    return out


def redact_value(value: Any, secrets: Iterable[str] = (), *, key: str = "", depth: int = 0) -> Any:  # noqa: ANN401, PLR0911
    """Redact a JSON-like value recursively: sensitive keys and row-content keys are masked, text is scrubbed."""
    if key and (_SENSITIVE_KEY.search(key) or key.lower() in _ROW_KEYS):
        return REDACTED
    if depth > 6:  # noqa: PLR2004 - bounds recursion on pathological inputs
        return REDACTED
    keep = tuple(secrets)
    if isinstance(value, dict):
        return {str(k): redact_value(v, keep, key=str(k), depth=depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_value(v, keep, depth=depth + 1) for v in list(value)[:50]]
    if isinstance(value, str):
        return redact_text(value, keep)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(repr(value), keep)
