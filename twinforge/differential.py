"""
differential.py — The Differential Verification Engine (Module D).

For every condition in an experiment plan (steady state, then each selected
chaos experiment) this runs the *baseline* and *candidate* twins under an
identical workload and random seed, then quantifies how the candidate differs:
latency inflation, extra errors, lost throughput, and SLO breaches. Because the
only difference between the two environments is the proposed change, every delta
is attributable to that change.
"""

from __future__ import annotations

import concurrent.futures as cf
from dataclasses import dataclass, field
from typing import List, Optional

from .chaos import Fault
from .dependency import ExperimentPlan
from .simulator import SimResult, Simulator
from .topology import Topology


@dataclass
class SLO:
    """Service-level objectives the release must not break."""

    p95_ms: float = 800.0
    error_rate: float = 0.02          # 2%
    # Relative regression thresholds (candidate vs baseline):
    max_latency_increase: float = 0.25   # +25% p95
    max_error_increase: float = 0.01     # +1 percentage point
    max_throughput_drop: float = 0.15    # -15% successful throughput


@dataclass
class SimConfig:
    rps: float = 150.0
    duration_s: float = 14.0
    warmup_s: float = 3.0
    seed: int = 1


@dataclass
class ConditionResult:
    name: str                      # "steady-state" or a fault label
    fault: Optional[str]
    baseline: dict                 # SimResult.as_dict()
    candidate: dict
    latency_increase: float        # fractional p95 increase
    error_increase: float          # absolute error-rate increase
    throughput_drop: float         # fractional successful-throughput drop
    slo_breached: bool
    regression: bool
    baseline_unstable: bool = False
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        d = self.__dict__.copy()
        return d


@dataclass
class DifferentialReport:
    change: str
    conditions: List[ConditionResult]
    strategy: str
    num_experiments: int

    @property
    def regressions(self) -> List[ConditionResult]:
        return [c for c in self.conditions if c.regression]

    def as_dict(self) -> dict:
        return {
            "change": self.change,
            "strategy": self.strategy,
            "num_experiments": self.num_experiments,
            "num_regressions": len(self.regressions),
            "conditions": [c.as_dict() for c in self.conditions],
        }


def _compare(name: str, fault: Optional[Fault], base: SimResult, cand: SimResult,
             slo: SLO) -> ConditionResult:
    lat_inc = (cand.p95_ms / base.p95_ms - 1.0) if base.p95_ms > 0 else 0.0
    err_inc = cand.error_rate - base.error_rate
    tput_drop = (1.0 - cand.throughput_rps / base.throughput_rps) if base.throughput_rps > 0 else 0.0

    # If the baseline itself fails under this fault, the experiment is too
    # aggressive for the whole system (e.g. a shared datastore everyone depends
    # on) and the comparison says nothing about the *change*. We measure it but
    # exclude it from the verdict, so the gate only reflects change-attributable
    # regressions. This is the attribution guarantee of differential testing.
    baseline_unstable = base.error_rate > slo.error_rate
    if baseline_unstable:
        return ConditionResult(
            name=name,
            fault=fault.label() if fault else None,
            baseline=base.as_dict(),
            candidate=cand.as_dict(),
            latency_increase=round(lat_inc, 4),
            error_increase=round(err_inc, 5),
            throughput_drop=round(tput_drop, 4),
            slo_breached=False,
            regression=False,
            baseline_unstable=True,
            reasons=["baseline also breaches SLO under this fault - experiment too "
                     "aggressive / shared-infra; excluded from verdict"],
        )

    reasons: List[str] = []
    slo_breached = False
    if cand.p95_ms > slo.p95_ms and base.p95_ms <= slo.p95_ms:
        slo_breached = True
        reasons.append(f"candidate p95 {cand.p95_ms:.0f}ms breaches SLO {slo.p95_ms:.0f}ms")
    if cand.error_rate > slo.error_rate and base.error_rate <= slo.error_rate:
        slo_breached = True
        reasons.append(f"candidate error rate {cand.error_rate:.2%} breaches SLO {slo.error_rate:.2%}")

    regression = slo_breached
    if lat_inc > slo.max_latency_increase:
        regression = True
        reasons.append(f"p95 latency +{lat_inc:.0%} vs baseline")
    if err_inc > slo.max_error_increase:
        regression = True
        reasons.append(f"error rate +{err_inc:.2%} vs baseline")
    if tput_drop > slo.max_throughput_drop:
        regression = True
        reasons.append(f"throughput -{tput_drop:.0%} vs baseline")

    return ConditionResult(
        name=name,
        fault=fault.label() if fault else None,
        baseline=base.as_dict(),
        candidate=cand.as_dict(),
        latency_increase=round(lat_inc, 4),
        error_increase=round(err_inc, 5),
        throughput_drop=round(tput_drop, 4),
        slo_breached=slo_breached,
        regression=regression,
        reasons=reasons,
    )


def run_scenario(baseline: Topology, candidate: Topology, faults: List[Fault],
                 cfg: SimConfig, slo: SLO, name: Optional[str] = None) -> ConditionResult:
    """Run baseline and candidate under a (possibly multi-fault) scenario.

    Both environments see the *same* faults, workload and seed, so any
    difference is attributable to the change. `faults=[]` is the steady state.
    """
    base = Simulator(baseline, cfg.rps, cfg.duration_s, list(faults), cfg.seed, cfg.warmup_s).run()
    cand = Simulator(candidate, cfg.rps, cfg.duration_s, list(faults), cfg.seed, cfg.warmup_s).run()
    if name is None:
        name = faults[0].label() if faults else "steady-state"
    primary = faults[0] if faults else None
    return _compare(name, primary, base, cand, slo)


def run_condition(baseline: Topology, candidate: Topology, fault: Optional[Fault],
                  cfg: SimConfig, slo: SLO) -> ConditionResult:
    """Run baseline and candidate under a single fault (or steady state)."""
    return run_scenario(baseline, candidate, [fault] if fault else [], cfg, slo)


def _task(args):
    baseline, candidate, fault, cfg, slo = args
    return run_condition(baseline, candidate, fault, cfg, slo)


def verify(baseline: Topology, candidate: Topology, plan: ExperimentPlan,
           cfg: SimConfig, slo: SLO, change_label: str,
           parallel: bool = True, max_workers: Optional[int] = None) -> DifferentialReport:
    # Conditions: steady state first, then one per selected chaos experiment.
    faults: List[Optional[Fault]] = [None] + list(plan.faults)

    if parallel and len(faults) > 2:
        tasks = [(baseline, candidate, f, cfg, slo) for f in faults]
        with cf.ProcessPoolExecutor(max_workers=max_workers) as ex:
            conditions = list(ex.map(_task, tasks))
    else:
        conditions = [run_condition(baseline, candidate, f, cfg, slo) for f in faults]

    return DifferentialReport(
        change=change_label,
        conditions=conditions,
        strategy=plan.strategy,
        num_experiments=len(plan.faults),
    )
