"""Fixtures: a fake launcher script and a throwaway git repository with a fake store branch."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

FAKE_CQ = """#!{python}
import json, os, sys
d = os.environ["FAKE_CQ_DIR"]
argv = sys.argv[1:]
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({{"argv": argv, "stdin": sys.stdin.read() if not sys.stdin.isatty() else ""}}) + "\\n")
args = argv[argv.index("specs") + 1:]
args = [a for a in args if a not in ("--json",)]
if "--contract" in args:
    i = args.index("--contract"); del args[i:i + 2]
key = " ".join(args)
responses = json.load(open(os.path.join(d, "responses.json")))
for k in (key, args[0] if args else ""):
    if k in responses:
        r = responses[k]
        break
else:
    r = {{"exit": 2, "body": {{"ok": False, "code": "fake-unknown", "message": key}}}}
if r.get("sleep"):
    import time; time.sleep(r["sleep"])
sys.stdout.write(r["body"] if isinstance(r["body"], str) else json.dumps(r["body"]))
sys.exit(r.get("exit", 0))
"""


class FakeCq:
    def __init__(self, root: Path) -> None:
        self.dir = root / "fake-cq"
        self.dir.mkdir()
        self.script = self.dir / "cq"
        self.script.write_text(FAKE_CQ.format(python=sys.executable))
        self.launcher = [sys.executable, str(self.script)]  # never exec the fresh file: ETXTBSY
        self.responses: dict[str, dict[str, object]] = {}
        self.save()
        os.environ["FAKE_CQ_DIR"] = str(self.dir)

    def save(self) -> None:
        (self.dir / "responses.json").write_text(json.dumps(self.responses))

    def reply(self, key: str, body: object, *, code: int = 0, sleep: float = 0) -> None:
        self.responses[key] = {"body": body, "exit": code, "sleep": sleep}
        self.save()

    def calls(self) -> list[dict[str, Any]]:
        path = self.dir / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    """A private directory outside pytest's shared base temp, which a concurrent session may prune."""
    with tempfile.TemporaryDirectory(prefix="bricksmith-work-") as name:
        yield Path(name)


@pytest.fixture
def fake_cq(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeCq:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    return FakeCq(tmp_path)


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return done.stdout.strip()


@pytest.fixture
def make_store(tmp_path: Path) -> Callable[[dict[str, str]], Path]:
    """Build a repo whose orphan `quenching` branch holds the given `{path: text}` files."""

    def build(files: dict[str, str]) -> Path:
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "commit.gpgsign", "false")
        _git(repo, "checkout", "-q", "--orphan", "quenching")
        for rel, text in files.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            _git(repo, "add", rel)
        _git(repo, "commit", "-q", "-m", "store")
        _git(repo, "checkout", "-q", "-b", "work")
        return repo

    return build


#: The launcher this repository carries: tests run it over a store of their own, never over the project's.
REAL_CQ = Path(__file__).parents[2] / ".agents" / "quenching" / "bin" / "cq"
#: A launcher from before 12.0.0: the options and the verbs that release added are refused as its parser did, and the
#: ranking does not say its groups.
OLD_CQ = """
import json, subprocess, sys
argv = sys.argv[1:]
missing = [a for a in argv if a in ("--versions", "--expect", "--check", "roles", "waiting")]
if missing:
    sys.exit(print("cq specs: error: unrecognized arguments: " + " ".join(missing), file=sys.stderr) or 3)
done = subprocess.run([sys.executable, {real!r}, *argv], stdout=subprocess.PIPE)
if "rank" in argv:
    data = json.loads(done.stdout)
    for row in data["specs"]:
        row.pop("group", None)
    done.stdout = json.dumps(data).encode()
sys.stdout.buffer.write(done.stdout)
sys.exit(done.returncode)
"""
DEFINITION = ("Problem", "Proposal", "Out of Scope", "Impact", "Validation", "Design", "Alternatives Considered",
              "Open Decisions", "Risks")  # fmt: skip


class MadeStore:
    """A store of its own in ``root``, with its remote beside it, written and read by the real launcher.

    It holds one spec, ``first``, with every section an approval needs.
    """

    first = "1"

    def __init__(self, root: Path) -> None:
        self.root, self.remote = root / "made", root / "made.git"
        self.launcher = [sys.executable, str(REAL_CQ)]
        old = root / "old_cq.py"
        old.write_text(OLD_CQ.format(real=str(REAL_CQ)), encoding="utf-8")
        self.old_launcher = [sys.executable, str(old)]

    def build(self) -> MadeStore:
        """Create the store and its first spec."""
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        _git(self.root, "init", "-q", "-b", "main")
        for name, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false")):
            _git(self.root, "config", name, value)
        _git(self.root, "commit", "-q", "--allow-empty", "-m", "start")
        _git(self.root, "remote", "add", "origin", "../made.git")
        _git(self.root, "push", "-q", "origin", "main")
        (self.root / ".agents").mkdir()
        (self.root / ".agents" / "quenching.json").write_text('{"backend": "git"}', encoding="utf-8")
        assert self.ready("Sort the seeds") == self.first
        return self

    def cq(self, *args: str, stdin: str = "") -> dict[str, Any]:
        """Run one verb of ``cq specs`` over this store and return its answer."""
        argv = [*self.launcher, "--root", str(self.root), "specs", *args, "--json"]
        done = subprocess.run(argv, input=stdin, capture_output=True, text=True, check=False)
        assert done.returncode == 0, (args, done.stdout, done.stderr)
        return json.loads(done.stdout)

    def ready(self, title: str) -> str:
        """Create a spec with every section an approval needs, and return its id."""
        text = "".join(f"## {h}\n\n{h} of {title}.\n\n" for h in DEFINITION)
        text += "## Tasks\n\n### 1. Build\n\n- [ ] 1.1 Do it\n      files: a.py\n      verify: true\n"
        return str(self.cq("new", "ready", f"--title={title}", stdin=text)["id"])

    def titles(self) -> list[str]:
        """The titles of the open specs, oldest first."""
        return [s["title"] for s in sorted(self.cq("list")["specs"], key=lambda s: s["id"])]


@pytest.fixture(scope="session")
def store_template() -> Iterator[Path]:
    """One made store, built once: each test works on a copy of its own."""
    with tempfile.TemporaryDirectory(prefix="bricksmith-made-") as name, pytest.MonkeyPatch.context() as patch:
        patch.setenv("QUENCHING_AGENT", "0")
        MadeStore(Path(name)).build()
        yield Path(name)


@pytest.fixture
def made_store(store_template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MadeStore:
    """A made store whose launcher takes this process for a person's; a test that needs an agent sets the variable."""
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    monkeypatch.setenv("QUENCHING_AGENT", "0")
    for name in ("made", "made.git"):
        shutil.copytree(store_template / name, tmp_path / name)
    return MadeStore(tmp_path)
