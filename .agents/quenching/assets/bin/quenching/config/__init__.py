"""The `config` pillar's own entry point — views over the configuration layers, and the seed.

`export` prints the repository layer through the active provider, `init` seeds the file and `check` lists what it lacks.
`schema` prints the key registry; `set` and `unset` are the only writers of one key in one layer. `show --effective` prints every key with
its effective value and the layer that supplied it (`default`, `user`, `repository`, `branch`)."""
from __future__ import annotations

import argparse
import difflib
import json
import os
import shlex
import sys

from quenching.common.front import resolve_root
from quenching.common.config import (LOCAL_CONFIG_FILE, config_name, config_name_for, config_path,
                                      DEFAULT_PROVIDER, DENYLIST_KEY, PROVIDER_ENV,
                                      active_provider, denylist_declaration, find_repo_root, layer_warnings,
                                      local_config_path, posix_path, repository_document)
from quenching.common.git import _git, real_git_path
from quenching.common.io import duplicate_keys_message, keep_eol, loads_noting_duplicates, write_text
from quenching.common.output import (FINDINGS, OK, REFUSAL, NoAbbrevParser, emit, printable,
                                      refuse)
from quenching.common.version import VERSION
from quenching.config.effective import effective
from quenching.config.host import build_plan, load_settings
from quenching.config.schema import REGISTRY, schema as key_schema, unknown_leaves, validate
from quenching.config.seed import (blocked_node, missing_keys, seed_document, set_leaf,
                                   unset_leaf)


def _render(payload: dict) -> str:
    lines = ["layers (low to high precedence):"]
    for layer in payload["layers"]:
        state = ("unparseable: " + layer["unparseable"] if layer["unparseable"]
                 else "present" if layer["present"] else "absent")
        if layer.get("applies") is False:
            state = "not applied (backend is not git)"
        lines.append(f"  {layer['name']:<11} {layer['path'] or '-'}  [{state}]")
    lines.append("")
    rows = [(printable(row["key"]), row) for row in payload["values"]]
    width = max((len(key) for key, _ in rows), default=0)
    for key, row in rows:
        value = _terminal_safe(json.dumps(row["value"], ensure_ascii=False))
        lines.append(f"{key:<{width}} = {value}  [{row['source']}]")
    if payload.get("warnings"):
        lines.extend(["", "warnings:",
                      *(f"  {printable(warning)}" for warning in payload["warnings"])])
    return "\n".join(lines)


def cmd_show(args) -> int:
    payload = {"ok": True, **effective(resolve_root(args.root))}
    emit(args.json, payload, _render(payload))
    return 0


def cmd_host(args) -> int:
    settings, warnings = load_settings(resolve_root(args.root))
    payload = {"ok": True, **settings, "warnings": warnings}
    if args.plan:
        command = [c for c in args.command if c != "--"] if args.command else []
        try:
            steps, notes = build_plan(settings, os.path.basename(resolve_root(args.root)), command)
        except ValueError as exc:
            print(f"cq config host: {exc}", file=sys.stderr)
            return REFUSAL
        payload.update(steps=steps, notes=notes)
        text = "\n".join(f"{s['step']:<5} {shlex.join(s['argv'])}" for s in steps)
        text += "".join(f"\nnote: {n}" for n in notes)
    else:
        text = "\n".join(f"{k} = {json.dumps(v, ensure_ascii=False)}"
                         for k, v in settings.items())
    text += "".join(f"\nwarning: {w}" for w in warnings)
    emit(args.json, payload, text)
    return 0


def _file_only(verb: str, args) -> int | None:
    """Refuse a file write or audit while another provider answers: the service would not get it."""
    provider, refusal = active_provider()
    if provider is None:
        return refuse(refusal, args.json)
    if provider.name == DEFAULT_PROVIDER:
        return None
    return refuse({
        "code": "cq-config-provider-not-file", "provider": provider.name,
        "message": f"cq config {verb} works on {config_name_for(resolve_root(args.root))}, and "
                   f"{PROVIDER_ENV}={provider.name} is active",
        "remedy": f"unset {PROVIDER_ENV} to use the file, or change the configuration through {provider.name}",
    }, args.json)


