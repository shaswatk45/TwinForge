"""
dependency.py — Dependency-Aware experiment selection.

This is the module that carries TwinForge's central research contribution:
*Dependency-Aware Differential Infrastructure Verification*. Rather than running
the full chaos catalogue against every service (expensive and mostly
irrelevant), it:

  1. Computes the **blast radius** of a proposed change — the change's target,
     everything the target depends on (a slow/failed dependency hurts the
     target), and everything that depends on the target (the target's
     degradation propagates upward).
  2. Selects only the chaos experiments that act on services *inside* that blast
     radius.

The claim to evaluate (see evaluate.py) is that this selection detects
essentially the same regressions as exhaustive testing while running far fewer
experiments — the "experiments avoided" and "cost per run" metrics.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Set

from .changes import Change
from .chaos import Fault, experiments_for_targets
from .topology import Topology


@dataclass
class BlastRadius:
    target: str
    dependencies: Set[str] = field(default_factory=set)   # things target calls
    dependents: Set[str] = field(default_factory=set)     # things calling target

    @property
    def affected(self) -> Set[str]:
        return {self.target} | self.dependencies | self.dependents

    def as_dict(self) -> dict:
        return {
            "target": self.target,
            "dependencies": sorted(self.dependencies),
            "dependents": sorted(self.dependents),
            "affected": sorted(self.affected),
        }


def blast_radius(topo: Topology, change: Change) -> BlastRadius:
    return BlastRadius(
        target=change.target,
        dependencies=topo.transitive_dependencies(change.target),
        dependents=topo.transitive_dependents(change.target),
    )


@dataclass
class ExperimentPlan:
    strategy: str                      # "dependency_aware" | "exhaustive"
    targets: List[str]
    faults: List[Fault]
    blast: BlastRadius

    def as_dict(self) -> dict:
        return {
            "strategy": self.strategy,
            "targets": self.targets,
            "num_experiments": len(self.faults),
            "faults": [f.label() for f in self.faults],
            "blast_radius": self.blast.as_dict(),
        }


def plan_experiments(topo: Topology, change: Change,
                     strategy: str = "dependency_aware") -> ExperimentPlan:
    """Choose which chaos experiments to run for this change."""
    blast = blast_radius(topo, change)
    if strategy == "exhaustive":
        targets = sorted(topo.service_names())
    elif strategy == "dependency_aware":
        # Only perturb services in the blast radius. We prioritise the target
        # and its direct dependencies, where a change is most likely to bite.
        targets = sorted(blast.affected)
    elif strategy == "target_only":
        targets = [change.target]
    else:
        raise ValueError(f"unknown strategy '{strategy}'")

    faults = experiments_for_targets(targets)
    return ExperimentPlan(strategy=strategy, targets=targets, faults=faults, blast=blast)
