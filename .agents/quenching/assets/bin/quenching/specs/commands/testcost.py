"""`cq specs test-cost <spec>` — the test-cost gate before a release (spec 2697).

Three modes, one per call, none of which writes:

- `--estimate [--tests <file>]` runs the declared estimator over a test list (the file given, else
  the spec's test index) and answers per test minutes, cost and impact, the total and the verdict:
  `pass` (total ≤ threshold, exit 0), `stop` (total > threshold, exit 1) or `unknown` (the command
  failed, timed out, answered invalid JSON or left a test without a usable row; exit 1).
  `unknown` never passes; its total is null, the rows that did come are published with a
  `partialTotal`, and `missing` lists every test without an estimate.
- `--actual --run <ref>` runs the declared reader of the actual cost of one execution the same way.
- `--check --specs <ids>` reads this spec's `test-cost.json` artifact and the test indexes of the
  given specs, and lists each original test no kept test covers and no cut removed (exit 1).

The contract (`docs/standards/workflows/release-flow.md`): the command is `shlex.split`, run with
no shell, with the repository root as cwd and `timeoutSeconds` as its limit; stdin carries
`{"version": 1, "spec", "tests", "run"?}` and stdout must answer
`{"version": 1, "tests": [{"test", "minutes", "cost", "impact"?}]}`. `/quenching-git release`
stamps the `testCost` record and the artifact after the human's answer; this verb never does.
"""
from __future__ import annotations

import json
import math
import os
import shlex
import signal
import subprocess

from quenching.common.config import config_name_for
from quenching.specs.commands.output import Emitter
from quenching.specs.selective import load_release_test_config

CONTRACT_VERSION = 1
ARTIFACT = "test-cost.json"
STDERR_LIMIT = 4000
KILL_WAIT_SECONDS = 10
NUMBERS = ("minutes", "cost")


def _err(code: str, message: str, **extra) -> dict:
    return {"code": code, "exit": 2, "message": message, **extra}


def read_list(path: str) -> list[str]:
    """One repository-relative test path per line; blank lines and `#` comments are skipped."""
    with open(path, encoding="utf-8") as fh:
        lines = (line.strip() for line in fh)
        return [line for line in lines if line and not line.startswith("#")]


def index_path(root: str, pattern: str, spec_id: str) -> str:
    return os.path.join(root, pattern.replace("{id}", str(spec_id)))


def _index(root: str, pattern: str | None, spec_id: str,
           hint: str = "") -> tuple[list[str] | None, dict]:
    if pattern is None:
        return None, _err("sp-test-index-missing",
                          f"`specs.release.testIndex` is not declared{hint}")
    path = index_path(root, pattern, spec_id)
    if not os.path.isfile(path):
        return None, _err("sp-test-index-missing",
                          f"spec {spec_id} has no test index at "
                          f"{os.path.relpath(path, root)}", spec=str(spec_id))
    return read_list(path), {}


