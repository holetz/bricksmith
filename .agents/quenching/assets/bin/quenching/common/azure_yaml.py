"""Recognize an Azure pipeline by what the file says, never by where it sits.

Azure DevOps takes the YAML path from each pipeline definition; `azure-pipelines.yml` at the root is
only the default. The file is read by line, with no YAML parser, and two questions are kept apart:
`classify` is the audit's and leans to "pipeline" (a file is discarded only on proof), while
`find_pipelines` is what `proof` and `delivery` read and needs positive evidence, because a file
taken for CI by mistake would hide a missing one.
"""
from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path


PIPELINE = "pipeline"
UNKNOWN = "unknown"

_TRIGGERS = frozenset({"trigger", "pr", "schedules"})
_BODY = frozenset({"trigger", "pr", "stages", "jobs", "phases", "steps"})
_TEMPLATE_ONLY = frozenset({"variables", "extends"})   # enough for a file with no body to be executed
# Every key Azure accepts at the top of a pipeline or a template; it refuses a file with any other.
_VOCABULARY = _BODY | _TEMPLATE_ONLY | frozenset({
    "schedules", "parameters", "resources", "pool", "name", "strategy", "container", "services",
    "workspace", "continueonerror", "appendcommitmessagetorunname", "lockbehavior"})

_KEY = re.compile(r"""(?:"(?P<double>[^"\\]*)"|'(?P<single>[^']*)'"""
                  r"""|(?P<plain>[^\s"'&*!?{}\[\]|>%@`,#].*?))\s*:(?:\s|$)""")
_ITEM = re.compile(r"(?:^\s*-\s*(?:\{\s*)?|[\[,]\s*\{\s*)(?:script|bash|pwsh|powershell|task|checkout|template|publish|download"
                   r"|downloadBuild|getPackage|reviewApp|job|deployment|phase|stage)\s*:", re.M)
_EXTENDS = re.compile(r"^(?:\s+|extends\s*:\s*\{\s*)template\s*:", re.M)
_TEMPLATE = re.compile(r"^\s*(?:-\s+)?template:\s*(.+)$")
_FLOW_TEMPLATE = re.compile(r"""(?<![\w.$/-])["']?template["']?\s*:\s*"""
                            r"""(?:"([^"]*)"|'([^']*)'|((?:\$\{\{.*?\}\}|[^\s,{}\[\]"'])+))""", re.I)
_TEMPLATE_BELOW = re.compile(r"""^\s*(?:-\s+)?["']?template["']?\s*:\s*(?:[|>][-+0-9]*)?\s*(?:#.*)?$""", re.I)
_NAMES_BODY = re.compile(r"""(?<![\w.$/-])(?:trigger|pr|stages|jobs|phases|steps)["']?\s*:""", re.I)

_SUFFIXES = (".yml", ".yaml")
_ROOT_NAMES = ("azure-pipelines.yml", "azure-pipelines.yaml")
_NOT_CI = frozenset({"test", "tests", "__tests__", "fixtures", "testdata", "examples", "node_modules",
                     "vendor", "third_party", "site-packages", "venv", ".venv", ".git", ".quenching"})


def is_yaml(path: str) -> bool:
    return path.lower().endswith(_SUFFIXES)


def _top(text: str) -> tuple[set[str], bool, bool]:
    """The top-level keys of every document, lower-cased; whether a top-level line was not
    understood; and whether one is a text-template directive (Helm, Jinja)."""
    keys: set[str] = set()
    unread = templated = False
    root = None   # the indent of the document's own top level
    for line in text.removeprefix("\ufeff").split("\n"):
        body = line.strip()
        if not body or body.startswith("#"):
            continue
        if line.startswith("%"):
            continue
        if re.match(r"(?:---|\.\.\.)(?:\s|$)", line):
            root = None
            rest = line[3:].strip()
            unread = unread or bool(rest and not rest.startswith("#"))
            continue
        indent = len(line) - len(line.lstrip())
        if root is None:
            root = indent
        if indent > root or body == "-" or body.startswith("- ") or body[0] in "]}":
            continue
        if body.startswith(("{{", "{%")):
            templated = True
            continue
        match = _KEY.match(body)
        key = next((v for v in match.groupdict().values() if v is not None), "") if match else ""
        if not key or key.startswith("${{") or key == "<<":
            unread = True
        else:
            keys.add(key.lower())
    return keys, unread, templated


