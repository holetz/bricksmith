"""Rehearse a release without publishing: version, changelog, build, clean install and scans.

Usage: ``python scripts/release.py rehearse <version> [--json] [--keep]``. The rehearsal copies the tracked tree
(``git archive HEAD``) to a temporary directory, applies the release edits there, runs every release step in order and
prints one line per step: passed, failed, or skipped with the reason. It writes nothing in the working tree, creates no
tag and publishes nothing. Exit codes: 0 no step failed (skips are listed), 4 a step failed, 2 an unusable version.
"""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from bootstrap import ROOT

PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"
EXIT_FAILED = 4
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
VERSION_LINE_RE = re.compile(r'^version = "([^"]*)"$', re.MULTILINE)
PRIVATE_CLASSIFIER_RE = re.compile(r'^[ \t]*"Private :: Do Not Upload",?[ \t]*\n', re.MULTILINE)
PIN_RE = re.compile(r"bricksmith(?:\[[^\]]*\])?==([0-9][^\"'\s,]*)")
TEMPLATE_PIN = "template/project/pyproject.toml.jinja"
FRAGMENTS_RE = re.compile(r"(\d+) fragment\(s\)")
TAIL_LINES = 15
DEFAULT_DENYLIST = Path.home() / ".config" / "bricksmith" / "denylist.txt"

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


@dataclass
class StepResult:
    """The outcome of one step: its state, one line of detail and what a failure printed last."""

    name: str
    state: str
    detail: str = ""
    seconds: float = 0.0
    output_tail: list[str] = field(default_factory=list)


@dataclass
class Report:
    """The readiness report of one rehearsal."""

    version: str
    commit: str
    date: str
    denylist: str
    steps: list[StepResult]

    @property
    def exit_code(self) -> int:
        """Return 0 when no step failed (skips are allowed) and 4 otherwise."""
        return EXIT_FAILED if any(s.state == FAILED for s in self.steps) else 0


@dataclass
class Tools:
    """The seams the steps reach the machine through, replaced by fakes in tests."""

    runner: Runner
    which: Callable[[str], str | None] = shutil.which
    denylist: Path | None = None
    history: Callable[[Path], tuple[str, str]] | None = None