def _amount(value) -> bool:
    """A finite number ≥ 0: what a `minutes`, a `cost` or a total of them may be."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:  # an integer past the float range
        return False


def _total(values) -> float:
    try:
        return sum(values)
    except OverflowError:  # huge integers added to a float
        return math.inf


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                       check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:  # the group is already gone
            pass
    proc.kill()


def _run_tree(argv: list[str], stdin: str, cwd: str, timeout: int) -> tuple[int, str, str]:
    """`subprocess.run` in a process group of its own, so that the timeout (or an interrupt) ends
    the command's children too."""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                          cwd=cwd, **group) as proc:
        try:
            stdout, stderr = proc.communicate(stdin, timeout=timeout)
        except BaseException:
            _kill_tree(proc)
            try:  # bounded: a child that left the group may still hold the pipes
                proc.communicate(timeout=KILL_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            raise
    return proc.returncode, stdout, stderr


def run_contract(command: str, request: dict, root: str,
                 timeout: int) -> tuple[list, str, list[str]]:
    """`(rows, why, missing)`: the usable rows in the input's order, why the answer is unknown
    ("" when complete) and every requested test without a usable row. An answer that cannot be
    used at all has no rows and misses every test."""
    def unusable(why: str) -> tuple[list, str, list[str]]:
        return [], why, list(dict.fromkeys(request["tests"]))

    try:
        code, stdout, stderr = _run_tree(shlex.split(command), json.dumps(request), root, timeout)
    except subprocess.TimeoutExpired:
        return unusable(f"timed out after {timeout}s")
    except (OSError, ValueError) as exc:
        return unusable(f"could not run: {exc}")
    stderr = (stderr or "").strip()[-STDERR_LIMIT:]
    suffix = f": {stderr}" if stderr else ""
    if code != 0:
        return unusable(f"exited {code}{suffix}")
    try:
        answer = json.loads(stdout)
    except ValueError:  # JSONDecodeError, or an integer past the digit limit
        return unusable(f"stdout is not JSON{suffix}")
    if not isinstance(answer, dict) or answer.get("version") != CONTRACT_VERSION \
            or not isinstance(answer.get("tests"), list):
        return unusable(f"stdout is not a version {CONTRACT_VERSION} answer{suffix}")
    by_test: dict[str, dict] = {}
    invalid: dict[str, str] = {}
    for row in answer["tests"]:
        if not isinstance(row, dict) or not isinstance(row.get("test"), str):
            return unusable("a row carries no `test` path")
        for field in NUMBERS:
            if not _amount(row.get(field)):
                why = f"`{row['test']}`: `{field}` is not a finite number ≥ 0"
                if row["test"] not in request["tests"]:
                    return unusable(why)
                invalid.setdefault(row["test"], why)
        by_test.setdefault(row["test"], row)
    answered = [test for test in request["tests"] if test in by_test and test not in invalid]
    missing = list(dict.fromkeys(t for t in request["tests"] if t not in by_test or t in invalid))
    for field in NUMBERS:
        if not _amount(_total(by_test[test][field] for test in answered)):
            return unusable(f"the total of `{field}` over the tests is not finite")
    rows = [{"test": test, "minutes": by_test[test]["minutes"], "cost": by_test[test]["cost"],
             "impact": by_test[test].get("impact")} for test in answered]
    for row in rows:  # NaN or Infinity would make the `--json` payload invalid
        if isinstance(row["impact"], float) and not math.isfinite(row["impact"]):
            row["impact"] = None
    why = next(iter(invalid.values()), "")
    if not why and missing:
        why = f"no answer for {len(missing)} test(s): {', '.join(missing[:5])}"
    return rows, why, missing


def _gate(args, root: str, out: Emitter, test_cost: dict, pattern: str | None) -> int:
    command = test_cost["estimate"] if args.estimate else test_cost["actual"]
    if args.tests:
        path = os.path.abspath(args.tests)
        if not os.path.isfile(path):
            return out.emit_err(args.json, _err("sp-test-list-missing",
                                                f"--tests {args.tests} is not a file"))
        tests, source = read_list(path), "tests"
    else:
        tests, error = _index(root, pattern, args.spec,
                              ": pass --tests <file> or declare the index path")
        if error:
            return out.emit_err(args.json, error)
        source = "index"
    request = {"version": CONTRACT_VERSION, "spec": str(args.spec), "tests": tests}
    if args.actual:
        request["run"] = args.run
    rows, why, missing = run_contract(command, request, root, test_cost["timeoutSeconds"])
    cost = sum(row["cost"] for row in rows)
    minutes = sum(row["minutes"] for row in rows)
    total = None if why else cost
    verdict = "unknown" if why else "pass" if total <= test_cost["threshold"] else "stop"
    partial = bool(why and rows)
    payload = {"ok": True, "id": str(args.spec), "mode": "estimate" if args.estimate else "actual",
               "source": source, "currency": test_cost["currency"],
               "threshold": test_cost["threshold"], "tests": rows,
               "total": total, "totalMinutes": None if why else minutes,
               "partialTotal": cost if partial else None,
               "partialMinutes": minutes if partial else None, "missing": missing,
               "verdict": verdict, "reason": why or None,
               "notInCheckout": [t for t in tests if not os.path.exists(os.path.join(root, t))]}
    if args.actual:
        payload["run"] = args.run
    human = [f"{args.spec} — test cost ({payload['mode']}, {len(tests)} tests): {verdict}"]
    for row in rows:
        human.append(f"  {row['test']}: {row['minutes']} min, {row['cost']} "
                     f"{test_cost['currency']}")
    if not why:
        human.append(f"  total: {total} / threshold {test_cost['threshold']} "
                     f"{test_cost['currency']}")
    else:
        if partial:
            human.append(f"  partial subtotal (NOT the total): {cost} {test_cost['currency']}, "
                         f"{minutes} min over {len(rows)} of {len(tests)} tests")
        human += [f"  no estimate: {test}" for test in missing]
        human.append(f"  unknown: {why}")
    for path in payload["notInCheckout"]:
        human.append(f"  not in checkout: {path}")
    out.emit(args.json, payload, "\n".join(human))
    return 0 if verdict == "pass" else 1


def _specs(values: list[str]) -> list[str]:
    return [part.strip() for value in values for part in value.split(",") if part.strip()]


def _artifact(root: str, spec: str) -> tuple[dict | None, dict]:
    from quenching.specs.backends import open_backend
    backend, err = open_backend(root)
    if err:
        return None, err
    if not any(row["name"] == ARTIFACT for row in backend.list_artifacts(spec)):
        return None, _err("sp-test-cost-artifact-missing",
                          f"spec {spec} carries no {ARTIFACT} artifact")
    try:
        document = json.loads(backend.read_artifact(spec, ARTIFACT))
    except json.JSONDecodeError:
        document = None
    if not isinstance(document, dict) or not isinstance(document.get("tests"), list) \
            or not all(isinstance(row, dict) and isinstance(row.get("test"), str)
                       for row in document["tests"]):
        return None, _err("sp-test-cost-artifact-invalid",
                          f"{ARTIFACT} of spec {spec} is not a version 1 table of tests")
    return document, {}


def coverage(tests: list[dict], originals: dict[str, list[str]]) -> dict:
    """Each original test of each spec as covered, cut or uncovered by the artifact's table.

    A row covers its `covers` and itself. An original is covered when a row not cut covers it;
    cut when only cut rows cover it; uncovered when no row does."""
    kept: set[str] = set()
    removed: set[str] = set()
    for row in tests:
        reached = {row["test"], *[c for c in row.get("covers") or [] if isinstance(c, str)]}
        (removed if row.get("cut") is True else kept).update(reached)
    result = {"covered": [], "cut": [], "uncovered": []}
    for spec, paths in originals.items():
        for path in paths:
            bucket = "covered" if path in kept else "cut" if path in removed else "uncovered"
            result[bucket].append({"spec": spec, "test": path})
    return result


def _check(args, root: str, out: Emitter, pattern: str | None) -> int:
    specs = _specs(args.specs or [])
    if not specs:
        return out.emit_err(args.json, _err("sp-test-cost-no-specs",
                                            "--check needs --specs <id>[,<id>…]"))
    originals: dict[str, list[str]] = {}
    for spec in specs:
        tests, error = _index(root, pattern, spec)
        if error:
            return out.emit_err(args.json, error)
        originals[spec] = tests
    document, error = _artifact(root, str(args.spec))
    if error:
        return out.emit_err(args.json, error)
    result = coverage(document["tests"], originals)
    payload = {"ok": True, "id": str(args.spec), "mode": "check", "specs": specs,
               "originals": sum(len(v) for v in originals.values()), **result}
    human = [f"{args.spec} — coverage of {payload['originals']} original tests: "
             f"{len(result['covered'])} covered, {len(result['cut'])} cut, "
             f"{len(result['uncovered'])} uncovered"]
    human += [f"  uncovered: {row['test']} (spec {row['spec']})" for row in result["uncovered"]]
    out.emit(args.json, payload, "\n".join(human))
    return 1 if result["uncovered"] else 0


def cmd_test_cost(args, root: str, out: Emitter) -> int:
    config, error = load_release_test_config(root)
    if error:
        return out.emit_err(args.json, error)
    if args.check:
        return _check(args, root, out, config["testIndex"])
    test_cost = config["testCost"]
    if test_cost is None:
        return out.emit_err(args.json, _err(
            "sp-test-cost-undeclared",
            f"`specs.release.testCost` is not declared in {config_name_for(root)}: there is no "
            "test-cost gate"))
    if args.actual:
        if test_cost["actual"] is None:
            return out.emit_err(args.json, _err(
                "sp-test-cost-actual-undeclared",
                "`specs.release.testCost.actual` is not declared: the actual cost comes from "
                "the runner's output"))
        if not args.run:
            return out.emit_err(args.json, _err("sp-test-cost-no-run",
                                                "--actual needs --run <ref>"))
    return _gate(args, root, out, test_cost, config["testIndex"])
