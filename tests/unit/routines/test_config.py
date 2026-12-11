"""The ``[routines]`` parser: cadence, severity, options, the registry check and the refusals."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.routines.config import RoutineSpec, load_routines, parse_every

if TYPE_CHECKING:
    from pathlib import Path


def project(tmp_path: Path, body: str) -> Path:
    (tmp_path / "bricksmith.toml").write_text(body, encoding="utf-8")
    return tmp_path


def test_no_routines_table_is_empty(tmp_path: Path) -> None:
    assert load_routines(tmp_path) == {}
    assert load_routines(project(tmp_path, "[project]\nname='x'\n")) == {}


def test_declared_routine_parses(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        '[routines.doctor]\nevery = "7d"\nseverity = "critical"\noptions = { window_days = 30 }\n\n'
        '[routines.mine]\nevery = "12h"\nenabled = false\nuse = "pkg.mod:run"\n',
    )
    routines = load_routines(root)
    assert list(routines) == ["doctor", "mine"]
    doctor = routines["doctor"]
    assert (doctor.every, doctor.severity, doctor.options, doctor.enabled) == (
        timedelta(days=7), "critical", {"window_days": 30}, True,
    )  # fmt: skip
    assert doctor.implementation == "bricksmith.routines.registry:doctor"
    assert routines["mine"].implementation == "pkg.mod:run"
    assert not routines["mine"].enabled
    for spec in routines.values():
        assert RoutineSpec.from_dict(spec.to_dict()) == spec


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('[routines.unknown]\nevery = "1d"\n', "not a registered routine"),
        ('[routines.doctor]\nevery = "1d"\nbogus = 1\n', "unknown keys bogus"),
        ("[routines.doctor]\n", "every is required"),
        ('[routines.doctor]\nevery = "soon"\n', "positive duration"),
        ('[routines.doctor]\nevery = "0d"\n', "positive duration"),
        ('[routines.doctor]\nevery = "1d"\nseverity = "fatal"\n', "severity"),
        ('[routines.doctor]\nevery = "1d"\nenabled = "yes"\n', "enabled"),
        ('[routines.doctor]\nevery = "1d"\noptions = 3\n', "options"),
        ('[routines.mine]\nevery = "1d"\nuse = "not a path"\n', "package.module:function"),
        ("routines = 3\n", "must be a table"),
    ],
)
def test_refusals_are_validation_errors(tmp_path: Path, body: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        load_routines(project(tmp_path, body))


def test_every_units() -> None:
    assert parse_every("90s", "x") == timedelta(seconds=90)
    assert parse_every("2w", "x") == timedelta(weeks=2)
