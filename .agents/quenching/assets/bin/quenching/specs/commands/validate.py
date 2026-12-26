"""`validate` — every finding for the whole workspace, in the `sp-*` vocabulary."""
from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess

from quenching.common.config import load_config, namespace
from quenching.common.frontmatter import frontmatter_anomalies
from quenching.common.output import exit_for, shell_line
from quenching.common.paths import repo_path
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import SpecBackend
from quenching.specs.commands.output import Emitter, front_fields, read_one
from quenching.specs.parse import PHASES
from quenching.specs.parse.spec import scan_phase
from quenching.specs.members import origin_url, own_repo, read_members
from quenching.specs.parse.deps import dep_findings, deps_of, find_cycle, find_cycle_through
from quenching.specs.parse.epics import (composition_cycle, composition_findings,
                                         deprecation_findings, has_links, is_remote,
                                         level_findings, parse_items, shared_feature_findings,
                                         task_after_problems)
from quenching.specs.parse.records import unreadable_reason
from quenching.specs.parse.edit import unclosed_fence_at
from quenching.specs.parse.text import body_after_frontmatter
from quenching.specs.parse.sections import (duplicate_headings, gate_report, parse_impact_standards, ready_report,
                                            section_spans, section_state, stray_headings)
from quenching.specs.parse.tasks import (MALFORMED_TASK_REMEDY, spec_label_tasks, _annotation, _files_bad_annotation,
                                         files_unreadable, malformed_tasks,
                                         operational_entries, verify_pipe_masked,
                                         verify_pipe_early_close, PIPE_FORM, PIPE_REMEDY)
from quenching.specs.schema import (MERGE_ANCHORLESS_STRATEGIES, MERGE_NO_PR_STRATEGIES,
                                    MERGE_STRATEGIES, RECORD_NONE_RE, VERIFICATION_POLICIES,
                                    canonical_headings, is_done, load_schema)

DESCOPED_RE = re.compile(r"—\s*descoped\s*:", re.IGNORECASE)


# A task whose title or `verify:` runs a generator writes files; with `files:` empty the
# verifier fails the scope of what it wrote. Heuristic by design: a warning, never an error.
_GENERATOR_RE = re.compile(r"generate_|regenera|espelho", re.IGNORECASE)


# The copies `cq deploy --target . --write` rewrites from this repository's own source. A copy
# counts only where it exists on disk (its parent, for a `(new)` entry), so a target repository —
# no `quenching/` source — and a source path the deploy never installs raise nothing.
_DEPLOY_MIRRORS = (
    ("quenching/assets/", (".agents/quenching/assets/",)),
    ("quenching/references/", (".agents/quenching/references/",)),
    ("quenching/skills/", (".agents/skills/", ".claude/skills/")),
)


# One remedy per anomaly kind of `frontmatter_anomalies`.
ANOMALY_REMEDIES = {
    "comment-stripped": "quote the value, or write the comment on its own line",
    "unterminated-quote": "close the quote",
    "unterminated-list": "close the `[` with a `]`",
    "unread-text": "move the text into the value, or remove it",
    "duplicate-key": "keep one line for the key",
    "swallowed-key": "align the key with the other top-level keys",
    "indented-continuation": "write the value on the key's line, or as a list or a record",
}


