"""
chaos.py — The Chaos Experiment Engine (Module C).

Faults are declarative perturbations of the digital twin that the simulator
applies at scheduled times. Each fault knows how to `schedule` itself against a
running `Simulator`. They model the standard Kubernetes failure modes named in
the TwinForge design: network latency, connection-pool / resource exhaustion,
pod termination, CPU pressure, and dependency outages.

Faults target a *service*, which is what lets the dependency engine
(dependency.py) select only the faults relevant to a proposed change instead of
firing every experiment blindly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List


@dataclass
class Fault:
    """Base class. `target` is the service the fault acts on."""

    kind: str
    target: str
    at_s: float = 3.0       # when the fault begins (simulated seconds)
    duration_s: float = 1e9  # how long it lasts (default: rest of the run)

    def label(self) -> str:
        return f"{self.kind}:{self.target}"

    def schedule(self, sim) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


@dataclass
class NetworkLatency(Fault):
    """Inject added latency into every call handled by a service."""

    added_ms: float = 200.0

    def __init__(self, target: str, added_ms: float = 200.0, at_s: float = 3.0,
                 duration_s: float = 1e9) -> None:
        super().__init__("network_latency", target, at_s, duration_s)
        self.added_ms = added_ms

    def schedule(self, sim) -> None:
        def on():
            sim.extra_latency_ms[self.target] += self.added_ms
            yield sim.env.timeout(self.duration_s * 1000.0)
            sim.extra_latency_ms[self.target] -= self.added_ms
        sim.env.process(self._delayed(sim, on))

    def _delayed(self, sim, gen_factory):
        yield sim.env.timeout(self.at_s * 1000.0)
        sim.env.process(gen_factory())


@dataclass
class PoolExhaustion(Fault):
    """Shrink a service's usable capacity (connection pool / thread pool)."""

    factor: float = 0.25

    def __init__(self, target: str, factor: float = 0.25, at_s: float = 3.0,
                 duration_s: float = 1e9) -> None:
        super().__init__("pool_exhaustion", target, at_s, duration_s)
        self.factor = factor

    def schedule(self, sim) -> None:
        res = None

        def runner():
            nonlocal res
            res = sim.resources[self.target]
            original = res.capacity
            reduced = max(1, int(original * self.factor))
            res.set_capacity(reduced)
            yield sim.env.timeout(self.duration_s * 1000.0)
            res.set_capacity(original)

        def delayed():
            yield sim.env.timeout(self.at_s * 1000.0)
            sim.env.process(runner())

        sim.env.process(delayed())


@dataclass
class PodKill(Fault):
    """Remove a fraction of a service's replicas for a window, then recover."""

    kill_fraction: float = 0.5

    def __init__(self, target: str, kill_fraction: float = 0.5, at_s: float = 3.0,
                 duration_s: float = 1e9) -> None:
        super().__init__("pod_kill", target, at_s, duration_s)
        self.kill_fraction = kill_fraction

    def schedule(self, sim) -> None:
        def runner():
            res = sim.resources[self.target]
            original = res.capacity
            survivors = max(1, int(original * (1.0 - self.kill_fraction)))
            res.set_capacity(survivors)
            yield sim.env.timeout(self.duration_s * 1000.0)
            res.set_capacity(original)

        def delayed():
            yield sim.env.timeout(self.at_s * 1000.0)
            sim.env.process(runner())

        sim.env.process(delayed())


@dataclass
class CPUPressure(Fault):
    """CPU contention: stretch processing time by a multiplier."""

    multiplier: float = 2.5

    def __init__(self, target: str, multiplier: float = 2.5, at_s: float = 3.0,
                 duration_s: float = 1e9) -> None:
        super().__init__("cpu_pressure", target, at_s, duration_s)
        self.multiplier = multiplier

    def schedule(self, sim) -> None:
        def runner():
            svc = sim.topo.services[self.target]
            added = svc.base_service_ms * (self.multiplier - 1.0)
            sim.extra_latency_ms[self.target] += added
            yield sim.env.timeout(self.duration_s * 1000.0)
            sim.extra_latency_ms[self.target] -= added

        def delayed():
            yield sim.env.timeout(self.at_s * 1000.0)
            sim.env.process(runner())

        sim.env.process(delayed())


@dataclass
class DependencyOutage(Fault):
    """A dependency returns errors for a fraction of calls (DB outage, etc.)."""

    error_rate: float = 0.8

    def __init__(self, target: str, error_rate: float = 0.8, at_s: float = 3.0,
                 duration_s: float = 1e9) -> None:
        super().__init__("dependency_outage", target, at_s, duration_s)
        self.error_rate = error_rate

    def schedule(self, sim) -> None:
        def runner():
            sim.extra_error[self.target] += self.error_rate
            yield sim.env.timeout(self.duration_s * 1000.0)
            sim.extra_error[self.target] -= self.error_rate

        def delayed():
            yield sim.env.timeout(self.at_s * 1000.0)
            sim.env.process(runner())

        sim.env.process(delayed())


# Catalogue of fault *templates* the experiment engine can instantiate against a
# chosen target. Each entry: (constructor, kwargs, human description).
FAULT_LIBRARY = [
    (NetworkLatency, {"added_ms": 300.0}, "300ms network latency"),
    (PoolExhaustion, {"factor": 0.15}, "connection pool shrunk to 15%"),
    (PodKill, {"kill_fraction": 0.6}, "60% of pods killed"),
    (CPUPressure, {"multiplier": 2.5}, "2.5x CPU pressure"),
    (DependencyOutage, {"error_rate": 0.5}, "50% dependency error rate"),
]


def experiments_for_targets(targets: List[str]) -> List[Fault]:
    """Instantiate the full fault catalogue against each target service."""
    out: List[Fault] = []
    for t in targets:
        for ctor, kwargs, _ in FAULT_LIBRARY:
            out.append(ctor(target=t, **kwargs))
    return out
