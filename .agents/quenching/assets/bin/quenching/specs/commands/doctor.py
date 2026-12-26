"""`config` and `doctor` — the repository's declared parameters and provider health.

The two verbs that ask about the WORKSPACE rather than about a spec, which is why `config`
never opens a backend and `doctor` opens one only where the configured backend holds a finding
nothing else can ever catch: `azure-boards` for a card a human untagged, `github` for a listing
that came back empty. Every such check is a `warn` at worst — `doctor`'s contract is to reach
the end and report, never to refuse."""
from __future__ import annotations

import json
from quenching.common.config import config_name, repository_document
from quenching.common.output import flag_value, shell_line
from quenching.config.schema import unknown_leaves
from quenching.specs.backends import open_backend
from quenching.specs.backends.azure import open_azure_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.github import (GH_LISTING_SUSPECT_REMEDY, listing_is_suspect,
                                             listing_suspect_message, open_github_backend)
from quenching.specs.commands.output import Emitter, front_fields
from quenching.specs.commands.validate import _finding
from quenching.specs.config import (RESERVED_TYPES, BACKENDS, CONFIG_FILE, CONFIG_KEYS,
                                    LEGACY_CONFIG_FILE,
                                    UNPROVED_BACKENDS, azure_workitemtype_retirement,
                                    load_config)
from quenching.specs.parse import derive_info
from quenching.specs.selective import load_release_calendar
from quenching.specs.iterations import declared_milestones, unread_milestone
from quenching.specs.milestone_scope import load_scope
from quenching.specs.okrs import issues
from quenching.specs import projects
from quenching.specs.elements import valid_id
from quenching.specs.service import spec_service


def _policy_line(policy: dict) -> str:
    return ", ".join(f"{cls} " + ", ".join(f"{k} {v}" for k, v in knobs.items())
                     for cls, knobs in policy.items())


def _iterations_removed(message: str, remedy: str, **extra) -> dict:
    """`sp-iterations-removed` (spec 2613): iterations left quenching, and what remains of them
    is ignored, never refused."""
    return _finding("sp-iterations-removed", "warn", message, remedy=remedy, **extra)


def _milestone_remedy(spec_id: object, ident: str) -> str:
    off = shell_line(["cq", "specs", "milestone", spec_id, *flag_value("--remove", ident)])
    if not valid_id(ident):     # no milestone can be created under it
        return f"`{off}`"
    return f"`{off}`, or create it (`{shell_line(['cq', 'specs', 'milestone-set', ident])}`)"


def _element_command(verb: str, ident: str | None) -> str:
    if not ident:
        return f"cq specs {verb} <id>"
    return shell_line(["cq", "specs", verb, *(["--"] if ident.startswith("-") else []), ident])


def _queue_findings(root: str) -> list[dict]:
    """The unsent writes the next push would refuse, by the push's own judgement (spec 2862)."""
    backend, err = open_backend(root)
    if err or not hasattr(backend, "stuck_queue"):
        return []
    try:
        stuck = backend.stuck_queue()
    except BackendRefusal:      # an unreadable store is said by the checks that read it
        return []
    if not stuck:
        return []
    return [_finding(stuck["code"], "warn", stuck["message"], ids=stuck["ids"],
                     remedy=stuck["remedy"])]