def verify_parse_error(verify: str) -> str | None:
    """The bash syntax error of a `verify:` command, or None when it parses (or no bash exists).

    The execute loop runs `verify:` in bash, so `bash -n` is the parser that matters: a backtick
    left open inside double quotes passes every other check and only fails at the baseline."""
    bash = shutil.which("bash")
    if not bash:
        return None
    try:
        r = subprocess.run([bash, "-n", "-c", verify], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode == 0:
        return None
    return (r.stderr or "").strip().splitlines()[-1] if (r.stderr or "").strip() else f"exit {r.returncode}"


def _finding(code: str, severity: str, message: str, **extra) -> dict:
    return {"code": code, "severity": severity, "message": message, **extra}


def _deploy_manifest_files(repo: str) -> frozenset[str]:
    """The keys of `files` in `<repo>/.agents/.quenching-deploy.json`; empty when absent or unreadable.

    The spec-verifier's scope check removes the same keys from the diff, so a mirror listed here is
    implicit (the spec-runner never declares it)."""
    try:
        with open(os.path.join(repo, ".agents", ".quenching-deploy.json"), encoding="utf-8") as fh:
            files = json.load(fh).get("files")
    except (OSError, ValueError, AttributeError):
        return frozenset()
    return frozenset(files) if isinstance(files, dict) else frozenset()


def mirror_dir_in_manifest(mirror: str, keys: frozenset[str]) -> bool:
    """True when a manifest key sits directly in `mirror`'s folder: the deploy installs that folder,
    so the task's own `cq deploy --write` records the new copy as a key (the verifier discounts it).
    A folder the manifest lists nothing in (`checks/`, `evals/`, an unshipped `*-align`) is not."""
    folder = mirror.rsplit("/", 1)[0] + "/"
    return any(k.startswith(folder) and "/" not in k[len(folder):] for k in keys)


def deploy_mirror_findings(tasks: list[dict], repo: str, where: str, spec_id: str) -> list[dict]:
    """`sp-deploy-mirror-undeclared`: an open task editing a deploy source whose copy the deploy
    manifest does not list.

    A mirror that is a key of the manifest's `files` is implicit, never declared (spec-runner,
    and the verifier's scope check), and so is the copy of a `(new)` source whose folder the
    manifest lists, which the task's own deploy records. What is left is a copy the manifest does
    not own, on disk or in a folder the deploy never installs: the execute chain stages only the declared `files:`, and `## Tasks` freezes at `approved`, so
    it costs an extra task or a conclude commit. A warning, never an error."""
    out: list[dict] = []
    implicit = _deploy_manifest_files(repo)
    for t in tasks:
        if t["checked"] or t["operational"]:
            continue
        declared = {repo_path(f) for f in t["files"]}
        missing: list[str] = []
        for entry in t["files"]:
            path = repo_path(entry)
            new = _annotation(entry) == "new"
            for prefix, targets in _DEPLOY_MIRRORS:
                if not path.startswith(prefix):
                    continue
                for target in targets:
                    mirror = target + path[len(prefix):]
                    on_disk = os.path.join(repo, mirror)
                    if mirror in declared or mirror in missing or mirror in implicit:
                        continue
                    if new and not os.path.isfile(on_disk) and mirror_dir_in_manifest(mirror, implicit):
                        continue   # the task's own deploy records this key: implicit, like the rest
                    if os.path.isfile(on_disk) or (new and os.path.isdir(os.path.dirname(on_disk))):
                        missing.append(mirror)
        if missing:
            ident = t["id"] or t["index"]
            out.append(_finding("sp-deploy-mirror-undeclared", "warn",
                                f"{where}: task {ident} edits a deploy source but does not "
                                f"declare the copy `cq deploy` rewrites: {', '.join(missing)}",
                                spec=spec_id, path=where, task=ident, mirrors=missing,
                                remedy="declare " + ", ".join(f"`{m}`" for m in missing) +
                                       " in the task's `files:` (the deploy manifest does not list "
                                       "it, so the verifier does not discount it)"))
    return out


# The pytest options that consume the next token, so that token is a value, never a path.
_PYTEST_VALUE_OPTS = frozenset({"-k", "-m", "-p", "-c", "-o", "-n", "-W", "--rootdir", "--deselect",
                                "--ignore", "--ignore-glob", "--tb", "--maxfail", "--durations",
                                "--junitxml", "--junit-xml", "--cov", "--cov-report", "--basetemp",
                                "--confcutdir", "--log-level", "--import-mode"})
_SEGMENT_RE = re.compile(r"&&|\|\||[;|]")
_UNDECIDABLE = set("$*?[{")


def _verify_test_paths(verify: str) -> list[tuple[str, str]]:
    """`(base, path)` for each repository-relative path `verify:` hands a known test runner.

    `base` is the directory a preceding `cd <dir> &&` moved to ('' for none). Only pytest (in
    any invocation) and `unittest discover -s/-t` are read: their path arguments are paths by
    construction, so a missing one is the exit-4 the spec 304 build met only at execute."""
    out: list[tuple[str, str]] = []
    base = ""
    for segment in _SEGMENT_RE.split(verify):
        try:
            toks = shlex.split(segment)
        except ValueError:
            continue
        if not toks:
            continue
        if toks[0] == "cd":
            if len(toks) != 2 or posixpath.isabs(toks[1]) or _UNDECIDABLE & set(toks[1]):
                return out        # a base no static reading resolves: judge nothing after it
            base = posixpath.normpath(posixpath.join(base, toks[1]))
            continue
        cands: list[str] = []
        # `pytest`, `uv run pytest` and `python3 -m pytest` all name the runner as one token.
        runner = next((i for i, t in enumerate(toks) if t in ("pytest", "py.test")), None)
        if runner is not None:
            skip = False
            for t in toks[runner + 1:]:
                if skip:
                    skip = False
                elif t.startswith("-"):
                    skip = t in _PYTEST_VALUE_OPTS
                elif "/" in t or t.endswith(".py") or "::" in t:
                    cands.append(t.split("::", 1)[0])
        elif "unittest" in toks and "discover" in toks:
            for i, t in enumerate(toks[:-1]):
                if t in ("-s", "--start-directory", "-t", "--top-level-directory"):
                    cands.append(toks[i + 1])
        out.extend((base, c) for c in cands
                   if c and not posixpath.isabs(c) and not (_UNDECIDABLE & set(c)))
    return out


def verify_path_findings(tasks: list[dict], repo: str, where: str, spec_id: str) -> list[dict]:
    """`sp-verify-path-missing`: an open task's `verify:` hands a test runner a missing path.

    Resolved from the task's `cwd:` and any `cd` before it; a path some task of the spec
    declares in `files:` (or a directory above one) is the spec's to create. A warning: the
    file may come from a task that left it undeclared."""
    declared = {posixpath.normpath(repo_path(f)) for t in tasks for f in t["files"]}
    above: set[str] = set()       # every directory holding a declared path
    for d in declared:
        while (d := posixpath.dirname(d)) not in ("", "."):
            above.add(d)
    out: list[dict] = []
    for t in tasks:
        if t["checked"] or not t["verify"]:
            continue
        missing: list[str] = []
        for base, path in _verify_test_paths(t["verify"]):
            rel = posixpath.normpath(posixpath.join(t.get("cwd") or "", base, path))
            if rel in declared or rel in above or rel in missing or rel.startswith(".."):
                continue
            if not os.path.exists(os.path.join(repo, rel)):
                missing.append(rel)
        if missing:
            ident = t["id"] or t["index"]
            out.append(_finding("sp-verify-path-missing", "warn",
                                f"{where}: task {ident} has a `verify:` that hands the test "
                                f"runner a path absent from the work tree: {', '.join(missing)}",
                                spec=spec_id, path=where, task=ident, paths=missing,
                                remedy="correct the path in the task's `verify:`, or declare it "
                                       "in `files:` with `(new)` when a task creates it"))
    return out


def _unittest_dotted(verify: str) -> list[tuple[str, str]]:
    """`(base, dotted)` for each `python3 -m unittest <a>.<b>` target `verify:` names.

    Only the dotted-module form is read; `unittest discover ...` and option tokens are not
    targets. `base` is the directory a preceding `cd <dir> &&` moved to ('' for none)."""
    out: list[tuple[str, str]] = []
    base = ""
    for segment in _SEGMENT_RE.split(verify):
        try:
            toks = shlex.split(segment)
        except ValueError:
            continue
        if not toks:
            continue
        if toks[0] == "cd":
            if len(toks) != 2 or posixpath.isabs(toks[1]) or _UNDECIDABLE & set(toks[1]):
                return out
            base = posixpath.normpath(posixpath.join(base, toks[1]))
            continue
        if "unittest" not in toks or "discover" in toks:
            continue
        i = toks.index("unittest")
        if i == 0 or toks[i - 1] != "-m":
            continue
        for t in toks[i + 1:]:
            if t.startswith("-") or _UNDECIDABLE & set(t):
                continue
            if re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)+", t):
                out.append((base, t))
    return out


