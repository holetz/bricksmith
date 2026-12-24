"""Build the delivery front's static workflow inventory."""
from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from pathlib import Path

from quenching.common.azure_yaml import (UNKNOWN, classify, find_pipelines, is_dynamic, line_templates,
                                         local_ref, templates_by_expression)
from quenching.delivery.model import DeliveryInventory, Job, Workflow
from quenching.delivery.probe import probe_delivery, workflow_artifacts


_TOP_LEVEL = re.compile(r"^[\"']?([A-Za-z_][A-Za-z0-9_.-]*)[\"']?:(?:\s*(.*?))?\s*$")
_RUSTUP_SETUP = re.compile(r"(?:^|&&|\|\||;|\n)\s*rustup\s+(?:toolchain\s+install|default|show\s+active-toolchain)\b")
_MAPPING = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_.-]*):(?:\s*(.*?))?\s*$")
_LIST = re.compile(r"^\s*-\s*([^\s#]+)")
_AZURE_JOB = re.compile(r"^\s*-\s*(?:job|deployment|phase):\s*([^\s#]+)")
_AZURE_NAME = re.compile(r"""(?:^\s*-\s+|[{,]\s*)["']?(?:stage|job|deployment|phase)["']?\s*:[ \t]*"""
                         r"""((?:\$\{\{.*?\}\}|[^\n,}])*)""", re.M)
_AZURE_DEPLOYMENT = re.compile(r"^\s*-\s*deployment:")
_AZURE_CHECKOUT = re.compile(r"""(?:^\s*-\s*(?:\{\s*)?|[\[,]\s*\{\s*)["']?checkout["']?\s*:[ \t]*"""
                             r"""((?:\$\{\{.*?\}\}|[^,}\]])*)""")
_AZURE_STAGE = re.compile(r"^\s*-\s*stage:\s*([^\s#]+)")
_AZURE_RUNTIME_TASKS = {
    "UsePythonVersion": "python",
    "UseDotNet": "dotnet",
    "NodeTool": "node",
}


def _read(path: Path) -> tuple[str | None, str | None]:
    try:
        return path.read_text(encoding="utf-8"), None
    except FileNotFoundError:
        return None, "missing"
    except (OSError, UnicodeDecodeError):
        return None, "unreadable"


def _strip_comment(value: str) -> str:
    return value.split(" #", 1)[0].strip()


def _block(lines: list[str], heading: str) -> list[str]:
    start = next((index for index, line in enumerate(lines)
                  if _TOP_LEVEL.match(line) and _TOP_LEVEL.match(line).group(1) == heading), None)
    if start is None:
        return []
    end = next((index for index in range(start + 1, len(lines))
                if _TOP_LEVEL.match(lines[index])), len(lines))
    return lines[start:end]


def _mapping_children(block: list[str]) -> list[tuple[int, str]]:
    mappings = [(index, len(line) - len(line.lstrip()), match.group(1))
                for index, line in enumerate(block[1:], 1)
                if (match := _MAPPING.match(line))]
    indent = min((width for _, width, _ in mappings), default=0)
    return [(index, name) for index, width, name in mappings if width == indent]


def _mapping_names(lines: list[str], heading: str) -> tuple[str, ...]:
    return tuple(sorted(name for _, name in _mapping_children(_block(lines, heading))))


def _list_values(lines: list[str], heading: str) -> tuple[str, ...]:
    block = _block(lines, heading)
    return tuple(sorted({_strip_comment(match.group(1)) for line in block[1:]
                         if (match := _LIST.match(line))}))


