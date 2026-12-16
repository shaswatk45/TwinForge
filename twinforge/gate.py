"""
gate.py — The Intelligent Release Gate (Module E).

Turns the measured evidence from the differential engine into a single,
explainable decision: PROMOTE, PROMOTE_WITH_CAUTION, or BLOCK. The gate is
deliberately a transparent, policy-driven scorer rather than an opaque model —
every point of lost safety score is traceable to a specific experiment and
metric, which is what makes the verdict defensible.

Safety score starts at 100 and is debited by:
  * steady-state regressions (worst — the change is bad with no help from chaos)
  * chaos-induced regressions (weighted by the criticality of the service the
    fault hit and the type of regression)
  * SLO breaches (flat, heavy penalty)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from .differential import ConditionResult, DifferentialReport
from .topology import Topology

PROMOTE = "PROMOTE"
CAUTION = "PROMOTE_WITH_CAUTION"
BLOCK = "BLOCK"


@dataclass
class GatePolicy:
    block_below: float = 60.0
    caution_below: float = 85.0
    steady_state_weight: float = 2.0     # regressions with no fault hurt most
    slo_breach_penalty: float = 25.0
    latency_penalty: float = 20.0        # per unit of fractional p95 increase
    error_penalty: float = 400.0         # per unit of absolute error increase
    throughput_penalty: float = 25.0     # per unit of fractional throughput drop


@dataclass
class GateDecision:
    verdict: str
    safety_score: float
    change: str
    reasons: List[str] = field(default_factory=list)
    worst_conditions: List[dict] = field(default_factory=list)
    recommendations: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "safety_score": round(self.safety_score, 1),
            "change": self.change,
            "reasons": self.reasons,
            "worst_conditions": self.worst_conditions,
            "recommendations": self.recommendations,
        }


def _condition_penalty(c: ConditionResult, topo: Topology, policy: GatePolicy) -> float:
    pen = 0.0
    if c.latency_increase > 0:
        pen += policy.latency_penalty * max(0.0, c.latency_increase)
    if c.error_increase > 0:
        pen += policy.error_penalty * max(0.0, c.error_increase)
    if c.throughput_drop > 0:
        pen += policy.throughput_penalty * max(0.0, c.throughput_drop)
    if c.slo_breached:
        pen += policy.slo_breach_penalty
    # Weight by the criticality of the faulted service (steady-state: target).
    if c.fault:
        svc = c.fault.split(":", 1)[1]
        crit = topo.services[svc].criticality if svc in topo.services else 1.0
        pen *= 0.5 + 0.5 * crit
    else:
        pen *= policy.steady_state_weight
    return pen


def _recommend(report: DifferentialReport) -> List[str]:
    recs: List[str] = []
    for c in report.regressions:
        if c.fault and c.fault.startswith("pool_exhaustion"):
            svc = c.fault.split(":", 1)[1]
            recs.append(f"Raise {svc} connection-pool size or add replicas - it "
                        f"saturates under load (p95 +{c.latency_increase:.0%}).")
        elif c.fault and c.fault.startswith("network_latency"):
            svc = c.fault.split(":", 1)[1]
            recs.append(f"Add a timeout/retry budget or circuit breaker on calls "
                        f"to {svc}; it is latency-sensitive.")
        elif c.fault is None:
            recs.append("Candidate regresses even with no injected fault - review "
                        "the change's processing cost, pool sizing and error paths "
                        "before promotion.")
    # de-duplicate, preserve order
    seen = set()
    out = []
    for r in recs:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out[:5]


def decide(report: DifferentialReport, topo: Topology,
           policy: GatePolicy = GatePolicy()) -> GateDecision:
    score = 100.0
    reasons: List[str] = []
    for c in report.conditions:
        if c.regression:
            pen = _condition_penalty(c, topo, policy)
            score -= pen
            label = c.name if c.fault else "steady-state (no fault)"
            reasons.append(f"[-{pen:.0f}] {label}: " + "; ".join(c.reasons))
    score = max(0.0, score)

    if score < policy.block_below:
        verdict = BLOCK
    elif score < policy.caution_below:
        verdict = CAUTION
    else:
        verdict = PROMOTE

    worst = sorted(report.regressions,
                   key=lambda c: (c.fault is not None, -c.latency_increase - c.error_increase * 50))
    worst_conditions = [
        {
            "condition": c.name,
            "latency_increase": c.latency_increase,
            "error_increase": c.error_increase,
            "throughput_drop": c.throughput_drop,
            "reasons": c.reasons,
        }
        for c in worst[:5]
    ]

    if verdict == PROMOTE and not reasons:
        reasons.append("No SLO breaches or material regressions across all experiments.")

    return GateDecision(
        verdict=verdict,
        safety_score=score,
        change=report.change,
        reasons=reasons,
        worst_conditions=worst_conditions,
        recommendations=_recommend(report),
    )
