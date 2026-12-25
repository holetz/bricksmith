"""The trail of a failure in a log: every type of the chain with its frames, and none of the texts."""

from __future__ import annotations

from bricksmith.failures import MAX_ERRORS, trail

SECRET = "s3cr3t-invented"  # noqa: S105 - looked for in the trail


def _raised(error: BaseException, *, cause: BaseException | None = None) -> BaseException:
    try:
        raise error from cause  # noqa: TRY301 - raised to have a traceback
    except BaseException as caught:  # noqa: BLE001 - any error of the table
        return caught


def test_the_trail_names_every_error_of_the_chain_with_its_frames_and_no_text() -> None:
    cause = _raised(OSError(f"https://ana:{SECRET}@host"))
    lines = trail(_raised(RuntimeError(f"token={SECRET}"), cause=cause)).splitlines()
    assert lines[0] == "RuntimeError"
    assert lines[1].startswith(f"  {__file__}:")
    assert lines[1].endswith(" in _raised")
    assert lines[2] == "caused by OSError"
    assert SECRET not in "\n".join(lines)
    assert "raise error" not in "\n".join(lines)  # a source line can hold a value too


def test_the_trail_follows_the_context_as_a_traceback_does() -> None:
    def fail(*, hidden: bool) -> None:
        try:
            raise KeyError(SECRET)  # noqa: TRY301 - the context of the error below
        except KeyError as error:
            if hidden:
                raise ValueError(SECRET) from None
            error.add_note(SECRET)
            raise ValueError(SECRET)  # noqa: B904 - the implicit context is what is read

    found = []
    for hidden in (False, True):
        try:
            fail(hidden=hidden)
        except ValueError as error:
            found.append(trail(error))
    assert "while handling KeyError" in found[0]
    assert "KeyError" not in found[1]
    assert SECRET not in "".join(found)


def test_the_trail_reads_a_group_and_ends_on_a_cycle_and_on_a_long_chain() -> None:
    group = ExceptionGroup(SECRET, [OSError(SECRET), KeyError(SECRET)])
    assert trail(group).splitlines() == ["ExceptionGroup", "one of its errors OSError", "one of its errors KeyError"]
    one, two = ValueError(), KeyError()
    one.__cause__, two.__cause__ = two, one
    assert trail(one).splitlines() == ["ValueError", "caused by KeyError"]
    last: BaseException = ValueError()
    for _ in range(MAX_ERRORS + 5):
        after = ValueError()
        after.__cause__ = last
        last = after
    assert trail(last).splitlines()[-1] == f"cut after {MAX_ERRORS} errors"
