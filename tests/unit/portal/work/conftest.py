"""Fixtures: a fake launcher script and a throwaway git repository with a fake store branch."""

from __future__ import annotations

import json
import os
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
