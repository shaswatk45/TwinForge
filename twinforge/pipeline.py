"""
pipeline.py — The end-to-end TwinForge workflow.

Ties the five engines together into the workflow from the design doc:

    change submission -> infrastructure reconstruction -> traffic replication
    -> failure experimentation -> differential analysis -> deployment decision

`verify_change` is the single entry point: given a baseline application and a
proposed change, it builds the candidate twin, plans dependency-aware
experiments, runs the differential verification, and returns a release verdict
plus all the evidence behind it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from .changes import Change
from .dependency import ExperimentPlan, plan_experiments
from .differential import DifferentialReport, SimConfig, SLO, verify
from .gate import GateDecision, GatePolicy, decide
from .topology import Topology


# Rough cost model for the "infrastructure cost per verification run" metric:
# each experiment runs two twins (baseline + candidate) for duration_s of
# simulated time on an isolated replica. We price a twin-second of compute.
COST_PER_TWIN_SECOND = 0.0006  # USD, ~ a few small pods


@dataclass
class VerificationRun:
    change: str
    plan: dict
    report: DifferentialReport
    decision: GateDecision
    baseline_summary: dict
    candidate_summary: dict
    wall_time_s: float
    experiments_run: int
    estimated_cost_usd: float
    detection_time_s: Optional[float] = None

    def as_dict(self) -> dict:
        return {
            "change": self.change,
            "verdict": self.decision.verdict,
            "safety_score": round(self.decision.safety_score, 1),
            "experiments_run": self.experiments_run,
            "estimated_cost_usd": round(self.estimated_cost_usd, 4),
            "wall_time_s": round(self.wall_time_s, 2),
            "detection_time_s": (round(self.detection_time_s, 2)
                                 if self.detection_time_s is not None else None),
            "plan": self.plan,
            "decision": self.decision.as_dict(),
            "report": self.report.as_dict(),
            "baseline": self.baseline_summary,
            "candidate": self.candidate_summary,
        }


def verify_change(
    baseline: Topology,
    change: Change,
    strategy: str = "dependency_aware",
    cfg: SimConfig = SimConfig(),
    slo: SLO = SLO(),
    policy: GatePolicy = GatePolicy(),
) -> VerificationRun:
    t0 = time.perf_counter()

    # 2. Infrastructure reconstruction: build the candidate twin.
    candidate = change.apply(baseline)

    # 4a. Plan dependency-aware failure experiments.
    plan: ExperimentPlan = plan_experiments(baseline, change, strategy=strategy)

    # 3+4b+5. Traffic replication, experimentation, differential analysis.
    report = verify(baseline, candidate, plan, cfg, slo, change.description or change.target)

    # 6. Deployment decision.
    decision: GateDecision = decide(report, baseline, policy)

    wall = time.perf_counter() - t0

    # Metric: wall-clock to first detected regression (conditions run in order).
    detection_time = None
    elapsed = 0.0
    per_condition = wall / max(1, len(report.conditions))
    for c in report.conditions:
        elapsed += per_condition
        if c.regression:
            detection_time = elapsed
            break

    twin_seconds = len(report.conditions) * 2 * cfg.duration_s
    cost = twin_seconds * COST_PER_TWIN_SECOND

    return VerificationRun(
        change=change.description or change.target,
        plan=plan.as_dict(),
        report=report,
        decision=decision,
        baseline_summary=baseline.summary(),
        candidate_summary=candidate.summary(),
        wall_time_s=wall,
        experiments_run=len(report.conditions),
        estimated_cost_usd=cost,
        detection_time_s=detection_time,
    )