def _service_findings(root: str, cfg: dict) -> list[dict]:
    """The open front against its class-of-service policy (spec 758): expedite past its WIP
    limit, a due already gone, a fixed-date inside its lead, a fixed-date with no due."""
    backend, err = open_backend(root)
    if err:
        return []
    try:
        specs = backend.list_specs("plans")
        batch = backend.read_specs([s["id"] for s in specs])
        reach = load_scope(backend, cfg)
    except BackendRefusal as refusal:
        return [_finding(refusal.err["code"], "warn", refusal.err["message"],
                         remedy="the open front could not be read, so no due date or class "
                                "of service was checked")]
    policy = cfg["classesOfService"]
    findings, expedite, leftover = [], [], []
    for s in specs:
        info = batch.get(str(s["id"])) or derive_info(s, "")
        known = {m["id"] for m in cfg["milestones"]}
        for ident in declared_milestones(info.get("frontmatter") or {}):
            if ident not in known and not unread_milestone(ident, cfg):
                findings.append(_finding(
                    "sp-milestone-unknown", "warn",
                    f"spec {s['id']} is linked to milestone `{ident}`, which does not exist",
                    path=str(s["id"]), spec=s["id"], milestone=ident,
                    remedy=_milestone_remedy(s["id"], ident)))
        if (info.get("frontmatter") or {}).get("iteration") not in (None, ""):
            leftover.append(s["id"])
        service = spec_service(info, cfg, scope=reach)
        sid, cls, due = s["id"], service["classOfService"], service["due"]
        origin = f" (via milestone {service['dueMilestone']})" \
            if service["dueVia"] == "milestone" else ""
        if cls == "expedite":
            expedite.append(sid)
        if service["dueState"] == "late":
            findings.append(_finding("sp-due-late", "warn",
                                     f"spec {sid} ({cls}) is past its due {due}{origin} by "
                                     f"{-service['daysToDue']}d", path=str(sid), due=due,
                                     remedy="deliver it, renegotiate the date (`cq specs due`) "
                                            "or close it"))
        elif cls == "fixed-date" and service["dueState"] == "near":
            findings.append(_finding("sp-due-near", "warn",
                                     f"fixed-date spec {sid} is due {due}{origin}, in "
                                     f"{service['daysToDue']}d — inside the "
                                     f"{policy['fixed-date']['leadDays']}d lead", path=str(sid),
                                     due=due, remedy="pull it now: `cq specs rank` puts it "
                                                     "right after the expedite ones"))
        if cls == "fixed-date" and not due:
            lacks = ("and its due is unknown: a milestone could not be read"
                     if service["dueReason"] == "milestone-unread" else "with no due")
            findings.append(_finding("sp-fixed-date-no-due", "warn",
                                     f"spec {sid} is fixed-date {lacks}", path=str(sid),
                                     remedy=f"`cq specs due {sid} <YYYY-MM-DD>`, or a milestone "
                                            f"with a due"))
    if leftover:
        findings.append(_iterations_removed(
            f"{len(leftover)} open spec(s) still carry `iteration:`, which nothing reads since "
            f"spec 2613: {', '.join(str(i) for i in leftover)}",
            "delete the `iteration:` key from each (`cq specs` ignores it)", specs=leftover))
    limit = policy["expedite"]["wipLimit"]
    if len(expedite) > limit:
        findings.append(_finding("sp-expedite-wip-exceeded", "warn",
                                 f"{len(expedite)} expedite specs are open, over the WIP limit "
                                 f"of {limit}: {', '.join(str(i) for i in expedite)}",
                                 specs=expedite, limit=limit,
                                 remedy="finish or reclassify one (`cq specs service <id> "
                                        "standard`), or raise "
                                        "`specs.classesOfService.expedite.wipLimit`"))
    return findings


def _integration_findings(root: str, cfg: dict) -> list[dict]:
    """`sp-integration-over-age` (spec 2700): each spec past `specs.release.maxAgeDays` on the
    integration branch without `released`. The store is read only when the key is declared."""
    calendar, err = load_release_calendar(root)
    if calendar is None:
        # A config that does not parse is already `sp-config-unparseable`.
        return [] if cfg["unparseable"] else [
            _finding(err["code"], "warn", err["message"], path=CONFIG_FILE,
                     remedy="fix the key: until then no age and no cadence is checked")]
    if calendar["maxAgeDays"] is None:
        return []
    from quenching.specs import forecast as fc
    from quenching.specs.iterations import today
    backend, err = open_backend(root)
    if err:
        return []
    try:
        store = fc.read_store(backend)
    except BackendRefusal as refusal:
        return [_finding(refusal.err["code"], "warn", refusal.err["message"],
                         remedy="the archive could not be read, so no age on the integration "
                                "branch was checked")]
    over = fc.integration_alert({**calendar, "cadence": None}, store["archived"], store,
                                cfg["flow"], today())["overAge"]
    findings = []
    for row in over["specs"]:
        sid = row["id"]
        decided = f", decided `{row['decision']}`" if row["decision"] else ""
        findings.append(_finding(
            "sp-integration-over-age", "warn",
            f"spec {sid} has been on the integration branch for {row['waitDays']}d without "
            f"`released`, over the {over['maxAgeDays']}d of `specs.release.maxAgeDays`{decided}",
            path=str(sid), waitDays=row["waitDays"], decision=row["decision"],
            remedy=f"decide it: `cq specs record {sid} integrationDecision --set "
                   f"decision=include` (the next release), `/quenching-git revert spec:{sid}` "
                   f"(leaves the integration), or `--set decision=defer --set "
                   f"until=<YYYY-MM-DD>`; already in production → stamp `released`"))
    return findings


