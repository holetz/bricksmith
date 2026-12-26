"""The worker gate finds the test files that start the project's launcher from what each one uses."""

from __future__ import annotations

from pathlib import Path

import launcher_tests
import pytest

ROOT = Path(__file__).resolve().parents[2]

#: ``tests/fixtures/made.py``: the launcher by a constant, a class, a fixture and two context managers.
HELPER = """from contextlib import contextmanager
from pathlib import Path
import pytest

ASSETS = Path(__file__).parents[2] / ".agents" / "quenching" / "assets" / "bin"


class Store:
    launcher = ASSETS / "cq"


@pytest.fixture
def made():
    return Store()


@contextmanager
def clock():
    yield ASSETS / "cq"
"""


def _starts(tmp_path: Path, files: dict[str, str]) -> bool:
    for path, text in {"tests/fixtures/made.py": HELPER, **files}.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return launcher_tests.Launchers(tmp_path).starts("tests/unit/test_a.py")


@pytest.mark.parametrize(
    "code",
    [
        (
            "from pathlib import Path\nROOT = Path(__file__).parents[2]\n"
            "def test_x():\n    run(ROOT / '.agents/quenching/bin/cq')"
        ),
        "from tests.fixtures.made import ASSETS\ndef test_x():\n    run(ASSETS / 'cq')",
        "from tests.fixtures.made import Store\ndef test_x():\n    Store()",
        "from tests.fixtures.made import made\ndef test_x(made):\n    pass",
        (
            "from tests.fixtures.made import made\n"
            "@pytest.mark.usefixtures('made')\nclass TestA:\n    def test_x(self):\n        pass"
        ),
        "from tests.fixtures.made import made\npytestmark = pytest.mark.usefixtures('made')\ndef test_x():\n    pass",
        "from tests.fixtures.made import made\ndef test_x(request):\n    request.getfixturevalue('made')",
        "from tests.fixtures.made import clock\ndef test_x():\n    with clock() as launcher:\n        run(launcher)",
        "from tests.fixtures import made\ndef test_x():\n    made.Store()",
        "def test_x():\n    from tests.fixtures.made import Store\n    Store()",
        "from tests.fixtures.made import Store\ndef helper():\n    return Store()\ndef test_x():\n    helper()",
    ],
)
def test_every_way_to_take_the_launcher_is_found(tmp_path: Path, code: str) -> None:
    assert _starts(tmp_path, {"tests/unit/test_a.py": code})


@pytest.mark.parametrize(
    "code",
    [
        "# .agents/quenching/bin/cq\ndef test_x():\n    '''Store, made, ASSETS'''",
        "def test_x(tmp_path):\n    (tmp_path / '.agents' / 'quenching' / 'bin' / 'cq').write_text('fake')",
        "from pathlib import Path\ndef test_x():\n    (Path(__file__).parent / '.agents/quenching.json').read_text()",
        "from tests.fixtures.made import clock\ndef test_x():\n    with clock():\n        pass",
        "from tests.fixtures.made import Store\ndef test_x():\n    found: Store = None",
        "from tests.fixtures.made import made\ndef test_x():\n    pass",
        "from tests.fixtures.made import Store\ndef helper():\n    return Store()\ndef test_x():\n    pass",
    ],
)
def test_what_does_not_take_the_launcher_is_left_alone(tmp_path: Path, code: str) -> None:
    assert not _starts(tmp_path, {"tests/unit/test_a.py": code})


@pytest.mark.parametrize(
    "conftest",
    [
        "from tests.fixtures.made import made",
        "pytest_plugins = ['tests.fixtures.made']",
    ],
)
def test_a_fixture_is_followed_through_the_conftest_above(tmp_path: Path, conftest: str) -> None:
    files = {"tests/conftest.py": conftest, "tests/unit/test_a.py": "def test_x(made):\n    pass"}
    assert _starts(tmp_path, files)


def test_an_unasked_fixture_of_a_conftest_counts(tmp_path: Path) -> None:
    conftest = "from tests.fixtures.made import Store\n@pytest.fixture(autouse=True)\ndef store():\n    Store()"
    assert _starts(tmp_path, {"tests/unit/conftest.py": conftest, "tests/unit/test_a.py": "def test_x():\n    pass"})


@pytest.mark.parametrize(
    ("path", "starts"),
    [
        ("tests/unit/portal/work/test_real_launcher.py", True),
        ("tests/unit/portal/work/test_progress.py", True),
        ("tests/unit/portal/test_portal_forms_sent.py", True),
        ("tests/unit/portal/work/test_days.py", False),
        ("tests/unit/portal/test_portal_app_writes.py", False),
        ("tests/contract/test_launcher_tests.py", False),
    ],
)
def test_the_files_of_this_repository_are_read_as_they_are(path: str, *, starts: bool) -> None:
    assert launcher_tests.Launchers(ROOT).starts(path) is starts