def verify_unittest_dotted_findings(tasks: list[dict], repo: str, where: str,
                                    spec_id: str) -> list[dict]:
    """`sp-verify-unittest-dotted`: an open task's `verify:` runs `python3 -m unittest <a>.<b>`
    where the package directory of `<a>` has no `__init__.py`.

    Such a package cannot be imported by dotted name (a sibling helper like `_paths` is not on
    `sys.path`), so the verify passes the develop and fails at execute, after `## Tasks` froze.
    The form that works is `python3 -m unittest discover -s <tests dir> -p <file>.py`."""
    out: list[dict] = []
    for t in tasks:
        if t["checked"] or not t["verify"]:
            continue
        bad: list[str] = []
        for base, dotted in _unittest_dotted(t["verify"]):
            parts = dotted.split(".")
            # The deepest existing directory along the dotted path is the module's package.
            for n in range(len(parts) - 1, 0, -1):
                d = posixpath.normpath(posixpath.join(t.get("cwd") or "", base, *parts[:n]))
                full = os.path.join(repo, d)
                if os.path.isdir(full):
                    if not os.path.isfile(os.path.join(full, "__init__.py")) and dotted not in bad:
                        bad.append(dotted)
                    break
        if bad:
            ident = t["id"] or t["index"]
            out.append(_finding("sp-verify-unittest-dotted", "error",
                                f"{where}: task {ident} has a `verify:` `python3 -m unittest "
                                f"{bad[0]}` whose package has no `__init__.py`: the dotted form "
                                f"cannot import it", spec=spec_id, path=where, task=ident,
                                targets=bad,
                                remedy="use `python3 -m unittest discover -s <tests dir> -p "
                                       "<file>.py` from the repo root"))
    return out


def gate_task_findings(tasks: list[dict], repo: str, where: str, spec_id: str) -> list[dict]:
    """`sp-gate-task-files`: an open task whose `verify:` is the repository's declared closing or
    CI gate and whose `files:` are all globs. It commits nothing, so the runner ticks it with no
    sha, the verifier FAILs it, and `## Tasks` is frozen by then. A warning, never an error."""
    globbed = [t for t in tasks
               if not t["checked"] and t["verify"] and t["files"]
               and all("*" in f for f in t["files"])]
    if not globbed:
        return []
    try:  # quenching-proof is optional: a core deploy does not carry it
        from quenching.proof.config import load_proof_config
    except ModuleNotFoundError as error:
        if error.name not in ("quenching.proof", "quenching.proof.config"):
            raise
        if not namespace(load_config(repo, detect_provider_info=False), "proof"):
            return []
        return [_finding("sp-gate-task-unchecked", "warn",
                         f"{where}: the repository declares a proof configuration but module "
                         f"quenching-proof is not deployed, so whether an open task only runs the "
                         f"repository gate was not checked", spec=spec_id, path=where,
                         remedy="deploy module quenching-proof to run this check")]
    config, _ = load_proof_config(repo)
    scopes = ((config or {}).get("cost") or {}).get("scopes") or {}
    gates = {" ".join(scopes[k].split()) for k in ("close", "ci") if k in scopes}
    return [_finding("sp-gate-task-files", "warn",
                     f"{where}: task {t['id'] or t['index']} only runs the repository gate but "
                     f"declares `files: {', '.join(t['files'])}` — with no commit the verifier "
                     f"FAILs it", spec=spec_id, path=where, task=t["id"] or t["index"],
                     remedy="declare `files: (operational)` before `approved`")
            for t in globbed if " ".join(t["verify"].split()) in gates]