def _okr_findings(root: str, cfg: dict) -> list[dict]:
    """What is wrong with the objectives (`quenching.specs.okrs`): the configured list, and the
    store's elements where the store holds them."""
    held, unreadable = [], []
    if cfg["backend"] == "git":
        backend, err = open_backend(root)
        if not err:                   # what is left out is said by `read_notice`
            held, unreadable = backend.read_elements("okr")
    return [_finding(issue["code"], "warn", issue["message"], id=issue["id"],
                     remedy=f"`{_element_command('okr-set', issue['id'])}` (git store), or edit "
                            "`specs.okrs` / the file under `specs/artifacts/_okrs/`")
            for issue in issues(cfg.get("okrs"), held, unreadable)]


def _project_findings(root: str, cfg: dict) -> list[dict]:
    """The same for the projects (`quenching.specs.projects`)."""
    held, unreadable = [], []
    if cfg["backend"] == "git":
        backend, err = open_backend(root)
        if not err:
            held, unreadable = backend.read_elements("project")
    return [_finding(issue["code"], "warn", issue["message"], id=issue["id"],
                     remedy=f"`{_element_command('project-set', issue['id'])}` (git store), or edit "
                            "`specs.projects` / the file under `specs/artifacts/_projects/`")
            for issue in projects.issues(cfg.get("projects"), held, unreadable)]


def _step_findings(root: str, cfg: dict) -> list[dict]:
    """The same for the human steps (`quenching.specs.steps`), and the links to nothing."""
    if cfg["backend"] != "git":
        return []
    backend, err = open_backend(root)
    if err:
        return []
    held, unreadable = backend.read_elements("step")
    if not held and not unreadable:
        return []
    from quenching.specs import steps
    try:
        specs = {str(s["id"]) for s in backend.list_specs(None)}
    except BackendRefusal:
        specs = None
    known, lost = backend.read_elements("project")
    named = {p["id"] for p in projects.with_elements(cfg.get("projects"), known)} | set(lost)
    found = steps.issues(held, unreadable, specs, {m["id"] for m in cfg["milestones"]}, named)
    return [_finding(issue["code"], "warn", issue["message"], id=issue["id"],
                     remedy=f"`{_element_command('step-set', issue['id'])}` changes the links or "
                            "closes it, or edit the file under `specs/artifacts/_steps/`")
            for issue in found]


