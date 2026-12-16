"""
topology.py — The infrastructure digital-twin model.

A `Topology` is a directed graph of microservices and the calls between them.
It is the "virtual representation of the real infrastructure" produced by
TwinForge's Infrastructure Digital Twin Engine (Module A). Each `Service`
carries the resource + performance characteristics the simulator needs, and
each `Dependency` carries the fan-out and failure semantics of a call edge.

The same Topology object is cloned and mutated to produce the *candidate*
environment (see changes.py), so baseline and candidate differ only by the
proposed change — the premise of differential verification.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Set


@dataclass
class Service:
    """A node in the digital twin.

    capacity          concurrent in-flight requests a service can hold
                      (worker threads for a service, connections for a store)
    base_service_ms   mean local processing time, excluding downstream calls
    service_cv        coefficient of variation of that processing time
    error_rate        intrinsic probability a local call fails (bugs, GC, etc.)
    kind              'gateway' | 'service' | 'datastore' | 'queue'
    criticality       weight used by the release gate when scoring blast radius
    """

    name: str
    kind: str = "service"
    capacity: int = 32
    base_service_ms: float = 8.0
    service_cv: float = 0.4
    error_rate: float = 0.0005
    criticality: float = 1.0

    def clone(self) -> "Service":
        return copy.copy(self)


@dataclass
class Dependency:
    """A directed call edge: `caller` invokes `callee`.

    calls_per_request   how many times the caller hits the callee per inbound
                        request (e.g. order-service writes postgres twice)
    optional            if True, a callee failure degrades but does not fail the
                        caller (e.g. a cache miss falls through to the store)
    """

    caller: str
    callee: str
    calls_per_request: int = 1
    optional: bool = False


@dataclass
class Journey:
    """A representative user request type and the entry service it hits."""

    name: str
    entry: str
    weight: float = 1.0
    timeout_ms: float = 2000.0


@dataclass
class Topology:
    services: Dict[str, Service] = field(default_factory=dict)
    dependencies: List[Dependency] = field(default_factory=list)
    journeys: List[Journey] = field(default_factory=list)
    name: str = "topology"

    # --- construction ----------------------------------------------------
    def add_service(self, svc: Service) -> Service:
        self.services[svc.name] = svc
        return svc

    def add_dependency(self, dep: Dependency) -> Dependency:
        if dep.caller not in self.services or dep.callee not in self.services:
            raise KeyError(f"dependency references unknown service: {dep}")
        self.dependencies.append(dep)
        return dep

    def add_journey(self, j: Journey) -> Journey:
        self.journeys.append(j)
        return j

    # --- graph queries ---------------------------------------------------
    def downstream(self, name: str) -> List[Dependency]:
        """Direct callees of `name` (edges out)."""
        return [d for d in self.dependencies if d.caller == name]

    def callers_of(self, name: str) -> List[str]:
        """Direct callers of `name` (edges in)."""
        return [d.caller for d in self.dependencies if d.callee == name]

    def transitive_dependencies(self, name: str) -> Set[str]:
        """Everything `name` depends on, directly or indirectly (reachable)."""
        seen: Set[str] = set()
        stack = [d.callee for d in self.downstream(name)]
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(d.callee for d in self.downstream(n))
        return seen

    def transitive_dependents(self, name: str) -> Set[str]:
        """Everything that depends on `name`, directly or indirectly.

        This is the *upstream blast radius*: if `name` degrades, these are the
        services whose own SLOs can be affected.
        """
        seen: Set[str] = set()
        stack = list(self.callers_of(name))
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(self.callers_of(n))
        return seen

    def entry_services(self) -> List[str]:
        """Services that receive external traffic (never called internally)."""
        callees = {d.callee for d in self.dependencies}
        return [n for n in self.services if n not in callees]

    # --- cloning (baseline -> candidate) ---------------------------------
    def clone(self) -> "Topology":
        return Topology(
            services={n: s.clone() for n, s in self.services.items()},
            dependencies=[copy.copy(d) for d in self.dependencies],
            journeys=[copy.copy(j) for j in self.journeys],
            name=self.name,
        )

    def service_names(self) -> Iterable[str]:
        return self.services.keys()

    def summary(self) -> dict:
        return {
            "name": self.name,
            "services": len(self.services),
            "dependencies": len(self.dependencies),
            "journeys": [j.name for j in self.journeys],
            "entry_services": self.entry_services(),
        }