def validate_spec(backend: SpecBackend, s: dict,
                  emitter: Emitter | None = None, sink: dict | None = None,
                  repo: str | None = None) -> list[dict]:
    """Every finding for ONE provider spec, in the v2 `sp-*` vocabulary.

    The phase-scoped rule is asserted against the schema's per-phase sets — the SAME sets
    `promote` gates on, so the two can never drift into disagreeing about what a phase
    requires.

    ASKED OF THE BACKEND, never of the path — and the derivation is the shared one, so this
    validates the same `frontmatter`/`sections`/`tasks` every other command reads. Against
    GitHub the locator is an issue URL, so `read_text` returned nothing and EVERY spec was
    reported missing every required key: 210 fabricated findings on this repository, from
    documents that were entirely well-formed."""
    where = s.get("path") or f"{s['folder']}/{s['id']}"
    spec_id = str(s["id"])
    info, rerr = read_one(backend, s["id"], emitter or Emitter())
    if rerr or info is None:
        # A listing row can disappear between list and read. Deriving from an empty document
        # would fabricate findings from a document that was never read.
        return []
    text, fm = info["text"], info["frontmatter"]
    sections, tasks = info["sections"], info["tasks"]
    out: list[dict] = []
    if sink is not None:
        sink[spec_id] = info      # the epic cross-check reads what this sweep already read

    # BEFORE the required-key checks, so a parse failure is never presented as a
    # content gap — a value this parser could not represent used to surface as a
    # missing `title`, naming the absence rather than the misread that caused it.
    for a in frontmatter_anomalies(text):
        out.append(_finding("sp-frontmatter-unparsed", "warn",
                            f"{where}: `{a['key']}`: {a['detail']}", spec=spec_id, path=where,
                            kind=a["kind"], key=a["key"],
                            remedy=ANOMALY_REMEDIES[a["kind"]]
                                   + " — see /docs/standards/code/frontmatter-parser.md"))

    schema = load_schema()
    for name, rspec in schema.get("frontmatter", {}).get("records", {}).items():
        reason = (unreadable_reason(info, name)
                  if name != "note" and rspec.get("fields") else None)
        if reason:
            out.append(_finding("sp-record-unreadable", "error", f"{where}: {reason}",
                                spec=spec_id, path=where, key=name,
                                remedy=f"rewrite `{name}:` in the document as "
                                       f"`{{{', '.join(f'{f}: …' for f in rspec['fields'])}}}`"))
    for key in schema.get("frontmatter", {}).get("required", []):
        if not str(fm.get(key, "")).strip():
            out.append(_finding("sp-missing-frontmatter", "error",
                                f"{where}: frontmatter has no `{key}`", spec=spec_id,
                                path=where, remedy=f"add `{key}:` to the frontmatter"))
    pol = str(fm.get("verification", "")).strip().lower()
    if pol and pol not in VERIFICATION_POLICIES:
        out.append(_finding("sp-bad-verification", "error",
                            f"{where}: verification `{pol}` is not one of "
                            f"{', '.join(VERIFICATION_POLICIES)}", spec=spec_id, path=where,
                            remedy=f"set verification to one of {', '.join(VERIFICATION_POLICIES)}"))
    priority = fm.get("priority")
    if isinstance(priority, dict):
        levels = (schema.get("frontmatter", {}).get("records", {}).get("priority", {})
                  .get("complexity", {}).get("levels", []))
        comp = str(priority.get("complexity", "")).strip().lower()
        if comp and levels and comp not in levels:
            out.append(_finding("sp-bad-complexity", "warn",
                                f"{where}: priority.complexity `{comp}` is not one of "
                                f"{', '.join(levels)}", spec=spec_id, path=where,
                                remedy=f"set priority.complexity to one of {', '.join(levels)}"))

    for h in stray_headings(sections, schema):
        out.append(_finding("sp-stray-heading", "warn",
                            f"{where}: `## {h}` is not one of the thirteen canonical headings",
                            spec=spec_id, path=where, heading=h,
                            # A REMEDY NAMES AN ACTION THE SURFACE OFFERS. This one read "fold
                            # it into one" for as long as no command could — `cmd_section`
                            # refused a non-canonical heading before it ever looked at
                            # `--write`, so the only way to close the finding was to edit the
                            # document outside the tool. `--fold` is that action now.
                            remedy=("close it with `cq specs section --fold` — `"
                                    + shell_line(["cq", "specs", "section", spec_id, "--fold", h])
                                    + "` demotes it into the "
                                    "canonical section above, text preserved")))

    # A fence the document never closes makes `parse_sections` read every later `## ` as code:
    # those sections vanish from every read without a word, and the next write of the section
    # holding the opener deletes them. `section --write` refuses such a body
    # (`sp-write-unclosed-fence`); this names one that reached the store another way.
    if found := unclosed_fence_at(text):
        lineno, opener = found
        holder = next((h for h, a, b in section_spans(text) if a < lineno - 1 < b), None)
        where_in = f" inside `## {holder}`" if holder else ""
        out.append(_finding("sp-unclosed-fence", "error",
                            f"{where}: line {lineno} opens `{opener}`{where_in} and the fence "
                            f"never closes — every `## ` after it reads as code",
                            spec=spec_id, path=where, line=lineno, opener=opener,
                            heading=holder,
                            remedy=("close the block: `"
                                    + shell_line(["cq", "specs", "section", spec_id, holder]) + "` "
                                    "reads the swallowed sections back inside its body; write "
                                    "them back with the fence closed through `"
                                    + shell_line(["cq", "specs", "section", spec_id,
                                                  f"{holder},<each swallowed heading>", "--write"]) + "`"
                                    if holder else
                                    f"close the block opened at line {lineno}")))

    # The phase-scoped rule governs whether a heading must be PRESENT — so `missing` is
    # checked only against the gate of the phase this spec is IN.
    gates = gate_report({"sections": sections}, s["phase"], schema)
    for h in gates["missing"]:
        out.append(_finding("sp-gate-unmet", "warn",
                            f"{where}: `## {h}` is required in {s['phase']}/ and is absent",
                            spec=spec_id, path=where, heading=h,
                            remedy=shell_line(["cq", "specs", "section", spec_id, h, "--write"])))
    # Malformed is NOT phase-scoped. Once a heading exists it must say something, in any
    # phase: it is neither an answer nor a not-yet, and leaving it for the promote to catch
    # means a spec looks fine right up until the gate refuses it.
    for h in canonical_headings(schema):
        if section_state(sections, h) == "empty":
            out.append(_finding("sp-empty-section", "error",
                                f"{where}: `## {h}` is present but empty — neither an answer "
                                f"nor a not-yet", spec=spec_id, path=where, heading=h,
                                remedy="fill it, or write `- none — <reason>`"))
    # A canonical heading written twice: `parse_sections` keeps the FIRST, so an empty first copy
    # reads as the section while the real text sits under the second — the 1315 shape.
    for h in duplicate_headings(body_after_frontmatter(text)):
        out.append(_finding("sp-duplicate-heading", "error",
                            f"{where}: `## {h}` appears more than once — the parser reads only "
                            f"the first", spec=spec_id, path=where, heading=h,
                            remedy=shell_line(["cq", "specs", "section", spec_id, h, "--write"])
                            + "  (the rewrite drops the later copies)"))
    # `Handoff` is warned on by the derived ready gate: a spec that is buildable but has
    # no executor context is incomplete for the next command.
    ready = ready_report({"sections": sections, "frontmatter": fm}, schema) if s["phase"] == "plans" else None
    if ready and ready["ok"]:
        for h in ready["warn"]:
            out.append(_finding("sp-handoff-empty", "warn",
                                f"{where}: `## {h}` is empty in a spec that meets the ready "
                                f"gate — an executor gets no context", spec=spec_id,
                                path=where, heading=h,
                                remedy="rewrite it after each committed task"))

    declared = parse_impact_standards(text, schema)
    if declared:
        named = "\n".join(t["text"] for t in tasks)
        for p in declared:
            if p not in named:
                out.append(_finding("sp-impact-uncovered", "warn",
                                    f"{where}: `{p}` is declared under ## Impact but no task "
                                    f"names it", spec=spec_id, path=where, standard=p,
                                    remedy="add a task that writes it, or drop the declaration"))

    # A `files:` entry carrying a parenthetical that is not one of the reserved annotations
    # is a human comment the parser must not interpret — kept whole it would reach an
    # executor as a path that exists nowhere, which is the exact silence `_split_files`
    # exists to stop. Refuse it at the points that hand paths out and report it here.
    for t in tasks:
        if t["checked"] and DESCOPED_RE.search(t["text"]):
            continue   # closed as out of scope: its `files:` never reaches an executor
        for entry in t["files"]:
            note = _files_bad_annotation(entry)
            if note:
                out.append(_finding("sp-files-annotation", "error",
                                    f"{where}: task {t['id'] or t['index']} declares files "
                                    f"entry {entry!r} with annotation `({note})` — only "
                                    f"`(new)` and `(operational)` are reserved", spec=spec_id,
                                    path=where, task=t["id"] or t["index"], entry=entry,
                                    remedy="remove the comment — `(new)` and `(operational)` "
                                           "are the only reserved `files:` annotations"))
            # The list form `[a, b]` and wrapping quotes are read by the parser; what is
            # left would reach an executor as a path that exists nowhere. The archive is
            # never rewritten, so it is not judged for this (as in spec 2407).
            why = None if s["phase"] == "archive" else files_unreadable(entry)
            if why:
                out.append(_finding("sp-files-unreadable", "error",
                                    f"{where}: task {t['id'] or t['index']} declares files "
                                    f"entry {entry!r} the parser cannot read as a path — {why}",
                                    spec=spec_id, path=where, task=t["id"] or t["index"],
                                    entry=entry,
                                    remedy="write `files:` as comma-separated paths, or as one "
                                           "list wrapped whole in `[` `]`"))

    # A `verify:` behind a pipe returns the last stage's exit: the task would be committed
    # green over a red command (spec 750, commit 397b23e). Open tasks only — a closed task's
    # verify already ran — and never the archive, which is not rewritten (as in spec 2407).
    if s["phase"] != "archive":
        for t in tasks:
            if t["checked"]:
                continue
            why = verify_pipe_masked(t["verify"])
            if why:
                out.append(_finding("sp-verify-pipe-masked", "error",
                                    f"{where}: task {t['id'] or t['index']} declares "
                                    f"`verify: {t['verify']}` — {why}; {PIPE_REMEDY}",
                                    spec=spec_id, path=where, task=t["id"] or t["index"],
                                    remedy=PIPE_REMEDY))
            why = verify_pipe_early_close(t["verify"])
            if why:
                out.append(_finding("sp-verify-pipe-early-close", "warn",
                                    f"{where}: task {t['id'] or t['index']} declares "
                                    f"`verify: {t['verify']}` — {why}", spec=spec_id,
                                    path=where, task=t["id"] or t["index"],
                                    remedy="run it with no pipe, or end the pipe in a reader "
                                           f"that reads to the end: {PIPE_FORM}"))

    # `(operational)` is EXCLUSIVE. The parser hands an operational task on as `files: []`,
    # so a path beside the marker survives here as a mixed declaration: the marker would
    # hide that path from the verifier's collection of declared paths, which is the one
    # guard that makes the annotation safe to trust. And a marker with no `verify:` has
    # nothing to prove it — the annotation would then assert a task nobody can check.
    for t in tasks:
        if t["operational"]:
            if not t["verify"]:
                out.append(_finding("sp-operational-no-verify", "warn",
                                    f"{where}: task {t['id'] or t['index']} is "
                                    f"`(operational)` with no `verify:` — its only proof is "
                                    f"missing", spec=spec_id, path=where,
                                    task=t["id"] or t["index"],
                                    remedy="declare the `verify:` the task is proved by"))
            continue
        mixed = operational_entries(t["files"])
        if mixed:
            out.append(_finding("sp-files-operational", "error",
                                f"{where}: task {t['id'] or t['index']} declares "
                                f"`(operational)` beside a path — the annotation is "
                                f"exclusive: an operational task writes no repository file",
                                spec=spec_id, path=where, task=t["id"] or t["index"],
                                remedy="keep `(operational)` as the whole `files:`, or "
                                       "declare only the paths the task writes"))

    # `(dropped → <id>)` chains from replacement to replacement and must end at a LIVE task: the
    # verifier excuses the abandoned task's missing sha only because the one at the end carries
    # one, so a dangling or circular chain would excuse a task nobody delivered.
    by_id = {t["id"]: t for t in tasks if t["id"]}
    for t in tasks:
        target = t.get("dropped")
        if not target:
            continue
        ident = t["id"] or t["index"]
        seen, hop, why = {t["id"]}, target, None
        while why is None:
            if hop in seen:
                why = "a chain that loops and never reaches a live task"
            elif hop not in by_id:
                why = "a chain that ends at no task of this document"
            elif by_id[hop].get("dropped"):
                seen.add(hop)
                hop = by_id[hop]["dropped"]
            else:
                break
        if why is None and by_id[hop].get("descoped"):
            why = "a chain that ends at a task descoped with no replacement"
        if why is None:
            continue
        out.append(_finding("sp-dropped-target", "error",
                            f"{where}: task {ident} is `(dropped → {target})`, {why}",
                            spec=spec_id, path=where, task=ident, target=target,
                            remedy="replace the task at the end of the chain with a live one "
                                   "(`task --descope <id> --replaced-by <new-id>`)"))

    # The archive is never rewritten, so there the line is named and blocks nothing.
    for t in malformed_tasks(text):
        out.append(_finding("sp-task-malformed", "warn" if s["phase"] == "archive" else "error",
                            f"{where}: line {t['line']} of ## Tasks, `{t['text']}`, carries a "
                            f"task box not written as `- [ ] ` — it is not read as a task",
                            spec=spec_id, path=where, line=t["line"],
                            remedy=MALFORMED_TASK_REMEDY))

    for t in spec_label_tasks(tasks):
        label = t["text"].split()[0]
        out.append(_finding("sp-task-label-shape", "error",
                            f"{where}: task item `{label} …` uses a spec-item label in a spec "
                            f"with no member — it gets no id, so `next` and `task --check` "
                            f"cannot address it", spec=spec_id, path=where,
                            task=t["index"], line=t["lineno"],
                            remedy="write the task as `- [ ] <section>.<n> <title>` (for "
                                   "example `1.1`), or add `— spec: #<id>` if it names a "
                                   "member spec"))

    ids = [t["id"] for t in tasks if t["id"]]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        out.append(_finding("sp-task-duplicate-id", "error",
                            f"{where}: task id {dup} appears {ids.count(dup)} times",
                            spec=spec_id, path=where, task=dup,
                            remedy="renumber one of the tasks so every id is unique"))

    for t in tasks:
        # `files: []` parses to no entries; a quoted `"[]"` or `` `[]` `` still parses as the
        # single entry `[]`, and that too is the explicit empty declaration.
        if any(f.strip() != "[]" for f in t["files"]) or t["checked"]:
            continue
        if _GENERATOR_RE.search(f"{t['text']} {t['verify'] or ''}"):
            out.append(_finding("sp-generator-no-files", "warn",
                                f"{where}: task {t['id'] or t['index']} runs a generator but "
                                f"declares no `files:` — the verifier fails the scope of what "
                                f"it writes", spec=spec_id, path=where,
                                task=t["id"] or t["index"],
                                remedy="declare the generator's outputs in the task's `files:`"))

    for t in tasks:
        # An archived spec is never rewritten (see `merge_record_finding`), so a finding whose
        # remedy is an edit to it can never clear: the archive is not judged for this.
        if t["checked"] or not t["verify"] or s["phase"] == "archive":
            continue
        err = verify_parse_error(t["verify"])
        if err:
            out.append(_finding("sp-verify-unparseable", "error",
                                f"{where}: task {t['id'] or t['index']} has a `verify:` bash "
                                f"cannot parse: {err}", spec=spec_id, path=where,
                                task=t["id"] or t["index"],
                                remedy="fix the quoting of the task's `verify:` (an open "
                                       "backtick inside double quotes is the usual cause)"))

    if repo:
        out.extend(deploy_mirror_findings(tasks, repo, where, spec_id))
        out.extend(verify_path_findings(tasks, repo, where, spec_id))
        out.extend(verify_unittest_dotted_findings(tasks, repo, where, spec_id))
        out.extend(gate_task_findings(tasks, repo, where, spec_id))

    # `next` opens a task only once every `after:` label is done, so a label nothing carries or
    # a loop between tasks leaves the spec waiting forever with no line named.
    after = task_after_problems(info)
    for u in after["unknown"]:
        out.append(_finding("sp-after-unknown", "error",
                            f"{where}: task {u['task']} comes after `{u['label']}`, which is "
                            f"neither a task nor a spec item", spec=spec_id, path=where,
                            task=u["task"], dependency=u["label"], line=u["line"],
                            remedy="correct or remove the label in the task's `after:`"))
    if after["cycle"]:
        out.append(_finding("sp-after-cycle", "error",
                            f"{where}: task dependency cycle {' -> '.join(after['cycle'])}",
                            spec=spec_id, path=where, cycle=after["cycle"],
                            remedy="remove one `after:` in the reported cycle"))

    # Judged against the READY gate: a spec is "unrefined" once it could be built, not the
    # moment it is captured. Warning on every fresh capture would train the reader to
    # ignore the code.
    if ready and ready["ok"] and not fm.get("refined"):
        out.append(_finding("sp-unrefined", "warn",
                            f"{where}: ready to build, but nobody has interrogated it",
                            spec=spec_id, path=where,
                            remedy="run a refinement pass, or build as-is (never gated)"))
    if s["phase"] == "archive" and not fm.get("outcome") and not is_done(fm):
        out.append(_finding("sp-no-outcome", "warn",
                            f"{where}: archived with no `outcome:` — done and abandoned "
                            f"read alike", spec=spec_id, path=where,
                            remedy=f"`cq specs promote {spec_id} --outcome abandoned`; for "
                                   f"delivered work, record its merge (`cq specs record "
                                   f"{spec_id} merge --set strategy=<strategy> --set "
                                   f"subject=<subject>`), then `cq specs promote {spec_id} "
                                   f"--outcome done`"))
    merge_finding = merge_record_finding(fm, where, spec_id)
    if merge_finding:
        out.append(merge_finding)
    return out