def _levels(text: str) -> bool:
    """Whether the block structure of `text` reads as YAML by line: every indent opened by a parent,
    every line of a mapping a `key:`, every quote and bracket closed. An approximation that errs to
    `False`; `classify` asks it only about a file that names a pipeline key."""
    # [column, is a sequence, may the last entry hold a nested block, may a list sit at this column]
    stack: list[list] = []
    scalar = None                 # the indent a block scalar's lines must exceed
    pending = ""                  # an open quoted or flow value
    for line in text.removeprefix("\ufeff").split("\n"):
        body = line.strip()
        column = len(line) - len(line.lstrip())
        if pending:
            if "\t" in line[:column] or pending[0] in "[{" and _NAMES_BODY.match(body):
                return False               # a pipeline key swallowed by a bracket left open
            pending = _unclosed(pending + "\n" + body)
            if pending == "!":
                return False
            continue
        if scalar is not None:
            if not body or len(line) - len(line.lstrip(" ")) > scalar:
                continue
            scalar = None
        if not body or body.startswith(("#", "{{", "{%")) or line.startswith("%"):
            continue
        if re.match(r"(?:---|\.\.\.)(?:\s|$)", line):
            stack = []
            continue
        if "\t" in line[:column]:
            return False
        item = False
        while True:
            dash = body == "-" or body.startswith("- ")
            popped = False
            while stack and stack[-1][0] > column:
                stack.pop()
                popped = True
            top = stack[-1] if stack else None
            if top is None or top[0] < column:
                if popped and top:
                    return False           # back to a column no entry opened
                if top and not top[2]:     # deeper than an entry that already has its value
                    if not re.search(r":(?:\s|$)", body):
                        body = ""          # a plain scalar's next line
                        break
                    return False
                if top and not item:
                    top[3] = False
                stack.append([column, dash, True, dash])
            elif top[1] != dash and not (dash and top[3]):
                return False
            top = stack[-1]
            top[2] = True
            if not dash:
                break
            item = True
            rest = body[1:].lstrip()
            column += len(body) - len(rest)
            body = rest
            if not body or body.startswith("#"):
                body = ""
                break
            if not _KEY.match(body) and not body.startswith("- "):
                break                      # a scalar item: its value is the whole body
        if not body:
            continue
        match = _KEY.match(body)
        if match:
            value = body[match.end():].strip()
            stack[-1][3] = False
        elif item:
            value = body
        else:
            return False
        value = re.sub(r"^(?:[&!]\S*\s*)+", "", value)
        if not value or value.startswith("#"):
            stack[-1][3] = True
            continue
        stack[-1][2] = False
        if re.match(r"[|>][-+0-9]*\s*(?:#.*)?$", value):
            scalar = stack[-1][0]
        elif value[0] in "\"'[{":
            pending = _unclosed(value)
            if pending == "!":
                return False
        elif re.search(r":\s", re.sub(r"\$\{\{.*?\}\}|\s#.*$", "", value)):
            return False
    return not pending