def cmd_export(args) -> int:
    document, info, refusal = repository_document(resolve_root(args.root))
    if refusal:
        return refuse(refusal, args.json)
    if document is None:
        state = "is unparseable: " + info["unparseable"] if info["unparseable"] else "holds no document"
        return refuse({
            "code": "cq-config-unparseable" if info["unparseable"] else "cq-config-absent",
            "provider": info["name"], "config": info["path"],
            "message": f"provider {info['name']} {state}",
            "remedy": "fix or create the repository configuration before exporting it",
        }, args.json)
    duplicates = info.get("duplicateKeys")
    warnings = ([duplicate_keys_message(config_name(info["path"]), duplicates)]
                if duplicates else [])
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    space, _, key = DENYLIST_KEY.partition(".")
    if isinstance(document.get(space), dict) and key in document[space]:
        document = {**document, space: {**document[space], key: "(private)"}}
    try:
        emit(args.json, {"ok": True, "provider": info["name"], "path": posix_path(info["path"]),
                         "document": document, **({"warnings": warnings} if warnings else {})},
             _terminal_safe(json.dumps(document, indent=2, ensure_ascii=False)))
    except RecursionError:      # the indented encoder recurses once per level
        return refuse({"code": "cq-config-too-deep", "provider": info["name"],
                       "config": info["path"],
                       "message": f"{info['path']} is nested too deeply to be written as JSON",
                       "remedy": "flatten the repository configuration before exporting it"},
                      args.json)
    return OK


def _terminal_safe(text: str) -> str:
    """JSON text with each unprintable character it left raw written as a `\\u` escape, which
    reads back as the same document."""
    return "".join(c if c == "\n" or c.isprintable() else json.dumps(c)[1:-1] for c in text)