def merge_record_finding(fm: dict, where: str, spec_id: str) -> dict | None:
    """Whether a `merge:` record still says which commit carries the merge.

    TWO forms are legal and both are read forever: the current `{strategy, subject}`, and
    `{strategy, commit}` on a spec archived before the anchor became the subject. The older
    one is never rewritten — a recorded sha describes a commit that exists, and editing an
    archived spec to "fix" it would be a lie about when the record was made."""
    rec = fm.get("merge")
    if not rec:
        return None
    remedy = ("stamp `merge: {strategy: <one of " + ", ".join(MERGE_STRATEGIES) +
              ">, subject: <the merge commit's subject>}`")
    if not isinstance(rec, dict):
        return _finding("sp-bad-merge", "warn",
                        f"{where}: `merge:` is not a {{strategy, subject}} record",
                        spec=spec_id, path=where, remedy=remedy)
    strategy = str(rec.get("strategy", "")).strip().lower()
    subject = str(rec.get("subject", "")).strip()
    if strategy not in MERGE_STRATEGIES:
        return _finding("sp-bad-merge", "warn",
                        f"{where}: merge strategy `{strategy or '(unset)'}` is not one of "
                        f"{', '.join(MERGE_STRATEGIES)}", spec=spec_id, path=where,
                        remedy=remedy)
    if not subject:
        if str(rec.get("commit", "")).strip():
            return None          # the older form, read and left exactly as it was written
        return _finding("sp-bad-merge", "warn",
                        f"{where}: `merge:` names a strategy but nothing to resolve the "
                        f"merge by", spec=spec_id, path=where, remedy=remedy)
    anchorless = strategy in MERGE_ANCHORLESS_STRATEGIES
    explicit_none = bool(RECORD_NONE_RE.match(subject))
    if anchorless and not explicit_none:
        return _finding("sp-bad-merge", "warn",
                        f"{where}: `{strategy}` creates no merge commit, so `subject:` has "
                        f"nothing to point at", spec=spec_id, path=where,
                        remedy="write `subject: none — <why>`")
    if not anchorless and explicit_none:
        return _finding("sp-bad-merge", "warn",
                        f"{where}: `{strategy}` creates a merge commit, so `subject:` must "
                        f"name it rather than be an explicit none", spec=spec_id, path=where,
                        remedy=remedy)
    if str(rec.get("pr", "")).strip() and strategy in MERGE_NO_PR_STRATEGIES:
        return _finding("sp-bad-merge", "warn",
                        f"{where}: `pr:` is set but `{strategy}` has no `gh pr merge` "
                        f"equivalent — the PR route is never offered under it",
                        spec=spec_id, path=where, remedy="drop `pr:`, or record a strategy "
                        f"`gh pr merge` supports ({', '.join(s for s in MERGE_STRATEGIES if s not in MERGE_NO_PR_STRATEGIES)})")
    return None


