"""Second task: depends on the first task's output through the graph."""

from bricksmith.tasks import Task


class Second(Task):
    """Print a marker line."""

    outputs = "second_out"
    reads = "first_out"

    def run(self, ctx: object) -> None:
        del ctx
        print("BRICKSMITH_FIXTURE second")  # noqa: T201