def cmd_config(args, root: str, out: Emitter) -> int:
    """The workspace's declared parameters, as data. Exit 0 even with nothing declared —
    a missing config is the normal case, and `doctor` is where a malformed one is judged."""
    cfg = load_config(root)
    lines = [f"quenching config — {cfg['path']}",
             f"  backend: {cfg['backend']}"
             + (" (default)" if not cfg["present"] else ""),
             "  worktreeSetup: " + (cfg["worktreeSetup"] or "(none declared)"),
             "  sharedPaths: " + (", ".join(cfg["sharedPaths"]) or "(none declared)"),
             "  azureStates: " + (", ".join(f"{p}={s}" for p, s in cfg["azureStates"].items())
                                  if cfg["azureStates"] else "(none declared)"),
             "  hooks: " + (", ".join(f"{event}: {len(entries)}" for event, entries in cfg["hooks"].items())
                            if cfg["hooks"] else "(none declared)"),
             "  profiles: " + (", ".join(cfg["profiles"]["installed"])
                               if cfg["profiles"] else "(none declared)"),
             "  people: " + (", ".join(p["id"] for p in cfg.get("people", []))
                             if cfg.get("people") else "(none declared)"),
             "  teams: " + (", ".join(t["id"] for t in cfg.get("teams", []))
                            if cfg.get("teams") else "(none declared)"),
             "  areas: " + (", ".join(f"{a['id']} ({a.get('team') or 'no team'})"
                                      for a in cfg.get("areas", []))
                            if cfg.get("areas") else "(none declared)"),
             "  milestones: " + (", ".join(m["id"] + (f" (due {m['due']})" if m.get("due") else "")
                                           for m in cfg["milestones"])
                                 if cfg.get("milestones") else "(none declared)"),
             "  classesOfService: " + _policy_line(cfg["classesOfService"]),
             "  flow: " + ", ".join(f"{k} {v}" for k, v in cfg["flow"].items()),
             "  rolePolicy: " + _role_line(cfg["rolePolicy"])]
    if cfg["legacyPath"]:
        lines.append(f"  legacy config still on disk, unread: {cfg['legacyPath']}")
    # `fileDeclared` is the writes' fallback, no part of the answer.
    shown = {k: v for k, v in cfg.items() if k != "fileDeclared"}
    payload = {"ok": True, **front_fields(root), **shown}
    if getattr(args, "fields", None) is not None:
        return _config_fields(args, payload, out)
    out.emit(args.json, payload, "\n".join(lines))
    return 0


# Keys the payload carries only when the repository declares them: asked and absent, they read null.
_DECLARED_ONLY = ("store", "storeRefusal")
# What says the configuration could not be read: a narrow answer carries them unasked, or its
# empty values read as "nothing declared".
_READ_SIGNALS = ("unparseable", "migrationRefusal", "storeRefusal", "configProviderRefusal")