BY_CODE_SPECS_SHOWN = 6


def epic_sweep(backend: SpecBackend, read: dict, root: str | None = None) -> list[dict]:
    """The composition findings for the specs a sweep already read (`read`: id -> info).

    Only an id the sweep did not read — a member outside a narrowed `--spec`, or one in another
    repository's store — costs one more `read_specs` call per store, so a full sweep of local
    members adds no reads at all. A reference-form `epic:` on a member is never read."""
    wanted: set[str] = set()
    for info in read.values():
        wanted.update(str(i["spec"]) for i in parse_items(info) if i["spec"])
    missing = sorted(wanted - set(read))
    got, unreadable = read_members(backend, missing, root) if missing else ({}, set())
    known = {**read, **got}
    out: list[dict] = []
    self_repo = own_repo(origin_url(root)) if root else None
    for info in read.values():
        if has_links(info):
            out.extend(composition_findings(info, known, unreadable, self_repo))
        out.extend(deprecation_findings(info))
        out.extend(level_findings(info))
    out.extend(shared_feature_findings(known, self_repo))
    cycle = composition_cycle(known)
    if cycle:
        out.append({"code": "sp-link-member-cycle", "severity": "error",
                    "message": f"composition cycle {' -> '.join(cycle)}",
                    "spec": cycle[0], "cycle": cycle,
                    "remedy": "remove one member link in the reported cycle"})
    return out


