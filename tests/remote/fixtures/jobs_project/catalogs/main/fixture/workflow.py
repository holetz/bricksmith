"""Workflow tasks of the ordered job: a condition, a script, a notebook and a child job run."""

from typing import ClassVar

from bricksmith.tasks import Condition, Notebook, PythonScript, RunJob


class Gate(Condition):
    """Always true; the script and the child job wait for its true branch."""

    left = "1"
    right = "1"
    after = "main.fixture.second"


class Finish(PythonScript):
    """Script that runs after the condition."""

    path = "src/finish.py"
    after = "gate:true"


class Note(Notebook):
    """Notebook that runs after the script."""

    path = "src/note.py"
    base_parameters: ClassVar = {"label": "fixture"}
    after = "finish"


class LaunchChild(RunJob):
    """Start the child job after the condition."""

    job = "child"
    after = "gate:true"


class ChildScript(PythonScript):
    """The child job's only task."""

    path = "src/finish.py"