def cmd_init(args) -> int:
    if (refused := _file_only("init", args)) is not None:
        return refused
    root = resolve_root(args.root)
    path = config_path(find_repo_root(root))
    if os.path.isfile(path):
        return refuse({
            "code": "cq-config-present", "config": path,
            "message": f"{config_name(path)} already exists; init will not overwrite it",
            "remedy": "run `cq config check` to list the seeded keys it lacks, and add them by hand",
        }, args.json)
    document = seed_document(root)
    if args.write:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_text(path, json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    action = "written" if args.write else "preview"
    human = (f"cq config init — {path}\n"
             + json.dumps(document, indent=2, ensure_ascii=False)
             + f"\n{action}: {'yes' if args.write else 'no — rerun with `--write` to create it'}")
    emit(args.json, {"ok": True, "action": f"init-{action}", "path": posix_path(path),
                     "document": document, "written": args.write}, human)
    return OK


def cmd_check(args) -> int:
    if (refused := _file_only("check", args)) is not None:
        return refused
    root = resolve_root(args.root)
    path = config_path(find_repo_root(root))
    # the user and local layers are each checkout's own: named, never refused
    warnings = layer_warnings(find_repo_root(root))
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    named = {"warnings": warnings} if warnings else {}
    if not os.path.isfile(path):
        return refuse({
            "code": "cq-config-absent", "config": path,
            "message": f"{config_name(path)} does not exist",
            "remedy": "run `cq config init --write` to seed it", **named,
        }, args.json)
    document, info, _refusal = repository_document(root)
    if info.get("duplicateKeys"):
        return refuse({
            "code": "cq-config-duplicate-key", "config": path, "keys": info["duplicateKeys"],
            "message": duplicate_keys_message(config_name(path), info["duplicateKeys"]),
            "remedy": "join the declarations of each key into one", **named,
        }, args.json, [])
    if document is None:
        why = f": {info['unparseable']}" if info["unparseable"] else ""
        return refuse({
            "code": "cq-config-unparseable", "config": path,
            "message": f"{config_name(path)} is not a JSON object{why}",
            "remedy": "fix the file by hand; check reads only a valid object", **named,
        }, args.json)
    declared = denylist_declaration(root)
    if declared and declared["layer"] == "repository":
        return refuse({
            "code": "cq-config-scope-private", "config": path, "key": DENYLIST_KEY,
            "message": f"{DENYLIST_KEY} is a private key and {config_name(path)} is versioned; "
                       "every store write is refused while it is there",
            "remedy": f"run `cq config unset {DENYLIST_KEY} --layer project`, then declare it "
                      "with --layer local", **named}, args.json)
    missing = missing_keys(document, root)
    unknown = unknown_leaves(document)
    human = ("seeded keys missing from the file:\n" + "\n".join(f"  {k}" for k in missing)
             if missing else "every seeded key is declared")
    if unknown:
        human += ("\nkeys nothing reads (a typo yields the default):\n"
                  + "\n".join(f"  {k}" for k in unknown))
    found = bool(missing or unknown)
    emit(args.json, {"ok": not found, "path": posix_path(path), "missing": missing,
                     "unknown": unknown, **named}, human)
    return FINDINGS if found else OK


def _exclude_local(repo: str) -> str | None:
    """Add the local layer to `.git/info/exclude` once; the path written, or None outside git."""
    common = _git(repo, "rev-parse", "--git-common-dir").strip()
    if not common:
        return None
    path = os.path.join(real_git_path(repo, common), "info", "exclude")
    line = "/" + LOCAL_CONFIG_FILE.replace(os.sep, "/")
    try:
        with open(path, encoding="utf-8") as fh:
            current = fh.read()
    except FileNotFoundError:
        current = ""
    if line in current.splitlines():
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(("\n" if current and not current.endswith("\n") else "")
                 + f"# quenching: this checkout's local configuration layer\n{line}\n")
    return path


def _layer_document(path: str) -> tuple[dict | None, str | None, list[str]]:
    """`(document, broken, duplicates)` of the file a writer is about to rewrite."""
    if not os.path.isfile(path):
        return {}, None, []
    try:
        with open(path, encoding="utf-8") as fh:
            document, duplicates = loads_noting_duplicates(fh.read())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, "not UTF-8" if isinstance(exc, UnicodeDecodeError) else str(exc), []
    if not isinstance(document, dict):
        return None, "not a JSON object", []
    return document, None, duplicates


def _parse_value(raw: str):
    """A JSON value when it parses (`6`, `true`, `["a"]`), else the text itself."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def cmd_set(args) -> int:
    """Write one key into one layer, validated against the registry; nothing else moves.

    `args.dry_run` (set by the portal's preview, never by the parser) computes the same payload
    and writes nothing, not even `.git/info/exclude`."""
    unset = args.cmd == "unset"
    dry_run = bool(getattr(args, "dry_run", False))
    spec = REGISTRY.get(args.key)
    if spec is None:
        return refuse({"code": "cq-config-key-unknown", "key": args.key,
                       "message": f"{args.key} is not a configuration key",
                       "remedy": "`cq config schema` lists every key"}, args.json)
    if args.layer == "project" and (refused := _file_only(args.cmd, args)) is not None:
        return refused
    if args.layer == "local" and spec["scope"] == "project":
        return refuse({"code": "cq-config-scope-project", "key": args.key,
                       "message": f"{args.key} is a project key: the team's contract, which the "
                                  "local layer cannot set",
                       "remedy": "write it with --layer project"}, args.json)
    # `unset` stays open: it is how a versioned declaration is removed.
    private = args.layer == "project" and spec["scope"] == "private"
    if private and not unset:
        return refuse({"code": "cq-config-scope-private", "key": args.key,
                       "message": f"{args.key} is a private key: the versioned file would publish "
                                  "where the file it names is",
                       "remedy": "write it with --layer local"}, args.json)
    value = None
    if not unset:
        value, why = validate(args.key, _parse_value(args.value))
        if why:
            return refuse({"code": "cq-config-value-invalid", "key": args.key,
                           "message": why}, args.json)
    repo = find_repo_root(resolve_root(args.root))
    path = local_config_path(repo) if args.layer == "local" else config_path(repo)
    document, broken, duplicates = _layer_document(path)
    if document is None:
        return refuse({"code": "cq-config-unparseable", "config": path,
                       "message": f"{path} is not a JSON object: {broken}",
                       "remedy": "fix the file by hand; set never rewrites a file it cannot read"},
                      args.json)
    if duplicates:
        return refuse({"code": "cq-config-duplicate-key", "config": path, "keys": duplicates,
                       "message": duplicate_keys_message(path, duplicates)
                       + "; rewriting the file would delete the earlier one",
                       "remedy": "join the declarations of each key into one, then run it again"},
                      args.json, [])
    # names the node and never its value, which may be private
    node = blocked_node(document, args.key)
    if node is not None:
        return refuse({"code": "cq-config-path-not-object", "config": path, "node": node,
                       "message": f"{node} in {path} is not an object, so {args.key} cannot be "
                                  f"{'unset' if unset else 'set'} under it; nothing was written",
                       "remedy": f"fix {node} by hand, then run it again"}, args.json)
    if unset:
        changed, previous = unset_leaf(document, args.key)
    else:
        previous = set_leaf(document, args.key, value)
        changed = previous != value
    if private and previous is not None:
        previous = "(private)"      # neither the payload nor the preview repeats the path
    # `args.expect` is set by the portal alone: the value of this layer its preview showed.
    if changed and not dry_run and hasattr(args, "expect") \
            and json.dumps(previous, sort_keys=True) != json.dumps(args.expect, sort_keys=True):
        return refuse({"code": "cq-config-changed", "key": args.key, "previous": previous,
                       "message": f"{args.key} changed after it was read; nothing was written",
                       "remedy": "preview it again"}, args.json)
    excluded = None
    if changed and not dry_run:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
        write_text(path, keep_eol(path, text))
        if args.layer == "local":
            excluded = _exclude_local(repo)
    payload = {"ok": True, "key": args.key, "layer": args.layer, "path": posix_path(path),
               "action": "unset" if unset else "set", "changed": changed,
               "previous": previous, "value": value, "excluded": excluded}
    if dry_run:
        payload["dryRun"] = True
    verb = "removed from" if unset else "set in"
    human = (f"{args.key} {verb} the {args.layer} layer ({path})" if changed
             else f"{args.key}: nothing to change in the {args.layer} layer")
    if excluded:
        human += f"\n{LOCAL_CONFIG_FILE} added to {excluded}"
    emit(args.json, payload, human)
    return OK


def _layer_files(root: str, layers: list[dict]) -> dict[str, str | None]:
    """The file each effective-row `source` names; `default` has none."""
    repo = find_repo_root(root)
    paths = {layer["name"]: layer["path"] for layer in layers}
    return {"default": None, "user": paths.get("user"),
            "repository": paths.get("repository") or posix_path(config_path(repo)),
            "local": posix_path(local_config_path(repo)), "branch": paths.get("branch")}


def schema_payload(root: str, category: str | None = None, prefix: str | None = None,
                   values: bool = False) -> tuple[dict | None, dict | None]:
    """`cq config schema`'s JSON, once: the terminal, the portal and the OpenCode page read it.

    Returns `(payload, None)`, or `(None, refusal)` for an unknown category."""
    payload = {"ok": True, **key_schema()}
    known = {cat["id"] for cat in payload["categories"]}
    if category and category not in known:
        return None, {"code": "cq-config-category-unknown", "category": category,
                      "message": f"{category} is not a configuration category",
                      "remedy": "categories: " + ", ".join(sorted(known))}

    def kept(row: dict) -> bool:
        return ((not category or row["category"] == category)
                and (not prefix or row["key"].startswith(prefix)))

    if prefix and not any(kept(row) for row in payload["keys"]):
        every = [row["key"] for row in payload["keys"]]
        near = difflib.get_close_matches(prefix, every, n=5, cutoff=0.4)
        return None, {"code": "cq-config-key-unknown", "key": prefix,
                      "message": f"no configuration key starts with {prefix}",
                      "remedy": "closest keys: " + ", ".join(near) if near
                      else "top-level namespaces: " + ", ".join(sorted({k.split(".")[0] for k in every}))}

    if category or prefix:
        payload["keys"] = [row for row in payload["keys"] if kept(row)]
        used = {row["category"] for row in payload["keys"]}
        payload["categories"] = [cat for cat in payload["categories"] if cat["id"] in used]
    if values:
        state = effective(root)
        files = _layer_files(root, state["layers"])
        wanted = {row["key"] for row in payload["keys"]}
        filtered = bool(category or prefix)
        payload["values"] = {row["key"]: {"value": row["value"], "source": row["source"],
                                          "path": posix_path(row.get("path"))
                                          or files.get(row["source"])}
                             for row in state["values"] if not filtered or row["key"] in wanted}
        repo = find_repo_root(root)
        payload["layerPaths"] = {"project": posix_path(config_path(repo)),
                                 "local": posix_path(local_config_path(repo))}
    return payload, None


def cmd_schema(args) -> int:
    root = resolve_root(args.root) if args.values else args.root
    payload, refusal = schema_payload(root, args.category, args.key, args.values)
    if refusal:
        return refuse(refusal, args.json)
    lines = []
    for cat in payload["categories"]:
        lines.append(cat["title"]["en"])
        for row in (k for k in payload["keys"] if k["category"] == cat["id"]):
            lock = "" if row["editable"] else "  (read-only)"
            line = (f"  {row['key']:<44} {row['type']:<8} {row['scope']:<8}"
                    f" default={json.dumps(row['default'], ensure_ascii=False)}{lock}")
            if args.values and row["key"] in payload["values"]:
                got = payload["values"][row["key"]]
                line += f"  value={json.dumps(got['value'], ensure_ascii=False)} ← {got['source']}"
                if got["path"]:
                    line += f" ({got['path']})"
            lines.append(line)
    emit(args.json, payload, "\n".join(lines))
    return OK


def build_parser() -> argparse.ArgumentParser:
    p = NoAbbrevParser(prog="cq config", description="the configuration layers: read them, and write one key at a time")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    p.add_argument("--root", help="repository root (default: current directory)")
    sub = p.add_subparsers(dest="cmd")
    sp = sub.add_parser("show", help="print the effective configuration with each value's layer")
    sp.add_argument("--effective", action="store_true",
                    help="every key with its effective value and source layer")
    sp.add_argument("--json", action="store_true", help="machine-readable output")
    hp = sub.add_parser("host", help="print the work host (`shared.workHost`) and its dispatch plan")
    hp.add_argument("--plan", action="store_true",
                    help="print the dispatch steps for the command after `--`; runs nothing")
    hp.add_argument("--json", action="store_true", help="machine-readable output")
    hp.add_argument("command", nargs="*", help="the command to dispatch, after `--`")
    xp = sub.add_parser("export", help="print the repository layer as the envelope a service would hold")
    xp.add_argument("--json", action="store_true", help="machine-readable output")
    ip = sub.add_parser("init", help="seed .agents/quenching.json with every adjustable default")
    ip.add_argument("--write", action="store_true", help="create the file (default: preview)")
    ip.add_argument("--json", action="store_true", help="machine-readable output")
    sc = sub.add_parser("schema", help="every key with its type, default, category, scope and "
                                       "copy (English and pt-BR)")
    sc.add_argument("--values", action="store_true",
                    help="add each key's effective value and the layer that supplied it")
    sc.add_argument("--category", help="only the keys of this category id (`worktrees`, `autonomy`, …)")
    sc.add_argument("--key", help="only the keys starting with this dotted prefix")
    sc.add_argument("--json", action="store_true", help="machine-readable output")
    for verb, text in (("set", "write one key into one layer, validated; nothing else moves"),
                       ("unset", "remove one key from one layer, so the next layer down governs")):
        vp = sub.add_parser(verb, help=text)
        vp.add_argument("key", help="the dotted key, as `cq config schema` names it")
        if verb == "set":
            vp.add_argument("value", help="a JSON value (6, true, [\"a\"]) or plain text")
        vp.add_argument("--layer", choices=("project", "local"), required=True,
                        help="project: .agents/quenching.json (the team's contract); local: "
                             ".agents/quenching.local.json (this checkout, kept out of git)")
        vp.add_argument("--json", action="store_true", help="machine-readable output")
    kp = sub.add_parser("check", help="list the seeded keys the file lacks")
    kp.add_argument("--json", action="store_true", help="machine-readable output")
    return p


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(f"cq config {VERSION}")
        return 0
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_usage(sys.stderr)
        return REFUSAL
    return {"host": cmd_host, "export": cmd_export, "init": cmd_init, "check": cmd_check,
            "schema": cmd_schema, "set": cmd_set, "unset": cmd_set}.get(args.cmd, cmd_show)(args)