def dependency_sweep(backend: SpecBackend, read: dict[str, dict]) -> list[dict]:
    """Check the swept specs against their dependency closure, reading extra ids once.

    A narrowed sweep still needs existing targets and cycle paths outside its selection.
    Extra specs supply graph context; their own findings are outside the requested scope.
    """
    known = dict(read)
    attempted = set(read)
    pending = {dep for info in read.values() for dep in deps_of(info["frontmatter"])}
    while missing := sorted(pending - attempted):
        attempted.update(missing)
        got = backend.read_specs(missing)
        pending = set()
        for spec, info in got.items():
            if info is not None:
                known[spec] = info
                pending.update(deps_of(info["frontmatter"]))

    remedies = {
        "sp-dep-missing": "correct or remove the missing id in `dependsOn`",
        "sp-dep-self": "remove the spec's own id from `dependsOn`",
        "sp-dep-cycle": "remove a dependency in the reported cycle from `dependsOn`",
        "sp-dep-dropped": "review and remove or replace the dropped dependency in `dependsOn`",
    }
    findings = dep_findings(known)
    # `dep_findings` reports one cycle; a scoped sweep may need another one, so cut the
    # reported cycle's closing edge and look again until none is left. Cutting an edge, not
    # its nodes, keeps some overlapping cycles; the scoped sweep also searches a cycle
    # through each swept spec on the uncut graph.
    edges = {spec: [d for d in deps_of(info["frontmatter"]) if d != spec]
             for spec, info in known.items()}
    original = {k: list(v) for k, v in edges.items()}
    seen = set()
    cycle = next((f["cycle"] for f in findings if f["code"] == "sp-dep-cycle"), None)
    while cycle:
        seen.add(frozenset(cycle))
        edges[cycle[-2]] = [d for d in edges[cycle[-2]] if d != cycle[-1]]
        cycle = find_cycle(edges)
        if cycle and frozenset(cycle) not in seen:
            findings.append({
                "code": "sp-dep-cycle", "severity": "error", "spec": cycle[0],
                "cycle": cycle, "message": "dependency cycle: " + " -> ".join(cycle),
            })
    for spec in sorted(read):
        cycle = find_cycle_through(original, spec)
        if cycle and frozenset(cycle) not in seen:
            seen.add(frozenset(cycle))
            findings.append({
                "code": "sp-dep-cycle", "severity": "error", "spec": cycle[0],
                "cycle": cycle, "message": "dependency cycle: " + " -> ".join(cycle),
            })
    return [_finding(**finding, remedy=remedies[finding["code"]])
            for finding in findings
            if finding["spec"] in read or set(finding.get("cycle", [])) & set(read)]


