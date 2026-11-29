"""First task of the ordered job: records that it ran, touches no storage."""

import time

from bricksmith.tasks import Task


class First(Task):
    """Print a marker line."""

    outputs = "first_out"

    def run(self, ctx: object) -> None:
        del ctx
        time.sleep(5)
        print("BRICKSMITH_FIXTURE first")  # noqa: T201