def run_command(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run a command in ``cwd`` and capture its output."""
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)


def parse_version(text: str) -> tuple[int, int, int]:
    """Return the ``MAJOR.MINOR.PATCH`` triple, or raise ``ValueError`` for any other shape."""
    match = VERSION_RE.match(text)
    if match is None:
        msg = f"version {text!r} is not MAJOR.MINOR.PATCH"
        raise ValueError(msg)
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def apply_version(pyproject: str, version: str) -> str:
    """Set ``version`` and drop the ``Private :: Do Not Upload`` classifier; refuse a version not above the current."""
    target = parse_version(version)
    match = VERSION_LINE_RE.search(pyproject)
    if match is None:
        msg = 'pyproject.toml has no `version = "..."` line'
        raise ValueError(msg)
    current = parse_version(match.group(1))
    if target <= current:
        msg = f"version {version} is not greater than the current {match.group(1)}"
        raise ValueError(msg)
    edited = VERSION_LINE_RE.sub(f'version = "{version}"', pyproject, count=1)
    return PRIVATE_CLASSIFIER_RE.sub("", edited, count=1)


def extract_tree(root: Path, destination: Path) -> str:
    """Extract ``git archive HEAD`` of ``root`` into ``destination``; return the commit sha."""
    archive = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=root, capture_output=True, check=True)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(destination, filter="data")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True)
    return head.stdout.strip()


def tail(result: subprocess.CompletedProcess[str]) -> list[str]:
    """Return the last lines a command printed."""
    return (result.stdout + result.stderr).strip().splitlines()[-TAIL_LINES:]


def command_step(name: str, tools: Tools, command: list[str], cwd: Path, ok_detail: str = "") -> StepResult:
    """Run ``command`` in ``cwd``; the step passes on exit 0 and fails with the output tail otherwise."""
    result = tools.runner(command, cwd)
    if result.returncode == 0:
        return StepResult(name, PASSED, ok_detail)
    return StepResult(name, FAILED, f"exit {result.returncode}: {' '.join(command)}", output_tail=tail(result))


def step_version(copy: Path, version: str) -> StepResult:
    """Apply the version edit to the copy's ``pyproject.toml``; a refused version raises ``ValueError``."""
    path = copy / "pyproject.toml"
    edited = apply_version(path.read_text(encoding="utf-8"), version)
    path.write_text(edited, encoding="utf-8")
    return StepResult("version", PASSED, f"set {version}, dropped the Private :: Do Not Upload classifier")


def step_template_pin(copy: Path, version: str) -> StepResult:
    """Compare the template's pinned library version with the rehearsed one."""
    path = copy / TEMPLATE_PIN
    match = PIN_RE.search(path.read_text(encoding="utf-8")) if path.is_file() else None
    if match is None:
        return StepResult("template pin", FAILED, f"no bricksmith==<version> pin found in {TEMPLATE_PIN}")
    if match.group(1) != version:
        fix = f"change the pin in {TEMPLATE_PIN} from =={match.group(1)} to =={version} together with the version"
        return StepResult("template pin", FAILED, f"template pins {match.group(1)}, not {version}; {fix}")
    return StepResult("template pin", PASSED, f"template pins {version}")


def step_changelog(copy: Path, version: str, tools: Tools) -> StepResult:
    """Render the changelog in the copy and report how many fragments it consumed."""
    command = ["python3", "scripts/changelog.py", "release", version, "--apply"]
    result = tools.runner(command, copy)
    if result.returncode != 0:
        return StepResult(
            "changelog", FAILED, f"exit {result.returncode}: {' '.join(command)}", output_tail=tail(result)
        )
    found = FRAGMENTS_RE.search(result.stdout + result.stderr)
    count = found.group(1) if found else "an unknown number of"
    return StepResult("changelog", PASSED, f"{count} fragment(s) consumed")


def step_kernel(copy: Path, tools: Tools) -> StepResult:
    """Build the JVM kernel, or skip it when the toolchain is missing."""
    if tools.which("java") is None:
        return StepResult("kernel", SKIPPED, "no JDK")
    if tools.which("sbt") is None and not os.environ.get("SBT"):
        return StepResult("kernel", SKIPPED, "no sbt")
    return command_step("kernel", tools, ["python3", "scripts/build_kernel.py"], copy)


def step_leak_tree(copy: Path, tools: Tools) -> StepResult:
    """Scan the copy's tracked tree with the denylist when present, the generic patterns otherwise."""
    with_denylist = tools.denylist is not None and tools.denylist.is_file()
    for command in (["git", "init", "-q"], ["git", "add", "-A"]):
        prepared = tools.runner(command, copy)
        if prepared.returncode != 0:
            return StepResult(
                "leak scan, tree", FAILED, f"could not index the copy: {' '.join(command)}", output_tail=tail(prepared)
            )
    command = ["python3", "scripts/leak_check.py", "--all"] + ([] if with_denylist else ["--generic-only"])
    env_note = "with the private denylist" if with_denylist else "generic patterns only (no denylist)"
    result = command_step("leak scan, tree", tools, command, copy, env_note)
    if result.state == FAILED:
        result.detail += f" ({env_note})"
    return result


def scan_history(root: Path, denylist: Path) -> tuple[str, str]:
    """Scan every commit of ``root`` (messages, emails, added lines) with the generic and private patterns."""
    import leak_check  # noqa: PLC0415 - the scan reuses the gate's own patterns

    patterns = dict(leak_check.GENERIC_PATTERNS) | leak_check.load_denylist(denylist)

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout

    commits = git("rev-list", "HEAD").split()
    findings: list[str] = []
    for sha in commits:
        header = git("show", "-s", "--format=%ae%n%ce%n%B", sha)
        findings += [f.render() for f in leak_check.scan_text(f"commit {sha[:12]} (header)", header, patterns)]
        diff = git("show", "--format=", "--unified=0", "--no-color", sha)
        added = "\n".join(line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
        findings += [f.render() for f in leak_check.scan_text(f"commit {sha[:12]} (diff)", added, patterns)]
    if findings:
        return FAILED, f"{len(findings)} finding(s) over {len(commits)} commit(s): " + "; ".join(findings[:5])
    return PASSED, f"{len(commits)} commit(s) scanned with the private denylist"


def step_leak_history(root: Path, tools: Tools) -> StepResult:
    """Run the full-history scan, which needs the private denylist."""
    if tools.denylist is None or not tools.denylist.is_file():
        return StepResult("leak scan, history", SKIPPED, "no denylist")
    scan = tools.history or (lambda repo: scan_history(repo, tools.denylist or DEFAULT_DENYLIST))
    state, detail = scan(root)
    return StepResult("leak scan, history", state, detail)


def skipped_for(results: dict[str, StepResult], needs: tuple[str, ...]) -> str | None:
    """Return the reason a step with these dependencies cannot run, or ``None``."""
    for name in needs:
        result = results[name]
        if result.state == FAILED:
            return f"{name} failed"
        if result.state == SKIPPED and result.detail.startswith("depends on"):
            return f"{name} skipped"
    return None


def timed(step: Callable[[], StepResult]) -> StepResult:
    """Run a step and stamp its duration."""
    start = time.monotonic()
    result = step()
    result.seconds = round(time.monotonic() - start, 2)
    return result


def rehearse(root: Path, version: str, tools: Tools, *, keep: bool = False) -> tuple[Report, Path | None]:
    """Run every release step over a copy of ``root``'s HEAD; return the report and the kept copy, when asked."""
    parse_version(version)
    copy = Path(tempfile.mkdtemp(prefix="bricksmith-release-"))
    try:
        commit = extract_tree(root, copy)
        results: dict[str, StepResult] = {}

        def run(name: str, needs: tuple[str, ...], step: Callable[[], StepResult]) -> None:
            reason = skipped_for(results, needs)
            results[name] = StepResult(name, SKIPPED, f"depends on {reason}") if reason else timed(step)

        run("version", (), lambda: step_version(copy, version))
        run("template pin", ("version",), lambda: step_template_pin(copy, version))
        run("changelog", ("version",), lambda: step_changelog(copy, version, tools))
        run("kernel", (), lambda: step_kernel(copy, tools))
        run(
            "build",
            ("version", "changelog", "kernel"),
            lambda: command_step("build", tools, ["uv", "build", "--out-dir", "dist"], copy),
        )
        kernel_built = results["kernel"].state == PASSED
        verify = ["python3", "scripts/verify_dist.py", "--dist", "dist"] + (
            ["--require-kernel"] if kernel_built else []
        )
        run("clean install", ("build",), lambda: command_step("clean install", tools, verify, copy))
        if kernel_built:
            kernel_package = StepResult(
                "kernel packaging", results["clean install"].state, "verified by --require-kernel"
            )
        else:
            kernel_package = StepResult(
                "kernel packaging",
                SKIPPED,
                f"{results['kernel'].detail or 'kernel not built'}; --require-kernel not run",
            )
        if results["clean install"].state != PASSED and kernel_built:
            kernel_package = StepResult("kernel packaging", SKIPPED, "clean install did not pass")
        results["kernel packaging"] = kernel_package
        run("leak scan, tree", (), lambda: step_leak_tree(copy, tools))
        run("leak scan, history", (), lambda: step_leak_history(root, tools))
        denylist = (
            "private denylist"
            if tools.denylist is not None and tools.denylist.is_file()
            else "no denylist (generic only)"
        )
        report = Report(version, commit, datetime.now(UTC).date().isoformat(), denylist, list(results.values()))
    except BaseException:
        shutil.rmtree(copy, ignore_errors=True)
        raise
    if keep:
        return report, copy
    shutil.rmtree(copy, ignore_errors=True)
    return report, None


def render_text(report: Report, kept: Path | None) -> str:
    """Format the report as one line per step."""
    lines = [f"release rehearsal {report.version} at {report.commit[:12]} on {report.date} ({report.denylist})"]
    for step in report.steps:
        detail = f" - {step.detail}" if step.detail else ""
        lines.append(f"  {step.state:<8} {step.name} ({step.seconds}s){detail}")
        lines.extend(f"             | {line}" for line in step.output_tail)
    counts = {s: sum(1 for step in report.steps if step.state == s) for s in (PASSED, FAILED, SKIPPED)}
    lines.append(f"result: {counts[PASSED]} passed, {counts[FAILED]} failed, {counts[SKIPPED]} skipped")
    if kept is not None:
        lines.append(f"copy kept at {kept}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, root: Path = ROOT, tools: Tools | None = None) -> int:
    """Run the ``rehearse`` command."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    rehearse_parser = sub.add_parser("rehearse", help="rehearse a release of <version> in a temporary copy")
    rehearse_parser.add_argument("version")
    rehearse_parser.add_argument("--json", action="store_true", help="print the stable JSON report")
    rehearse_parser.add_argument("--keep", action="store_true", help="leave the temporary copy and print its path")
    args = parser.parse_args(argv)
    denylist = Path(os.environ.get("BRICKSMITH_DENYLIST_FILE", DEFAULT_DENYLIST))
    tools = tools or Tools(run_command, denylist=denylist)
    try:
        report, kept = rehearse(root, args.version, tools, keep=args.keep)
    except ValueError as error:
        print(f"release: {error}", file=sys.stderr)
        return 2
    if args.json:
        payload = dataclasses.asdict(report) | {"exit_code": report.exit_code, "kept": str(kept) if kept else None}
        print(json.dumps(payload, indent=2))
    else:
        print(render_text(report, kept))
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