def _emit_by_code(args, root: str, specs: list, findings: list, errors: list) -> int:
    """The same sweep, one line per `(code, severity)` instead of one per finding.

    A front large enough to need this is exactly the one whose full payload will not fit: 147
    specs here produce 26 KB of findings that a reader turns into this counting anyway. The
    grouping never filters — every finding is counted, and the elision is of the ID list,
    which is why the count and the shown IDs can differ."""
    groups: dict[tuple[str, str], list[str]] = {}
    for f in findings:
        groups.setdefault((f["code"], f["severity"]), []).append(str(f.get("spec") or "—"))
    ordered = sorted(groups.items(), key=lambda kv: (kv[0][1] != "error", -len(kv[1]), kv[0][0]))
    rows = [{"code": code, "severity": sev, "count": len(ids),
             "specs": sorted(set(ids), key=str)} for (code, sev), ids in ordered]
    # The implicit summary (no --spec, no --full, no --by-code) keeps the spec lists out of the
    # JSON unless asked for with --with-specs: on a store of hundreds of specs they are the bulk.
    implicit = not getattr(args, "by_code", False)
    json_rows = rows
    if implicit and not getattr(args, "with_specs", False):
        json_rows = [{k: v for k, v in r.items() if k != "specs"} for r in rows]
    if args.json:
        payload = {"ok": not errors, **front_fields(root), "specs": len(specs),
                   "byCode": json_rows}
        if implicit:
            payload["summary"] = True
            payload["hint"] = ("summary by code; --with-specs lists the affected specs, "
                               "--spec <id> or --full gives the findings")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return exit_for(findings)
    print(f"specs validate — {root} ({len(errors)} error(s), "
          f"{len(findings) - len(errors)} warning(s)) by code")
    if not rows:
        print("  OK — every spec conforms.")
    for r in rows:
        shown = r["specs"][:BY_CODE_SPECS_SHOWN]
        more = len(r["specs"]) - len(shown)
        tail = ", ".join(shown) + (f", … {more} more" if more else "")
        print(f"  [{r['severity']:<5}] {r['code']:<26} {r['count']:>3}  {tail}")
    return exit_for(findings)


def cmd_validate(args, root: str, out: Emitter) -> int:
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    phase = scan_phase(getattr(args, "phase", None), args.spec)
    specs = backend.list_specs(phase)
    findings: list[dict] = []

    for ph in ([phase] if phase else PHASES):
        d = os.path.join(root, ph)
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if name == "index.md" or name.startswith("."):
                continue
            if os.path.isdir(os.path.join(d, name)):
                # archive/ is DELIBERATELY not migrated — it is historical and read-only, so
                # its v1 `YYYY-MM-DD-<name>/` plan folders are expected, not strays. Flagging
                # them would push a reader to migrate the one tree the design protects.
                if ph == "archive":
                    continue
                findings.append(_finding("sp-stray-dir", "warn",
                                         f"{ph}/{name}/ is a directory — v2 specs are files",
                                         path=f"{ph}/{name}",
                                         remedy="v1 folder? use `/quenching-specs create`"))

    target = [s for s in specs if str(s["id"]) == str(args.spec)] if args.spec else specs
    if args.spec and not target:
        out.emit(args.json, {"ok": False, "code": "sp-unknown-id", "id": args.spec,
                             "message": f"no spec with id '{args.spec}'"},
                 f"error: no spec with id '{args.spec}'")
        return 1
    read: dict[str, dict] = {}
    for s in target:
        findings.extend(validate_spec(backend, s, out, sink=read, repo=root))
    findings.extend(epic_sweep(backend, read, root))
    findings.extend(dependency_sweep(backend, read))

    errors = [f for f in findings if f["severity"] == "error"]
    # A sweep of the whole store defaults to the summary: `full` is absent (True) only for callers
    # that build their own namespace; the CLI and the MCP tool always carry it.
    summary = (not args.spec and not getattr(args, "full", True))
    if getattr(args, "by_code", False) or summary:
        return _emit_by_code(args, root, specs, findings, errors)
    if args.json:
        print(json.dumps({"ok": not errors, **front_fields(root), "specs": len(specs),
                          "findings": findings}, indent=2, ensure_ascii=False))
    else:
        print(f"specs validate — {root} ({len(errors)} error(s), "
              f"{len(findings) - len(errors)} warning(s))")
        for f in findings:
            print(f"  [{f['severity']:<5}] {f['message']}  ({f['code']})")
            if f.get("remedy"):
                print(f"          remedy: {f['remedy']}")
        if not findings:
            print("  OK — every spec conforms.")
    # Errors fail; warnings are reported. This line read `1 if findings else 0` for as long as the
    # verb existed, which contradicted the `"ok": not errors` two lines above it — a warn-only run
    # printed `"ok": true` and exited 1 — and contradicted `components lint`, `components doctor`
    # and `common.output.exit_for`, all three of which count `severity == "error"` alone. Fifteen
    # warn codes reach here (`sp-unrefined`, `sp-no-outcome`, `sp-impact-uncovered`, the six
    # `sp-bad-merge` arms among them), so any conductor gating on this exit code failed on advice.
    # `exit_for` rather than a fourth copy of the predicate: the rule is one, so its implementation
    # is one.
    return exit_for(findings)
