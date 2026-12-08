"""A multi-node worker class: one on-demand driver and executor nodes, for an exclusive task that does not fit one node.

A worker of the class is one cluster running one queue worker, and a queue worker claims one task at a time, so the
task runs alone on every node of its cluster: the class is exclusive by construction. A task routes to it by its
declaration, ``ops = {"worker_class": NAME}``.

The class costs what its nodes cost: :attr:`MultiNodeClass.cost_per_hour` is the driver's rate plus each executor's.
The project declares the rates (they differ per cloud, region and contract); nothing here knows a price.
:func:`with_classes` puts each class into the launcher's settings, which refuse a ceiling below an exclusive class's
cost per hour, and :func:`simulation_rates` gives the simulator the same cost per class.

:func:`MultiNodeClass.from_cluster` sizes a class from a declared classic cluster (``[bundle.clusters.<name>]``): its
``num_workers`` executors, or ``max_workers`` for an autoscale range, since the ceiling must hold at the largest size.
Declare ``spot_executors`` on that cluster to keep the driver on demand and run the executors on spot capacity.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.dab.spec import ClusterSpec


@dataclass(frozen=True)
class MultiNodeClass:
    """A worker class of one on-demand driver and ``executors`` executor nodes, each with its rate per hour."""

    name: str
    executors: int
    driver_rate_per_hour: float
    executor_rate_per_hour: float
    startup_seconds: float = 0.0
    max_workers: int | None = None

    def __post_init__(self) -> None:
        """Refuse an empty name, no executor or a negative rate; the policy checks startup and worker limit."""
        if not self.name.strip():
            msg = "a multi-node class needs a name"
            raise ValidationError(msg)
        if self.executors < 1:
            msg = f"multi-node class {self.name}: needs at least 1 executor, got {self.executors}"
            raise ValidationError(msg)
        if self.driver_rate_per_hour < 0 or self.executor_rate_per_hour < 0:
            msg = f"multi-node class {self.name}: rates per hour must be at least 0"
            raise ValidationError(msg)
        self.policy()

    @property
    def cost_per_hour(self) -> float:
        """Return the cost per hour of one worker: the driver plus every executor."""
        return self.driver_rate_per_hour + self.executors * self.executor_rate_per_hour

    def policy(self) -> ClassPolicy:
        """Return the launcher policy: the class's startup, its node sum as the rate, its most workers, exclusive."""
        return ClassPolicy(self.startup_seconds, self.cost_per_hour, self.max_workers, exclusive=True)

    @classmethod
    def from_cluster(  # noqa: PLR0913 - the class, its cluster and what the project declares about them
        cls,
        name: str,
        cluster: ClusterSpec,
        *,
        driver_rate_per_hour: float,
        executor_rate_per_hour: float,
        startup_seconds: float = 0.0,
        max_workers: int | None = None,
    ) -> MultiNodeClass:
        """Size the class from a declared classic cluster; a single-node cluster has no executor and is refused."""
        if cluster.single_node:
            msg = f"multi-node class {name}: cluster {cluster.key} is single_node and has no executor"
            raise ValidationError(msg)
        executors = cluster.max_workers or cluster.num_workers
        return cls(name, executors, driver_rate_per_hour, executor_rate_per_hour, startup_seconds, max_workers)


def with_classes(settings: LauncherSettings, classes: Iterable[MultiNodeClass]) -> LauncherSettings:
    """Return ``settings`` with each multi-node class's policy; a ceiling below a class's cost per hour is refused."""
    policies = dict(settings.classes)
    for item in classes:
        policies[item.name] = item.policy()
    return replace(settings, classes=policies)


def simulation_rates(rates: Mapping[str, float], classes: Iterable[MultiNodeClass]) -> dict[str, float]:
    """Return ``rates`` with each multi-node class at its cost per hour, for the simulator's ``Settings.rates``."""
    return {**rates, **{item.name: item.cost_per_hour for item in classes}}


__all__ = ["MultiNodeClass", "simulation_rates", "with_classes"]