def _unclosed(value: str) -> str:
    """The quoted or flow value `value` when it is still open, `""` when it closed, `"!"` when
    something other than a comment follows it."""
    depth, quote, index = 0, "", 0
    while index < len(value):
        char = value[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 1
            elif char == quote:
                quote = ""
        elif char in "\"'" and (depth == 0 or value[index - 1] in " \n[{,:"):
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        index += 1
        if depth <= 0 and not quote and value[index:index + 1] != "'":
            rest = value[index:].strip()
            return "!" if rest and not rest.startswith("#") else ""
    return value


def _foreign(text: str) -> bool:
    """Whether the file is one `extends:` or `variables:` key whose value is a plain string or a list
    of strings, each one certainly a string. Azure takes a mapping under `extends` and a mapping or a list of mappings under
    `variables` (learn.microsoft.com/azure/devops/pipelines/yaml-schema/extends and /variables), so
    this is another tool's file. Anything else, an expression or an alias included, is in doubt."""
    lines = [line for line in text.removeprefix("\ufeff").split("\n")
             if line.strip() and not line.lstrip().startswith("#") and line.rstrip() != "---"]
    head = re.match(r"""["']?(?:extends|variables)["']?\s*:(?:\s+(.*?))?\s*$""", lines[0], re.I) if lines else None
    if not head or "{{" in text:
        return False
    value = re.sub(r"(?:^|\s+)#.*$", "", head.group(1) or "")
    if value.startswith("["):
        items = value[1:-1].split(",") if value.endswith("]") and len(lines) == 1 else []
    elif value:
        items = [value] if len(lines) == 1 else []
    else:
        matches = [re.match(r"\s*-\s+(.*)$", line) for line in lines[1:]]
        items = [re.sub(r"\s+#.*$", "", match.group(1)) for match in matches if match] if all(matches) else []
    items = [item.strip() for item in items if item.strip()]
    return bool(items) and all(map(_is_string, items))


def _is_string(item: str) -> bool:
    """A quoted scalar that closes where the item ends, or a plain one with no sign of anything else:
    `"group":secrets` and `? group : g` are mappings, `"a` is not closed."""
    if item[0] in "\"'":
        return bool(re.fullmatch(r""""(?:[^"\\]|\\.)*"|'(?:[^']|'')*'""", item))
    return item[0] not in "{}[]*&!|>-?,%@`" and not any(c in item for c in "{}[]") and not _KEY.match(item)


def classify(text: str) -> str | None:
    """`PIPELINE` for a file with a pipeline's body at its top level, `None` for one that cannot be
    an Azure pipeline or template (a top-level key Azure refuses, a top-level list, nothing it could
    run, a lone `extends:` or `variables:` of a shape Azure refuses), `UNKNOWN` for the rest: the
    reader did not understand the top level, the file may be a `variables:` or `extends:` one, or it
    names a pipeline key somewhere and is not well formed."""
    keys, unread, templated = _top(text)
    if keys & _BODY:
        return PIPELINE
    if unread:
        return UNKNOWN
    if not keys - _VOCABULARY and (templated or keys & _TEMPLATE_ONLY and not _foreign(text)):
        return UNKNOWN
    return UNKNOWN if _NAMES_BODY.search(text) and not _levels(text) else None


def line_templates(line: str) -> list[str]:
    """The `template:` values one line carries, block or flow style, unquoted."""
    if line.lstrip().startswith("#"):
        return []
    found = []
    block = _TEMPLATE.match(line)
    if block:
        found.append(re.sub(r"\s+#.*$", "", block.group(1).strip()).strip().strip("'\""))
    found += [next(v for v in match.groups() if v is not None)
              for match in _FLOW_TEMPLATE.finditer(re.sub(r"\s#.*$", "", line))]
    return list(dict.fromkeys(value for value in found if value))


def _values(text: str) -> list[str]:
    """Every `template:` value of a file, one written on the line after its key included."""
    lines, found = text.split("\n"), []
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("#") and _TEMPLATE_BELOW.match(line):
            below = next((later for later in lines[index + 1:] if later.strip()), "")
            width = len(line) - len(line.lstrip())
            if len(below) - len(below.lstrip()) > width and not _KEY.match(below.strip()):
                found.append(below.strip().strip("'\""))
        else:
            found += line_templates(line)
    return found


def local_ref(path: str, value: str) -> str | None:
    """The file of this repository a `template:` value names: relative to `path`, `/…` to the root,
    `…@self` this repository. `None` when it is another repository's or leaves the root."""
    value = value.removesuffix("@self")
    if not value or "@" in value:
        return None
    ref = value.lstrip("/") if value.startswith("/") else posixpath.join(posixpath.dirname(path), value)
    ref = posixpath.normpath(ref) if ref else ""
    return ref if ref and ref != ".." and not ref.startswith("../") else None


def is_dynamic(value: str) -> bool:
    """Whether only Azure can resolve this `template:` value: it holds an expression or an alias."""
    return "${{" in value or value.startswith("*")


def template_refs(path: str, text: str) -> list[str]:
    """The files of this repository `text` includes by `template:`, each as written."""
    refs = [local_ref(path, value) for value in _values(text)]
    return list(dict.fromkeys(ref for ref in refs if ref))


def dynamic_refs(path: str, text: str) -> list[str]:
    """A pattern, `*` for any text, for every `template:` path that holds an expression: what it may
    name in this repository. A path that begins with one may also start at the root."""
    found = []
    for value in filter(is_dynamic, _values(text)):
        value = re.sub(r"\$\{\{.*?(?:\}\}|$)", "*", value) if "${{" in value else "*"
        value, _at, repository = value.partition("@")
        if repository and repository != "self" and "*" not in repository:
            continue
        if ".." in value.partition("*")[2].split("/"):
            value = "*"
        if value.startswith("*"):
            found.append("*" + value.lstrip("*").lstrip("/"))
        ref = local_ref(path, value)
        if ref:
            found.append(ref)
    return list(dict.fromkeys(found))


def may_name(pattern: str, path: str) -> bool:
    """Whether a pattern of `dynamic_refs` may name `path`. One with no text of its own but a YAML
    suffix says nothing, and one that ends open names only YAML files."""
    if not re.sub(r"\.ya?ml$", "", pattern, flags=re.I).replace("*", "").strip("/."):
        return False
    return (is_yaml(path) or not pattern.endswith("*")) and bool(
        re.fullmatch(".*".join(map(re.escape, pattern.split("*"))), path, re.S))


def _segments(path: str, value: str) -> str | None:
    """A regex for the files a `${{ }}` path of `path` may name, matched by whole segments: an
    expression that is a whole segment stands for any folders or file, one inside a segment never
    crosses a `/`. `None` when the path has no text of its own past the folder of `path`."""
    value, _at, repository = re.sub(r"\$\{\{.*?(?:\}\}|$)", "*", value).partition("@")
    if repository and repository != "self" or "*" not in value:
        return None
    parts = value.lstrip("/").split("/")
    first = next(i for i, part in enumerate(parts) if "*" in part)
    if ".." in parts[first:] or not re.sub(r"\.ya?ml$", "", "".join(parts), flags=re.I).replace("*", "").strip("."):
        return None
    here = "" if value.startswith("/") else posixpath.dirname(path)
    head = posixpath.normpath(posixpath.join(here, *parts[:first])) if here or first else "."
    if head == ".." or head.startswith("../"):
        return None
    regex = "" if head == "." else re.escape(head) + "/"
    if not first and parts[0] == "*":
        regex = ""                      # a leading expression may also start at the root
    for position, part in enumerate(parts[first:], first):
        last = position == len(parts) - 1
        if part == "*":
            regex += ".+" if last else "(?:[^/]+/)*"
        else:
            regex += "[^/]*".join(map(re.escape, part.split("*"))) + ("" if last else "/")
    return regex


def templates_by_expression(root: Path, pipelines: dict[str, list[str]]) -> dict[str, list[str]]:
    """`{pipeline: files whose `${{ }}` path may include it}`, for the listed pipelines that may be
    only a template: no trigger of their own and not the default name. Nothing leaves the list."""
    candidates = [name for name in pipelines
                  if name not in _ROOT_NAMES and not _top(_text(root / name))[0] & _TRIGGERS]
    found: dict[str, list[str]] = {}
    for source in sorted({*pipelines, *(ref for refs in pipelines.values() for ref in refs)}):
        for value in filter(is_dynamic, _values(_text(root / source))):
            if regex := _segments(source, value):
                for name in candidates:
                    if name != source and re.fullmatch(regex, name) and source not in found.get(name, []):
                        found.setdefault(name, []).append(source)
    return found


def _defines(text: str) -> bool:
    """Positive evidence: only keys Azure accepts, a body, and an item or an `extends` of its own."""
    keys, _unread, _templated = _top(text)
    if not keys or keys - _VOCABULARY:
        return False
    return bool(keys & _BODY and (_ITEM.search(text) or _values(text)) or "extends" in keys and _EXTENDS.search(text))


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _yaml_files(root: Path) -> list[str]:
    """The YAML files of the checkout that may be CI. The folder is walked, never asked of git: the
    `proof` front starts no process. A folder with its own `.git` is another checkout."""
    listed = []
    for folder, folders, files in os.walk(root):
        here = Path(folder)
        folders[:] = [name for name in folders
                      if name.lower() not in _NOT_CI and not (here / name / ".git").exists()]
        listed += [(here / name).relative_to(root).as_posix() for name in files
                   if is_yaml(name) and (here / name).is_file() and not (here / name).is_symlink()]
    return sorted(listed)


def find_pipelines(root: Path) -> dict[str, list[str]]:
    """`{pipeline: templates it includes, transitively}` of a checkout, as relative paths. A file
    others include is a pipeline too only when it has a trigger. The default name at the root is
    always a pipeline. Test, fixture, example and dependency folders hold no CI."""
    texts = {name: _text(root / name) for name in _yaml_files(root)}
    named = [name for name in _ROOT_NAMES if (root / name).is_file()]
    shaped = [name for name, text in texts.items() if name not in named and _defines(text)]

    def refs(name: str) -> list[str]:
        if name not in texts:
            texts[name] = _text(root / name)
        return [ref for ref in template_refs(name, texts[name]) if ref != name and (root / ref).is_file()]

    included = {ref for name in shaped + named for ref in refs(name)}
    found = {}
    for name in sorted(named + [n for n in shaped if n not in included or _top(texts[n])[0] & _TRIGGERS]):
        templates: set[str] = set()
        queue = refs(name)
        while queue:
            ref = queue.pop()
            if ref != name and ref not in templates:
                templates.add(ref)
                queue += refs(ref)
        found[name] = sorted(templates)
    return found
