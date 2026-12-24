"""The specs pillar's output layer and its single resolution entry point."""
from __future__ import annotations

import contextlib
import io
import json
import sys

from quenching.specs.config import load_config
from quenching.common.leak import take_masked
from quenching.common.output import emit as _emit, root_arg
from quenching.specs.backends.base import SpecBackend
from quenching.specs.parse.sections import OMITTED_LINE


def front_fields(root: str) -> dict:
    """`{"backend": …, "root": …}` — the two fields a workspace-wide payload opens with.

    ONE HELPER FOR TEN EMIT SITES, because the field was wrong at all ten in the same way and
    a fix applied ten times is a fix nine of which can rot. External backends have no local
    document root, so `root` is always `null` and the backend name says which remote owns the
    canonical document.

    THE KEY IS NOT RENAMED. `root` stays `root`: the swept consumers read it as a locator to
    show, never to compose a path from, so correcting the value is additive while renaming the
    key would break every installed target for nothing.

    `null` rather than the empty string, and rather than the declared path: an empty string
    makes every consumer invent its own vacuity test, and the declared path is the lie itself.
    `None` is the one value nobody can mistake for a directory."""
    # The specs loader, not the common one: only it reads the `git` store from the config.
    # `backend` is the store opened (`git` for the branch store); `provider` is only the host
    # the remote points at, so it is the fallback, never the answer.
    cfg = load_config(root)
    return {"backend": cfg.get("backend") or cfg.get("provider"), "root": None}


class _HeldStdout:
    """stdout kept back until the verb returns OR first flushes it: a verb that serves or streams
    must flush to be read through a pipe, so it is never held and no list of them is kept."""

    def __init__(self, out, root: str) -> None:
        self.out, self.root, self.released = out, root, False
        self.held = io.StringIO()

    def write(self, text: str) -> int:
        return (self.out if self.released else self.held).write(text)

    def flush(self) -> None:
        if not self.released and self.held.tell():
            self.release()
        self.out.flush()

    def release(self) -> None:
        """Pass what was held on, saying a refused store read and local paths replaced in the stored
        document; from here on nothing is held."""
        from quenching.specs.backends.git import refused_read
        self.released = True
        text, refused = self.held.getvalue(), refused_read(self.root)
        said = {}
        if refused:
            print(f"warning: {refused['message']}", file=sys.stderr)
            said["storeRead"] = refused
        masked = take_masked()
        if masked:
            print(f"warning: {masked} local path(s) replaced in the document as stored (may "
                  "include text already there); read it back to check", file=sys.stderr)
            said["masked"] = masked
        if said:
            try:
                payload = json.loads(text)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                text = json.dumps({**payload, **said}, indent=2, ensure_ascii=False) + "\n"
        self.out.write(text)


@contextlib.contextmanager
def said_store_read(root: str, as_json: bool):
    """Tell whoever asked that a store read was refused, or that local paths were replaced in the
    document as it was stored (text already there included), on the ONE path every verb goes through: a warning on stderr, and `storeRead` or `masked` added
    to the JSON object the verb printed, however it printed it. With neither, the output passes byte
    for byte."""
    take_masked()     # what a long-lived process replaced outside a verb is not this one's
    held = _HeldStdout(sys.stdout, root)
    try:
        with contextlib.redirect_stdout(held) if as_json else contextlib.nullcontext():
            yield
    finally:
        if not held.released:
            held.release()


def display_locator(locator: str, root: str) -> str:
    """A backend's locator as a report should print it.

    `path` is the backend locator a human can follow. External backends return an issue or work
    item URL, so it is printed exactly as the backend gave it; no local path is composed here."""
    return locator


class Emitter:
    """The output adapter shared by the specs commands.

    `roles` is the role guard's warning for this invocation (spec 756), or None: a successful
    payload carries it as `roles`, the text output as one line on stderr."""

    roles: dict | None = None

    def announced(self, obj: dict) -> dict:
        return obj

    def receipt_line(self) -> str:
        return ""

    def emit(self, as_json: bool, obj: dict, human: str) -> None:
        if self.roles and obj.get("ok") is not False:
            if as_json:
                obj = {**obj, "roles": self.roles}
            else:
                from quenching.specs.roles import role_line
                print(role_line(self.roles), file=sys.stderr)
        _emit(as_json, obj, human)

    def emit_err(self, as_json: bool, err: dict) -> int:
        if err.get("exit") == 2:
            take_masked()     # a refusal wrote nothing, so it masked nothing
        self.emit(as_json, {"ok": False, **{k: v for k, v in err.items() if k != "exit"}},
                  f"error: {err['message']}")
        return err.get("exit", 1)


def read_one(backend: SpecBackend, spec_id: str | int, out: Emitter) -> tuple[dict | None, dict]:
    """Resolve a human's ID through the one shared entry point."""
    return backend.read_spec(spec_id)


def refuse_omitted(args, out: Emitter, text: str, spec="<id>") -> int:
    """The refusal of a text that carries the notice of a shortened read, or 0. Every door that
    writes a spec's text asks here."""
    found = OMITTED_LINE.search(text)
    if not found:
        return 0
    msg = (f"the body carries `{found.group(0).strip()}`, the notice of a shortened read and "
           "not the section's text, so nothing was written; read it whole with "
           f'`specs_read(verb="section", spec={spec}, headings=["<Heading>"]{root_arg()})`; to quote that '
           "line, indent it or put it inside a sentence")
    out.emit(args.json, {"ok": False, "code": "sp-write-omitted-notice", "message": msg},
             f"error: {msg}")
    return 2