def _job_blocks(lines: list[str]) -> list[tuple[str, list[str]]]:
    block = _block(lines, "jobs")
    starts = _mapping_children(block)
    result: list[tuple[str, list[str]]] = []
    for position, (start, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(block)
        result.append((name, block[start:end]))
    return result


def _azure_job_blocks(lines: list[str]) -> list[tuple[str, list[str]]]:
    block = _block(lines, "jobs") or _block(lines, "phases")
    starts = [(index, _strip_comment(match.group(1)).strip(" '\""))
              for index, line in enumerate(block[1:], 1)
              if (match := _AZURE_JOB.match(line))]
    result: list[tuple[str, list[str]]] = []
    for position, (start, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(block)
        result.append((name, block[start:end]))
    return result


def _azure_stage_job_blocks(lines: list[str]) -> list[tuple[str, list[str]]]:
    block = _block(lines, "stages")
    stage_starts = [(index, len(line) - len(line.lstrip()),
                     _strip_comment(match.group(1)).strip(" '\""))
                    for index, line in enumerate(block)
                    if (match := _AZURE_STAGE.match(line))]
    stage_data: list[tuple[str, list[str], list[tuple[str, list[str]]]]] = []
    for position, (start, stage_indent, stage_name) in enumerate(stage_starts):
        end = stage_starts[position + 1][0] if position + 1 < len(stage_starts) else len(block)
        stage_lines = block[start:end]
        job_starts = [(index, _strip_comment(match.group(1)).strip(" '\""))
                      for index, line in enumerate(stage_lines[1:], 1)
                      if (match := _AZURE_JOB.match(line))
                      and len(line) - len(line.lstrip()) > stage_indent]
        jobs: list[tuple[str, list[str]]] = []
        for job_position, (job_start, job_name) in enumerate(job_starts):
            job_end = (job_starts[job_position + 1][0]
                       if job_position + 1 < len(job_starts) else len(stage_lines))
            jobs.append((job_name, stage_lines[job_start:job_end]))
        stage_data.append((stage_name, stage_lines, jobs))

    jobs_by_stage = {name: tuple(job_name for job_name, _ in jobs)
                     for name, _, jobs in stage_data}
    result: list[tuple[str, list[str]]] = []
    for _, stage_lines, jobs in stage_data:
        dependencies = _values_after(stage_lines, "dependsOn")
        needs: list[str] = []
        for dependency in dependencies:
            needs.extend(jobs_by_stage.get(dependency, (dependency,)))
        for job_name, job_lines in jobs:
            result.append((job_name, job_lines +
                           [f"  needs: [{', '.join(sorted(set(needs)))}]"]
                           if needs else job_lines))
    return result


def _azure_templates(lines: list[str],
                     under: tuple[str, ...] = ("stages", "jobs", "phases", "extends")) -> list[str]:
    """The `template:` entries listed under one of the `under` keys, through any `${{ if }}:` between
    them: by default the ones that stand for stages or jobs of this file."""
    found: list[str] = []
    for index, line in enumerate(lines):
        if not (values := line_templates(line)):
            continue
        if re.match(rf"^\s*(?:-\s+)?(?:{'|'.join(under)})\s*:\s*[\[{{]", line):
            found += values
            continue
        match = re.match(r"^(\s*)(-\s+)?(?:\{|[\"']?template\b)", line)
        if not match:
            continue
        width, item = len(match.group(1)), bool(match.group(2))
        for above in reversed(lines[:index]):
            parent = re.match(r"^(\s*)(-\s+)?(\$\{\{.*\}\}|[A-Za-z]+):\s*(?:#.*)?$", above)
            if not parent or len(parent.group(1)) > width or (
                    len(parent.group(1)) == width and (parent.group(2) or not item)):
                continue
            if parent.group(3).startswith("${{"):
                width, item = len(parent.group(1)), bool(parent.group(2))
                continue
            if parent.group(3) in under:
                found += values
            break
    return found


def _azure_included(root: Path, relative: str, lines: list[str]) -> tuple[list[str], set[str], list[str]]:
    """What the stage and job templates of a pipeline bring, read transitively: the entries of the
    pipeline that bring jobs or could not be read, the stage and job names they declare, and the
    templates that could not be read (another repository's, an expression, a file that is not there,
    or one whose names are not plain text)."""
    entries: list[str] = []
    names: set[str] = set()
    unread: list[str] = []
    seen: set[str] = set()

    def visit(path: str, value: str) -> bool:
        """Whether the template brings jobs, or may."""
        ref = None if is_dynamic(value) else local_ref(path, value)
        text = _read(root / ref)[0] if ref else None
        if text is None:
            unread.append(value)
            return True
        if ref in seen:
            return True
        seen.add(ref)
        body = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
        declared = [_strip_comment(name).strip(" '\"") for name in _AZURE_NAME.findall("\n".join(body))]
        names.update(name for name in declared if name and "${{" not in name)
        nested = [visit(ref, inner) for inner in _azure_templates(body)]
        if any("${{" in name for name in declared) or not declared and classify(text) == UNKNOWN and not nested:
            unread.append(value)
            return True
        return bool(declared) or any(nested) or bool(_block(body, "steps"))

    for value in dict.fromkeys(_azure_templates(lines)):
        if visit(relative, value):
            entries.append(value)
    return entries, names, sorted(set(unread))


def _azure_runtime_values(lines: list[str]) -> list[str]:
    runtimes: list[str] = []
    language: str | None = None
    for line in lines:
        task = re.search(r"\btask:\s*([A-Za-z]+)@", line)
        if task:
            language = _AZURE_RUNTIME_TASKS.get(task.group(1))
            continue
        if re.match(r"^\s*-\s*", line):
            language = None
        if language:
            version = re.search(r"\bversionSpec:\s*(.*?)\s*$", line)
            if version:
                value = _strip_comment(version.group(1)).strip(" '\"")
                if value:
                    runtimes.append(f"{language}:{value}")
    return runtimes


def _azure_checkouts(root: Path, relative: str, lines: list[str], seen: set[str]) -> tuple[list[str], bool]:
    """What each `checkout:` step of a job names, the steps templates it includes counted, and whether
    one of those templates could not be read."""
    found: list[str] = []
    unread = False
    code = [_strip_comment(line) for line in lines if not line.lstrip().startswith("#")]
    for index, line in enumerate(code):
        if not (match := _AZURE_CHECKOUT.search(line)):
            continue
        value = match.group(1).strip()
        if not value or value[0] in "|>":           # the value is on the next line
            value = next((later.strip() for later in code[index + 1:] if later.strip()), "")
        found.append(value.strip("'\"").lower())
    for value in _azure_templates(lines, ("steps",)):
        ref = None if is_dynamic(value) else local_ref(relative, value)
        if ref in seen:
            continue
        text = _read(root / ref)[0] if ref else None
        if text is None:
            unread = True
            continue
        seen.add(ref)
        nested, missed = _azure_checkouts(root, ref, text.splitlines(), seen)
        found += nested
        unread = unread or missed
    return found, unread


def _azure_has_source(root: Path, relative: str, lines: list[str]) -> bool | None:
    """Azure's default: a job with no `checkout` step checks out `self`, a deployment job does not
    (learn.microsoft.com/azure/devops/pipelines/yaml-schema/steps-checkout). `None` when what is read
    cannot say: a checkout named by an expression, or an ordinary job with a steps template unread."""
    checkouts, unread = _azure_checkouts(root, relative, lines, set())
    if "self" in checkouts:
        return True
    if any(not re.fullmatch(r"[\w.\-]+", value) for value in checkouts):
        return None
    deployment = bool(lines and _AZURE_DEPLOYMENT.match(lines[0]))
    if unread and "none" not in checkouts and not deployment:
        return None
    return not checkouts and not deployment


def _provider_job_blocks(lines: list[str], kind: str) -> list[tuple[str, list[str]]]:
    github_jobs = _job_blocks(lines)
    if kind == "azure-pipelines":
        stage_jobs = _azure_stage_job_blocks(lines)
        if stage_jobs:
            return stage_jobs
        azure_jobs = _azure_job_blocks(lines)
        if azure_jobs:
            return azure_jobs
        steps = _block(lines, "steps")
        return [("default", steps)] if steps else []
    if kind != "gitlab-ci" or github_jobs:
        return github_jobs
    reserved = {"stages", "workflow", "variables", "default", "image", "include",
                "services", "before_script", "after_script", "cache"}
    starts = [(index, match.group(1)) for index, line in enumerate(lines)
              if (match := _TOP_LEVEL.match(line)) and match.group(1) not in reserved]
    result: list[tuple[str, list[str]]] = []
    for position, (start, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        block = lines[start:end]
        if any(re.match(r"^\s+(?:script|stage|rules|needs):", line) for line in block[1:]):
            result.append((name, block))
    return result


def _key_value(line: str, key: str) -> tuple[int, str] | None:
    match = re.match(rf"^(\s*){re.escape(key)}:\s*(.*?)\s*$", line)
    return (len(match.group(1)), _strip_comment(match.group(2))) if match else None


def _inline_values(value: str) -> tuple[str, ...]:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        return tuple(item.strip(" '\"") for item in value[1:-1].split(",") if item.strip())
    return (value.strip(" '\""),) if value else ()


def _values_after(lines: list[str], key: str) -> tuple[str, ...]:
    for index, line in enumerate(lines):
        found = _key_value(line, key)
        if found is None:
            continue
        indent, inline = found
        values = list(_inline_values(inline))
        for child in lines[index + 1:]:
            child_indent = len(child) - len(child.lstrip())
            if child.strip() and child_indent <= indent:
                break
            if (match := _LIST.match(child)):
                values.append(_strip_comment(match.group(1)))
            elif (match := _MAPPING.match(child)):
                values.append(match.group(1))
        return tuple(sorted(set(values)))
    return ()


def _permission_grants(lines: list[str]) -> tuple[str, ...]:
    """Return the first `permissions` block as `scope:level` pairs, or its inline value."""
    for index, line in enumerate(lines):
        found = _key_value(line, "permissions")
        if found is None:
            continue
        indent, inline = found
        if inline:
            return (inline.strip(" '\""),)
        grants: list[str] = []
        for child in lines[index + 1:]:
            child_indent = len(child) - len(child.lstrip())
            if child.strip() and child_indent <= indent:
                break
            if (match := _MAPPING.match(child)):
                level = _strip_comment(match.group(2) or "").strip(" '\"")
                grants.append(f"{match.group(1)}:{level}")
        return tuple(sorted(set(grants)))
    return ()


def _download_dirs(lines: list[str]) -> tuple[str, ...]:
    """The ``path:`` of each ``actions/download-artifact`` step, without ``./`` or a trailing ``/``."""
    found: list[str] = []
    for index, line in enumerate(lines):
        if not re.search(r"\buses:\s*actions/download-artifact@", line):
            continue
        base = len(line) - len(line.lstrip())
        for later in lines[index + 1:]:
            if later.strip().startswith("- ") and len(later) - len(later.lstrip()) <= base:
                break
            if (match := re.match(r"^\s*path:\s*(.+?)\s*$", later)):
                value = _strip_comment(match.group(1)).strip(" '\"").removeprefix("./").rstrip("/")
                if value and "${{" not in value and not value.startswith(("/", "..", ".")):
                    found.append(value)
                break
    return tuple(sorted(set(found)))


def _unquote_scalar(value: str) -> str:
    """The command a quoted inline YAML scalar holds; the shell never sees the scalar's own quotes.

    Only a value that opens and closes with the same quote is a quoted scalar, and only when no bare
    quote of that kind sits inside it; anything else (a plain scalar with shell quotes) is untouched.
    """
    if len(value) < 2 or value[0] != value[-1] or value[0] not in "'\"":
        return value
    inner = value[1:-1]
    if value[0] == "'":
        return inner.replace("''", "'") if "'" not in inner.replace("''", "") else value
    if re.search(r'(?<!\\)(?:\\\\)*"', inner):
        return value
    try:
        loaded = json.loads(value)
    except ValueError:
        return inner.replace('\\"', '"')
    return loaded if isinstance(loaded, str) else value


def _job(lines: list[str], name: str, kind: str) -> Job:
    actions = tuple(sorted(set(match.group(1) for line in lines
                                if (match := re.search(r"\buses:\s*([^\s#]+)", line)))))
    commands: list[str] = []
    script_indent: int | None = None
    scalar_indent: int | None = None
    keys = "run|script|bash|pwsh" if kind == "azure-pipelines" else "run|script"
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if scalar_indent is not None:
            if not line.strip():
                continue
            if indent > scalar_indent:
                if command := _strip_comment(line):
                    commands.append(command)
                continue
            scalar_indent = None
        command_key = re.match(rf"^(\s*)(-\s*)?(?:{keys}):\s*(.*?)\s*$", line)
        if command_key:
            key_indent = len(command_key.group(1)) + len(command_key.group(2) or "")
            value = _strip_comment(command_key.group(3))
            script_indent = None
            if re.fullmatch(r"[|>](?:[1-9][+-]?|[+-][1-9]?)?", value):
                scalar_indent = key_indent
            elif value:
                commands.append(_unquote_scalar(value))
            elif re.match(r"^\s*script:", line):
                script_indent = key_indent
            continue
        if script_indent is not None:
            if line.strip() and indent <= script_indent:
                script_indent = None
            elif (command := re.match(r"^\s*-\s+(.+?)\s*$", line)):
                commands.append(_strip_comment(command.group(1)))
    runtimes: list[str] = []
    for line in lines:
        match = re.search(r"\b(python|node|ruby|java|go|rust)[-_]version:\s*(.*?)\s*$",
                          line, re.IGNORECASE)
        if match:
            language = match.group(1).lower()
            value = _strip_comment(match.group(2)).strip()
            if value.startswith("["):
                # A flow list is a matrix axis: every element is one deliberate cell.
                for item in value.strip("[]").split(","):
                    if item.strip(" '\""):
                        runtimes.append(f"{language}:matrix:{item.strip(' ' + chr(39) + chr(34))}")
            elif "${{" not in value and value:
                runtimes.append(f"{language}:{value.strip(chr(39) + chr(34) + ' ')}")
        image = re.search(r"\bimage:\s*(?:[^/\s]+/)?(python|node|ruby|java|go|rust):([^\s#]+)",
                          line, re.IGNORECASE)
        if image:
            runtimes.append(image.group(1).lower() + ":" + image.group(2).strip(" '\""))
    if kind == "azure-pipelines":
        runtimes.extend(_azure_runtime_values(lines))
    environment = next((found.group(1).strip(" '\"") for line in lines
                        if (found := re.match(r"^\s*environment:\s*(.+?)\s*$", line))), None)
    stage = next((found.group(1).strip(" '\"") for line in lines
                  if (found := re.match(r"^\s*stage:\s*(.+?)\s*$", line))), None)
    needs = _values_after(lines, "needs")
    if kind == "azure-pipelines":
        needs = tuple(sorted(set(needs) | set(_values_after(lines, "dependsOn"))))
    permissions = _values_after(lines, "permissions")
    permission_grants = _permission_grants(lines)
    release = bool(re.search(r"(?i)(release|publish|deploy)", name)
                   or any(re.search(r"(?i)(gh\s+release|npm\s+publish|twine\s+upload|docker\s+push|publish)", value)
                          for value in commands)
                   or any(re.search(r"(?i)(release|publish|deploy)", action) for action in actions))
    job_conditions = lines[1:] if lines and not lines[0].startswith("steps:") else []
    property_indent = min((len(line) - len(line.lstrip()) for line in job_conditions
                           if _MAPPING.match(line)), default=None)
    active = not any(
        found[0] == property_indent
        and re.fullmatch(r"(?:\$\{\{\s*)?(?:false|never)(?:\s*\}\})?",
                         found[1], re.IGNORECASE)
        for line in job_conditions if (found := _key_value(line, "if")) is not None
    )
    return Job(
        name=name,
        needs=needs,
        commands=tuple(commands),
        downloads=_download_dirs(lines),
        actions=actions,
        checkout=any(action.startswith("actions/checkout@") for action in actions)
        or kind == "gitlab-ci",
        setup=any(re.match(r"^(?:[^/@]+/)?setup-", action) for action in actions)
        or any(_RUSTUP_SETUP.search(command) for command in commands)
        or kind == "gitlab-ci" and any(re.match(r"^\s*(?:image|before_script):", line)
                                        for line in lines)
        or kind == "azure-pipelines" and any(
            re.search(r"\btask:\s*(?:UsePythonVersion|UseDotNet|NodeTool)@", line) for line in lines)
        or kind in {"azure-pipelines", "github-actions"} and any(
            re.match(r"^\s*container:", line) for line in lines),
        runtimes=tuple(sorted(set(runtimes))),
        stage=stage,
        release=release,
        environment=environment,
        permissions=permissions,
        permission_grants=permission_grants,
        active=active,
    )


def _trigger_names(lines: list[str], kind: str) -> list[str]:
    block = _block(lines, "on") or _block(lines, "trigger")
    if not block and kind == "gitlab-ci":
        block = _block(lines, "workflow") or _block(lines, "rules")
    if not block:
        return []
    first = _TOP_LEVEL.match(block[0])
    inline = _strip_comment(first.group(2) or "") if first else ""
    if inline and inline not in {"{}", "null"}:
        if inline.startswith("[") and inline.endswith("]"):
            return [item.strip(" '\"") for item in inline[1:-1].split(",") if item.strip()]
        return [inline.strip(" '\"")]
    names = [name for _, name in _mapping_children(block)]
    if not names and kind != "gitlab-ci":
        names = [_strip_comment(match.group(1)).strip("'\"") for line in block[1:]
                 if (match := _LIST.match(line))]
    return names


def _azure_extra_triggers(lines: list[str]) -> list[str]:
    names = []
    pr = _block(lines, "pr")
    if pr:
        first = _TOP_LEVEL.match(pr[0])
        inline = _strip_comment(first.group(2) or "") if first else ""
        body = [line for line in pr[1:] if _strip_comment(line)]
        items = [_strip_comment(m.group(1)).strip("'\"") for line in body
                 if (m := _LIST.match(line))]
        if inline:
            if inline.lower() != "none" and inline not in {"{}", "null"}:
                names.append("pr")
        elif body and not (items and all(item.lower() == "none" for item in items)
                           and len(items) == len(body)):
            names.append("pr")
    if _block(lines, "schedules"):
        names.append("schedules")
    return names


def _triggers(lines: list[str], kind: str) -> tuple[str, ...]:
    names = _trigger_names(lines, kind)
    # An absent trigger key is the platform's default: run on every push.
    if (kind == "azure-pipelines" and not _block(lines, "trigger")
            or kind == "gitlab-ci" and not (_block(lines, "workflow") or _block(lines, "rules"))):
        names.append("push")
    if kind == "azure-pipelines":
        names += _azure_extra_triggers(lines)
    return tuple(sorted(set(name for name in names if name.lower() != "none")))


def _workflow(root: Path, relative: str, provider: str, kind: str) -> Workflow:
    text, error = _read(root / relative)
    if error:
        return Workflow(relative, provider, kind, error)
    assert text is not None
    lines = text.splitlines()
    job_blocks = _provider_job_blocks(lines, kind)
    templates, included, unread = (_azure_included(root, relative, lines)
                                   if kind == "azure-pipelines" else ([], set(), []))
    details = tuple(_job(block, name, kind) for name, block in job_blocks)
    if kind == "azure-pipelines":
        sources = [_azure_has_source(root, relative, block) for _name, block in job_blocks]
        details = tuple(replace(job, checkout=source is True, checkout_unknown=source is None)
                        for job, source in zip(details, sources))
    jobs = tuple(sorted([name for name, _ in job_blocks] + [f"template:{ref}" for ref in templates]))
    return Workflow(
        relative,
        provider,
        kind,
        "ok",
        triggers=_triggers(lines, kind),
        jobs=jobs,
        stages=_list_values(lines, "stages"),
        job_details=details,
        permissions=_values_after(lines, "permissions"),
        permission_grants=_permission_grants(lines),
        included=tuple(sorted(included)),
        unread_templates=tuple(unread),
    )


def build_inventory(root: str) -> tuple[DeliveryInventory | None, dict]:
    """Return one inventory for an applicable target, or its refusal payload."""
    repo_root = Path(os.path.abspath(root))
    applicability = probe_delivery(str(repo_root))
    if applicability.state == "refused":
        return None, applicability.config_error
    if applicability.state != "applicable":
        return None, {}
    workflows = tuple(_workflow(repo_root, relative, provider, kind)
                      for relative, provider, kind in workflow_artifacts(repo_root))
    maybe = templates_by_expression(repo_root, find_pipelines(repo_root))
    workflows = tuple(replace(workflow, maybe_template_of=tuple(maybe.get(workflow.path, ())))
                      if workflow.kind == "azure-pipelines" else workflow for workflow in workflows)
    unreadable = next((workflow for workflow in workflows if workflow.parse != "ok"), None)
    if unreadable:
        return None, {
            "code": "delivery-workflow-unreadable",
            "exit": 2,
            "path": unreadable.path,
            "message": f"workflow `{unreadable.path}` could not be read",
        }
    return DeliveryInventory(str(repo_root), applicability, workflows), {}
