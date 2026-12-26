"""Redaction: secrets and row contents never reach events, reports or alert payloads."""
# ruff: noqa: E501 - regular expressions stay on one line

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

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
_BLOCK = re.compile(r"[|>](?:[1-9][+-]?|[+-][1-9]?)?[ \t]*(?:#[^\r\n]*)?(?:\r?\n|$)")
_PREFIX = re.compile(r"[bBrRuUfF]{1,2}(?=[\"'`])")
_UNQUOTED = re.compile(r"[^\s,;'\"&)]+")
_SEMICOLON_VALUE = re.compile(r"[^;\r\n]+")
_PLAIN_QUOTES = frozenset({'"', "'", "`"})
_CURLY_CLOSERS = {"\u201c": "\u201d", "\u2018": "\u2019"}
_URL_USER = re.compile(r"://[^/\s:@]*:")
_NON_SPACE = re.compile(r"\S+")
_PORT = re.compile(r"\d{1,5}(?:[/?#]|$)")
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bdapi[0-9a-f]{12,}\b"), REDACTED),
    (re.compile(r"(?i)([?&;]sig=)[^&;\s\"'<]+"), rf"\1{REDACTED}"),  # the signature of a shared access URL
    (re.compile(r"\b(?:eyJ[A-Za-z0-9_-]{8,}\.){1,2}[A-Za-z0-9_-]{8,}\b"), REDACTED),
    (re.compile(r"\bRow\((?:[^()]|\([^()]*\))*\)"), f"Row({REDACTED})"),
    (
        re.compile(r"(?i)\b(rows?|records?|values|sample|data)(\s*[=:]\s*)[\[({].*?[\])}](?=\s|$|[,;])"),
        rf"\1\2{REDACTED}",
    ),
)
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
_ENV_HEAD = re.compile(r"[ \t]*(?:export[ \t]+)?")
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*=")
# Where a part of an address after ``;`` or ``#`` names a secret. Bounded, so that a long text stays linear.
_ADDRESS = re.compile(r"(?<![\w+.-])[A-Za-z][\w+.-]{0,30}:/[^\s\"'`<>\\]*")
_PART = re.compile(r"(?<=[;#&])([\w.-]{1,64})=(?!<redacted>)([^;&#]+)")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")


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


def _after_semicolon(text: str, index: int) -> bool:
    """Whether only spaces or tabs separate ``index`` from a preceding ``;``."""
    while index > 0 and text[index - 1] in " \t":
        index -= 1
    return index > 0 and text[index - 1] == ";"


def _block_scalar_end(text: str, start: int, key_start: int) -> int:
    """End of a YAML block scalar: the lines after ``start`` indented deeper than the key's line."""
    line_start = text.rfind("\n", 0, key_start) + 1
    head = text[line_start:key_start]
    indent = len(head) - len(head.lstrip())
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


def _first_line_end(text: str, start: int) -> int:
    """Index of the first carriage return or line feed at or after ``start``, else the end of the text."""
    ends = (found for found in (text.find("\r", start), text.find("\n", start)) if found >= 0)
    return min(ends, default=len(text))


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


def _unclosed_end(text: str, start: int, key_start: int) -> int:
    """End of an unresolved bracket under a secret key: its line plus the indented lines after it.

    The continuation stops at a blank line, a line indented at or left of the key's line, or the end of the text.
    """
    line_start = text.rfind("\n", 0, key_start) + 1
    head = text[line_start:key_start]
    indent = len(head) - len(head.lstrip())
    end = _first_line_end(text, start)
    while end < len(text) and text[end] in "\r\n":
        pos = end + 1 if text[end] == "\n" or text[end + 1 : end + 2] != "\n" else end + 2
        newline = text.find("\n", pos)
        line = text[pos : len(text) if newline < 0 else newline]
        if not line.strip() or len(line) - len(line.lstrip()) <= indent:
            break
        end = pos + len(line.rstrip())
        if newline < 0:
            break
    return end


def _ordinary(header: str) -> bool:
    """Whether only an ordinary word (``CONNECTION_STRATEGY``) makes the name in ``header`` look like a connection string."""
    return bool(_CONNECTION.search(header)) and not _SENSITIVE_KEY.search(header)


def _starts_setting(text: str, at: int) -> bool:
    """Whether another setting starts at ``at``, under a plain name or under one of the secret names."""
    return any(header.match(text, at) for header in (_NEXT_SETTING, _HEADER, _MORE_HEADER))


def _value_end(text: str, header_start: int, header: str, end: int) -> int:
    """Return where the value of an ordinary secret name ends, when it goes on past ``;``, ``,`` or ``&``.

    ``MY_TOKEN=ab;cd`` is one value. It stops before another setting (``a=1;token=x;b=2``), and the query of an address
    keeps its parameters. An environment line (``NAME=value`` at the start, capitals) holds its spaces too.
    """
    if header_start > 0 and text[header_start - 1] in "?&":
        return end
    line_start = text.rfind("\n", 0, header_start) + 1
    if _ENV_NAME.fullmatch(header) and _ENV_HEAD.fullmatch(text, line_start, header_start):
        line_end = _first_line_end(text, end)
        setting = _NEXT_IN_LINE.search(text, end, line_end)
        return setting.start() if setting else len(text[:line_end].rstrip())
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
    for match in header.finditer(text):
        if match.start() < pos or _ordinary(match.group()):
            continue
        i = match.end()
        replacement: tuple[str, int] | None
        block = _BLOCK.match(text, i)
        if block:
            replacement = (REDACTED, _block_scalar_end(text, block.end(), match.start()))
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
            replacement = (REDACTED, closed if closed >= 0 else _unclosed_end(text, i, match.start()))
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


def redact_text(text: str, secrets: Iterable[str] = (), limit: int = MAX_TEXT) -> str:
    """Mask secret-looking assignments, tokens, credentials in URLs, ``Row(...)`` and literal ``secrets``; bound the length."""
    out = text
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        out = out.replace(secret, REDACTED)
    window = max(limit, _MAX_SCAN)
    cut = len(out) > window
    out = out[:window]
    out = _mask_url_credentials(_mask_assignments(_BEARER.sub(rf"\1 {REDACTED}", out)))
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    out = _URL_TOKEN.sub(REDACTED, out)  # after ``Row(...)``, whose closing parenthesis a userinfo could hold
    out = _mask_assignments(out, _MORE_HEADER, _MORE_CONNECTION)
    out = _widened(out)
    if cut or len(out) > limit:
        out = out[: max(limit - 1, 0)] + "…"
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