def _config_fields(args, payload: dict, out: Emitter) -> int:
    """`config --fields`: `ok` and each dotted path as its own key, one line of JSON, as `status`,
    then any read signal the whole answer carries."""
    fields = list(dict.fromkeys(f for f in args.fields if f))
    valid = [*payload, *(k for k in _DECLARED_ONLY if k not in payload)]
    unknown = [f for f in fields if f.split(".")[0] not in valid]
    if unknown or not fields:
        return out.emit_err(args.json, {
            "code": "sp-unknown-field", "exit": 2, "fields": valid,
            "message": f"unknown field(s) {', '.join(unknown) or '(none given)'}; the top-level "
                       f"fields are {', '.join(valid)}"})
    row = {"ok": True}
    for path in fields:
        value = payload
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        row[path] = value
    row.update({k: payload[k] for k in _READ_SIGNALS if payload.get(k)})
    print(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    return 0


def _role_line(policy: dict) -> str:
    """`mode M · agents A · action roles, …` — the role policy on one line."""
    actions = ", ".join(f"{a} {'/'.join(r) or '—'}" for a, r in policy["actions"].items())
    return f"mode {policy['mode']} · agents {policy['agents']} · {actions}"


def cmd_doctor(args, root: str, out: Emitter) -> int:
    findings: list[dict] = []
    # Configuration is the only local state this diagnostic owns. The specs front lives in
    # the provider, so there is no local phase tree, root, lock or migration shape to inspect.
    # The real failure mode of a machine-read config is `worktree_setup` written where
    # `worktreeSetup` was expected, followed by silence — the file is valid JSON, the key
    # is simply never looked at, and the setup that was declared never runs. Both findings
    # exist so that silence cannot happen; neither is an error, because a workspace with a
    # malformed config is still a workspace and every other command still works.
    cfg = load_config(root)
    name = config_name(cfg.get("path"))
    if cfg["unparseable"]:
        findings.append(_finding("sp-config-unparseable", "warn",
                                 f"{name} is not valid JSON: {cfg['unparseable']}",
                                 path=CONFIG_FILE,
                                 remedy=f"fix the JSON, or remove {name} — an absent "
                                        f"config declares nothing and is not a finding"))
    for key in cfg["unknownKeys"]:
        findings.append(_finding("sp-config-unknown-key", "warn",
                                 f"{name} declares `{key}`, which nothing reads",
                                 path=CONFIG_FILE, key=key,
                                 remedy=f"the recognised key(s): {', '.join(CONFIG_KEYS)}"))
    document = repository_document(root)[0]
    for key in unknown_leaves(document) if isinstance(document, dict) else []:
        findings.append(_finding("sp-config-unknown-leaf", "warn",
                                 f"{name} declares `{key}`, which nothing reads — "
                                 f"its default applies",
                                 path=CONFIG_FILE, key=key,
                                 remedy="compare it with the keys `cq config schema` lists, "
                                        "or remove it"))
    # The directory of people and teams (`quenching.specs.directory`) and the areas
    # (`quenching.specs.areas`), the milestones (`quenching.specs.iterations`):
    # the read kept what it could and named the rest; every issue is a `warn`, the remedy is an
    # edit of the file.
    for issue in (cfg.get("directoryIssues", []) + cfg.get("areaIssues", [])
                  + cfg.get("planIssues", []) + cfg.get("serviceIssues", [])
                  + cfg.get("flowIssues", []) + cfg.get("roleIssues", [])
                  + cfg.get("typeIssues", [])):
        extra = {k: v for k, v in issue.items() if k not in ("code", "message", "remedy")}
        findings.append(_finding(issue["code"], "warn", issue["message"], path=CONFIG_FILE,
                                 remedy=issue.get("remedy") or
                                 f"fix `specs.{issue['key']}` in the store branch's "
                                 f"quenching.json (or {name})", **extra))
    for key in RESERVED_TYPES:
        if key in cfg.get("workItemTypes", {}):
            findings.append(_finding(
                "sp-type-epic-reserved", "warn",
                f"`workItemTypes` declares `{key}`, which no new spec takes: the level is "
                f"derived from the document (`level: {key}`); a spec already typed `{key}` "
                f"still reads",
                path=CONFIG_FILE, type=key,
                remedy=f"remove `workItemTypes.{key}` once no spec needs its provider name"))
    if cfg.get("iterationsDeclared"):
        findings.append(_iterations_removed(
            f"{name} (or the store branch's quenching.json) declares `specs.iterations`, which "
            f"nothing reads since spec 2613 — iterations (sprints) left quenching; milestones "
            f"and `due` stay", "delete the `iterations` key", path=CONFIG_FILE, key="iterations"))
    if cfg["unknownBackend"]:
        findings.append(_finding("sp-config-unknown-backend", "warn",
                                 f"{name} declares backend `{cfg['unknownBackend']}`, "
                                 f"which is not supported and will be refused — no backend "
                                 f"is in effect",
                                 path=CONFIG_FILE, backend=cfg["unknownBackend"],
                                 remedy=f"the implemented backend(s): {', '.join(BACKENDS)}"))
    # The permanent half of the "warn or stay silent" answer, and the reason it is a finding
    # and not a line on every call: a backend that was never run against a real target is a
    # fact about the CONFIGURATION, unchanged between operations, so it belongs where a
    # human goes to ask what is wrong with this workspace rather than in the output of every
    # command. The write-time line in `announce_unproved` is the other half. A warning on
    # every operation would be noise nobody reads twice; silence would let the untested
    # guesses (AZ_SPEC_TYPE, the state mapping) surface only when they are
    # already wrong in a real project. `doctor` is the middle the Open Decision asked for.
    if cfg["backend"] in UNPROVED_BACKENDS:
        findings.append(_finding("sp-backend-unproved", "warn",
                                 f"{name} declares backend `{cfg['backend']}`, which "
                                 f"ships without ever having been run against a real target "
                                 f"— its writes are unproved",
                                 path=CONFIG_FILE, backend=cfg["backend"],
                                 remedy="verify AZ_SPEC_TYPE matches this "
                                        "project's process template before relying on it, "
                                        "or declare a proven backend: "
                                        f"{', '.join(b for b in BACKENDS if b not in UNPROVED_BACKENDS)}"))
    # The tracker backends keep working, and their removal is a future major. Said here, where
    # a human asks what is wrong with the workspace, rather than on every command.
    if cfg["backend"] in ("github", "azure-boards"):
        # The backend is INFERRED from the remote whenever the config does not declare it — no
        # file, or a file without the `backend` key: the shapes where a project lands on the
        # deprecated store without ever choosing it.
        inferred = not cfg.get("backendDeclared", False)
        origin = " — inferred from the git remote, since no config declares it" if inferred else ""
        remedy = ("run `cq specs migrate --to git` to preview the move, then `--write`, then "
                  "set `backend: git` as it says")
        if inferred:
            remedy = ("run `cq specs migrate --to git` to preview the move, then `--write`; "
                      f"either way, declare `backend: git` in {name} so the store is "
                      "chosen, not inferred")
        findings.append(_finding("sp-backend-deprecated", "warn",
                                 f"backend `{cfg['backend']}`{origin} is deprecated: the spec "
                                 "lives in the tracker item, which costs a request per edit; "
                                 "the `git` store keeps it on branch `quenching` behind a "
                                 "thin card",
                                 path=CONFIG_FILE, backend=cfg["backend"], remedy=remedy))
    # The config moved to `.claude/`, and a repo that upgrades without moving its file is the
    # one shape where every command keeps working while nothing it declared is read — the
    # silence the two findings above exist to prevent, reappearing one directory over. Named
    # here rather than merged in load_config: two configs with no stated winner is worse than
    # one that is plainly stranded.
    if cfg["legacyPath"]:
        findings.append(_finding("sp-config-legacy-location", "warn",
                                 f"`/.specs/{LEGACY_CONFIG_FILE}` is still on disk and is no "
                                 f"longer read — the plugin's config is {name}",
                                 path=f".specs/{LEGACY_CONFIG_FILE}",
                                 remedy=f"move its keys into {name} and delete it; "
                                        f"whatever it declares is doing nothing today"))

    # A slot is reused, so `acquire` runs the setup again over a tree that already holds what
    # the last run installed. A setup that assumes a fresh tree breaks on the second acquire;
    # the target says once that it does not, and the warning stops.
    if cfg.get("worktreeSetup"):
        from quenching.git.slots import setup_idempotent
        from quenching.specs.config import find_repo_root

        if not setup_idempotent(find_repo_root(root) or root):
            findings.append(_finding(
                "sp-config-setup-idempotence", "warn",
                f"{name} declares `worktreeSetup`, which `cq git worktree acquire` runs "
                "on every acquire of a reused slot — it must be idempotent",
                path=CONFIG_FILE, command=cfg["worktreeSetup"],
                remedy="make the setup safe to run over a slot that already holds its "
                       "dependencies, then declare `shared.worktreeSlots.setupIdempotent: true`"))

    # The provider checks below reach the network — every other finding above is local by
    # construction. Justified because it is the only place that can ever catch it: a card a
    # human untagged is invisible to every OTHER command, which all read through the
    # tag-scoped listing. Runs only when `azure-boards` is actually configured, so a
    # repository without that provider never pays for it.
    if cfg["backend"] == "azure-boards":
        retirement = azure_workitemtype_retirement(cfg, None)
        if retirement:
            findings.append(_finding(retirement["code"], retirement["severity"],
                                     retirement["message"], path=CONFIG_FILE,
                                     remedy="migrate the type into a `workItemTypes` entry"))
        az, az_err = open_azure_backend(root)
        if not az_err:
            for row in az.marker_without_discovery_tag():
                findings.append(_finding("sp-az-marker-untagged", "warn",
                                         f"work item {row['id']} "
                                         f"carries the quenching-spec marker but not the "
                                         f"discovery tag '{az.discovery_tag}' — invisible to "
                                         f"every command's tag-scoped listing",
                                         path=str(row["id"]),
                                         remedy=f"re-apply the '{az.discovery_tag}' tag on "
                                                f"the board; until then this spec exists "
                                                f"only there"))
            # The three per-spec findings §2.13 adds — cost is the tag-scoped listing (the
            # specs this repository actually has), not the whole area the sweep above pays.
            for row in az.board_findings():
                if row["kind"] == "column":
                    findings.append(_finding("sp-az-column-drift", "warn",
                                             f"work item {row['id']} "
                                             f"is in column '{row['actual']}', not "
                                             f"'{row['expected']}' — the next write brings "
                                             f"it back",
                                             path=str(row["id"]),
                                             remedy="the board is the projection; move the "
                                                    "spec through its stage/records instead "
                                                    "of the card, or declare a different "
                                                    "azureColumns mapping"))
                elif row["kind"] == "tag":
                    findings.append(_finding("sp-az-tag-uncatalogued", "warn",
                                             f"work item {row['id']} "
                                             f"carries tag '{row['tag']}', which is not in "
                                             f"the declared `tagCatalog`",
                                             path=str(row["id"]),
                                             tag=row["tag"],
                                             remedy="add the tag to `tagCatalog` in "
                                                    f"{name}, or remove it from the "
                                                    f"work item"))
                elif row["kind"] == "dates":
                    findings.append(_finding("sp-az-dates-missing", "warn",
                                             f"work item {row['id']} "
                                             f"is past the captured stage with no `start`/"
                                             f"`target` — the team's own rule expects both "
                                             f"from Entendimento Técnico on",
                                             path=str(row["id"]),
                                             remedy="record `start`/`target` on the spec"))
    # The `github` counterpart of the network check above, and the same justification: a
    # listing that comes back empty is invisible to every OTHER command, which all read
    # through it and report the resulting nothing as the front's real state. This is where a
    # human already goes to ask what is wrong with the workspace, so it is where the standing
    # half of the answer belongs — the `stderr` line at the moment of the read is the other.
    #
    # NEITHER BRANCH REFUSES, which is the point: `doctor` has to reach the end. The exit-2
    # the same evidence produces at the read choke point becomes a `warn` here, quoting the
    # refusal's own message and remedy rather than composing a second wording for them.
    if cfg["backend"] == "github":
        gh, gh_err = open_github_backend(root)
        if not gh_err:
            try:
                rows = gh.list_specs()
            except BackendRefusal as refusal:
                # Every way the listing can fail lands here, not only the empty one — a 503
                # mid-diagnostic must not abort the diagnostic either. Only some refusals
                # carry a `remedy` of their own; the rest get the one true thing that can be
                # said, which is that nothing was read.
                findings.append(_finding(
                    refusal.err["code"], "warn", refusal.err["message"],
                    remedy=refusal.err.get("remedy")
                    or "the specs front could not be read, so nothing about it was measured"))
            else:
                if listing_is_suspect(len(rows), gh.open_issues):
                    findings.append(_finding("sp-gh-listing-suspect", "warn",
                                             listing_suspect_message(gh.repo, gh.open_issues),
                                             openIssues=gh.open_issues,
                                             remedy=GH_LISTING_SUSPECT_REMEDY))
    findings.extend(_queue_findings(root))
    findings.extend(_service_findings(root, cfg))
    findings.extend(_integration_findings(root, cfg))
    findings.extend(_okr_findings(root, cfg))
    findings.extend(_project_findings(root, cfg))
    findings.extend(_step_findings(root, cfg))
    return _emit_doctor(args, root, findings)


def _emit_doctor(args, root: str, findings: list[dict]) -> int:
    errors = [f for f in findings if f["severity"] == "error"]
    if args.json:
        print(json.dumps({"ok": not errors, **front_fields(root), "findings": findings},
                         indent=2, ensure_ascii=False))
    else:
        print(f"specs doctor — {root} ({len(errors)} error(s), "
              f"{len(findings) - len(errors)} warning(s))")
        for f in findings:
            print(f"  [{f['severity']:<5}] {f['message']}  ({f['code']})")
            print(f"          remedy: {f['remedy']}")
        if not findings:
            print("  OK — workspace conforms.")
    return 1 if errors else 0
