"""The writes of the work source through the project's real launcher, over a store made for the test."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.work.approval import text_version
from bricksmith.portal.work.cli import QuenchingCliSource
from bricksmith.portal.work.source import WorkError, WorkRefusedError

if TYPE_CHECKING:
    from tests.fixtures.portal_work import MadeStore

BOTH = pytest.mark.parametrize("old", [False, True], ids=["expect", "no-expect"])


def source(store: MadeStore, *, old: bool = False) -> QuenchingCliSource:
    return QuenchingCliSource(store.root, launcher=store.old_launcher if old else store.launcher)


def approved(store: MadeStore, spec: str) -> object:
    return store.cq("status", spec)["records"]["approved"]


@BOTH
def test_a_spec_that_changed_after_the_page_is_not_approved(made_store: MadeStore, old: bool) -> None:  # noqa: FBT001
    spec = made_store.first
    work = source(made_store, old=old)
    shown = text_version(work.spec(spec))
    made_store.cq("section", spec, "Design", "--write", stdin="Burn the seeds.\n")
    made_store.cq("title", spec, "Burn them")
    with pytest.raises(WorkRefusedError) as refused:
        work.approve(spec, shown)
    assert (refused.value.code, refused.value.status) == ("work-text-changed", 409)
    assert "(title, Design)" in refused.value.message
    assert "Burn" not in refused.value.message
    assert approved(made_store, spec) is None
    assert work.approve(spec, text_version(work.spec(spec))).ok
    assert made_store.cq("status", spec)["records"]["approved"]["by"] == "human"


def test_a_change_between_the_last_read_and_the_stamp_is_refused_by_the_launcher(
    made_store: MadeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = made_store.first
    work = source(made_store)
    shown = text_version(work.spec(spec))
    compare = work._same_text  # noqa: SLF001 - the moment between the last read and the stamp

    def then_changed(sid: str, version: object) -> None:
        compare(sid, version)
        made_store.cq("section", spec, "Risks", "--write", stdin="Every one of them.\n")

    monkeypatch.setattr(work, "_same_text", then_changed)
    with pytest.raises(WorkRefusedError, match=r"changed after you read it \(Risks\)"):
        work.approve(spec, shown)
    assert approved(made_store, spec) is None


@BOTH
def test_a_note_does_not_change_what_is_approved_and_a_second_approval_says_so(
    made_store: MadeStore,
    old: bool,  # noqa: FBT001
) -> None:
    spec = made_store.first
    work = source(made_store, old=old)
    shown = text_version(work.spec(spec))
    work.note(spec, "The jars are dry.")
    assert work.approve(spec, shown).ok
    with pytest.raises(WorkRefusedError, match="already approved") as again:
        work.approve(spec, shown)
    assert again.value.status == 409


@pytest.mark.parametrize("version", [None, {}, {"title": "x"}, {"title": "x", "sections": {"Problem": 1}}, "abc"])
def test_an_approval_that_names_no_text_is_refused(made_store: MadeStore, version: object) -> None:
    spec = made_store.first
    with pytest.raises(WorkRefusedError, match="does not say which text"):
        source(made_store).approve(spec, version)
    assert approved(made_store, spec) is None


def test_a_spec_that_is_not_ready_is_not_approved(made_store: MadeStore) -> None:
    spec = str(made_store.cq("new", "seeds", "--title=Seeds", stdin="## Problem\n\nWet.\n")["id"])
    work = source(made_store)
    with pytest.raises(WorkError, match="missing sections: Proposal"):
        work.approve(spec, text_version(work.spec(spec)))


def test_an_agents_portal_approves_nothing_and_shows_the_command(
    made_store: MadeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = made_store.first
    monkeypatch.setenv("QUENCHING_AGENT", "1")
    work = source(made_store)
    assert work.agent_run() is True
    with pytest.raises(WorkRefusedError) as refused:
        work.approve(spec, text_version(work.spec(spec)))
    assert refused.value.status == 403
    assert refused.value.message.endswith(f"cq specs record {spec} approved --set by=human")
    assert approved(made_store, spec) is None


def test_an_old_launcher_that_says_nothing_of_agents_still_refuses_one_in_words(
    made_store: MadeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = made_store.first
    monkeypatch.setenv("QUENCHING_AGENT", "1")
    work = source(made_store, old=True)
    assert work.agent_run() is None
    with pytest.raises(WorkRefusedError, match="an agent does not approve for a person"):
        work.approve(spec, text_version(work.spec(spec)))


TOKEN = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"


@pytest.mark.parametrize(
    ("title", "problem", "who"),
    [("Seeds", f"use {TOKEN}", "The problem has"), (f"Seeds {TOKEN}", "Wet.", "The title has"),
     (f"--{TOKEN}", f"use {TOKEN}", "The title and the problem have")],
)  # fmt: skip
def test_a_refused_capture_leaves_the_store_as_it_was_and_names_the_field(
    made_store: MadeStore, title: str, problem: str, who: str
) -> None:
    with pytest.raises(WorkRefusedError) as refused:
        source(made_store).capture(title, problem)
    assert refused.value.message.startswith(f"{who} what looks like a secret")
    assert TOKEN not in str(refused.value)
    assert made_store.titles() == ["Sort the seeds"]


def test_an_old_launcher_refuses_the_secret_without_the_field(made_store: MadeStore) -> None:
    with pytest.raises(WorkRefusedError, match=r"^sp-leak: The title or the problem has"):
        source(made_store, old=True).capture("Seeds", f"use {TOKEN}")
    assert made_store.titles() == ["Sort the seeds"]


@pytest.mark.parametrize("problem", ["", "<!-- later -->", "```\nnot closed", "Wet.\n\n## Design\n\nMine."])
def test_a_problem_the_store_cannot_hold_creates_nothing(made_store: MadeStore, problem: str) -> None:
    with pytest.raises(WorkRefusedError, match=r"The problem .*Nothing was written"):
        source(made_store).capture("Seeds", problem)
    assert made_store.titles() == ["Sort the seeds"]


@BOTH
def test_a_capture_is_born_with_its_problem(made_store: MadeStore, old: bool) -> None:  # noqa: FBT001
    text = "    first: line\n\n```\n## not a heading\n```\n\n### A smaller one\n\nWet."
    done = source(made_store, old=old).capture("--Seeds: 'quoted' & more", text)
    held = made_store.cq("section", str(done.spec_id), "Problem")["sections"][0]
    assert held["body"].strip("\n") == text
    assert made_store.titles() == ["Sort the seeds", "--Seeds: 'quoted' & more"]
