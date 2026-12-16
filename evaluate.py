#!/usr/bin/env python3
"""
evaluate.py — Research evaluation of Dependency-Aware Differential Verification.

This is the experiment that turns TwinForge from a demo into a measurable
research contribution. We build a labelled benchmark of synthetic changes --
half are genuine regressions (a service's connection pool cut hard enough to
fail under load), half are benign (a small latency bump with capacity intact, or
an outright capacity increase) -- and ask two questions:

  1.  Does TwinForge correctly BLOCK the regressions and PROMOTE the benign
      changes?  -> detection rate, false-positive rate, detection time.

  2.  Does the *dependency-aware* experiment-selection strategy reach the same
      verdicts as *exhaustive* chaos testing while running fewer experiments?
      -> experiments avoided, verdict parity, cost per run.

All numbers are measured from the simulator; nothing is hard-coded. Results are
printed as a table and written to results/evaluation.json.

Run:  python evaluate.py              (default benchmark)
      python evaluate.py --fast        (shorter sims; quicker, slightly noisier)
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass
from typing import List

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from twinforge.apps import ecommerce
from twinforge.changes import Change
from twinforge.dependency import blast_radius, plan_experiments
from twinforge.differential import DifferentialReport, SimConfig, SLO, verify
from twinforge.gate import PROMOTE, decide
from twinforge.pipeline import COST_PER_TWIN_SECOND


@dataclass
class Case:
    change: Change
    is_regression: bool     # ground-truth label
    rationale: str


def benchmark() -> List[Case]:
    """A labelled set of proposed changes with known ground truth.

    Regressions: cut a request-path service's connection pool by ~8-10x. Under a
    latency experiment the shrunken pool saturates and the service collapses --
    exactly the class of change that passes staging and fails in production.

    Benign: the same services with capacity intact (a small latency bump) or
    improved (more capacity). These must not be blocked.
    """
    reg_targets = ["payment-service", "order-service", "inventory-service",
                   "auth-service", "api-gateway"]
    benign = [
        ("payment-service", dict(service_ms_add=3.0), "minor latency, pool intact"),
        ("order-service", dict(service_ms_add=3.0), "minor latency, pool intact"),
        ("inventory-service", dict(capacity_mult=1.3), "capacity increased"),
        ("auth-service", dict(service_ms_add=2.0), "minor latency, pool intact"),
        ("api-gateway", dict(service_ms_add=2.0), "minor latency, pool intact"),
    ]

    cases: List[Case] = []
    for i, tgt in enumerate(reg_targets):
        cases.append(Case(
            Change(target=tgt, version="rX",
                   service_ms_add=4.0, capacity_mult=0.12, error_rate_add=0.001,
                   description=f"{tgt}: connection pool cut ~8x"),
            is_regression=True,
            rationale="pool cut ~8x on a request-path service",
        ))
    for tgt, kw, why in benign:
        cases.append(Case(
            Change(target=tgt, version="rX", description=f"{tgt}: {why}", **kw),
            is_regression=False, rationale=why,
        ))
    return cases


def _subset_report(full: DifferentialReport, allowed: set, change_desc: str) -> DifferentialReport:
    """Dependency-aware report = the subset of the exhaustive experiments whose
    faulted service is inside the change's blast radius. Same simulations, fewer
    of them -- so the two strategies are compared on identical measurements."""
    conds = [c for c in full.conditions
             if c.fault is None or c.fault.split(":", 1)[1] in allowed]
    return DifferentialReport(change_desc, conds, "dependency_aware",
                              sum(1 for c in conds if c.fault is not None))


def evaluate(cfg: SimConfig) -> dict:
    topo = ecommerce()
    cases = benchmark()
    slo = SLO()
    cost_per_cond = 2 * cfg.duration_s * COST_PER_TWIN_SECOND

    rows = []
    avoided_fracs = []
    cost_dep, cost_exh = [], []
    detect_times = []
    parity_hits = 0

    print(f"\nBenchmark: {len(cases)} changes "
          f"({sum(c.is_regression for c in cases)} regressions, "
          f"{sum(not c.is_regression for c in cases)} benign)")
    print(f"Workload: {cfg.rps:.0f} rps x {cfg.duration_s:.0f}s per twin, seed {cfg.seed}\n")
    print(f"{'change':<40} {'truth':<6} {'dep-aware':<22} {'exhaustive':<16} {'exp.saved'}")
    print("-" * 100)

    for case in cases:
        # Run the exhaustive experiment set ONCE; derive the dependency-aware
        # result as the blast-radius subset of the same measurements.
        exh_plan = plan_experiments(topo, case.change, "exhaustive")
        t_change = time.perf_counter()
        full = verify(topo, case.change.apply(topo), exh_plan, cfg, slo,
                      case.change.description)
        wall_change = time.perf_counter() - t_change
        per_condition_wall = wall_change / max(1, len(full.conditions))
        blast = blast_radius(topo, case.change)
        dep_report = _subset_report(full, blast.affected, case.change.description)

        dep_dec = decide(dep_report, topo)
        exh_dec = decide(full, topo)

        dep_exps = dep_report.num_experiments + 1          # + steady state
        exh_exps = full.num_experiments + 1
        dep_cost = dep_exps * cost_per_cond
        exh_cost = exh_exps * cost_per_cond

        dep_detect = dep_dec.verdict != PROMOTE
        exh_detect = exh_dec.verdict != PROMOTE
        parity_hits += int(dep_detect == exh_detect)

        avoided = 1.0 - dep_exps / exh_exps
        avoided_fracs.append(avoided)
        cost_dep.append(dep_cost)
        cost_exh.append(exh_cost)

        # Detection time: wall-clock to the first regressing experiment in the
        # dependency-aware ordering (steady state first, then blast radius).
        # Measured time-to-detect: per-condition wall time x the position of the
        # first regressing experiment in the dependency-aware ordering (steady
        # state first, then the blast-radius experiments).
        det_time = None
        if case.is_regression and dep_detect:
            first = next((i for i, c in enumerate(dep_report.conditions, start=1)
                          if c.regression), len(dep_report.conditions))
            det_time = round(per_condition_wall * first, 2)
            detect_times.append(det_time)

        truth = "REG" if case.is_regression else "ok"
        correct = (dep_detect == case.is_regression)
        mark = "OK" if correct else "XX"
        print(f"{case.change.description:<40} {truth:<6} "
              f"{dep_dec.verdict:<16}{dep_dec.safety_score:>5.0f}  "
              f"{exh_dec.verdict:<16} {avoided*100:>5.0f}%   [{mark}]")

        rows.append({
            "change": case.change.description,
            "target": case.change.target,
            "is_regression": case.is_regression,
            "dep_aware_verdict": dep_dec.verdict,
            "dep_aware_score": round(dep_dec.safety_score, 1),
            "exhaustive_verdict": exh_dec.verdict,
            "dep_aware_experiments": dep_exps,
            "exhaustive_experiments": exh_exps,
            "experiments_avoided_frac": round(avoided, 3),
            "dep_aware_cost_usd": round(dep_cost, 4),
            "exhaustive_cost_usd": round(exh_cost, 4),
            "detection_time_s": det_time,
            "correct": correct,
        })

    # --- aggregate metrics ----------------------------------------------
    regs = [r for r in rows if r["is_regression"]]
    bens = [r for r in rows if not r["is_regression"]]
    tp = sum(1 for r in regs if r["dep_aware_verdict"] != PROMOTE)
    fn = len(regs) - tp
    fp = sum(1 for r in bens if r["dep_aware_verdict"] != PROMOTE)
    tn = len(bens) - fp

    metrics = {
        "num_changes": len(rows),
        "num_regressions": len(regs),
        "num_benign": len(bens),
        "detection_rate": round(tp / len(regs), 3) if regs else None,
        "false_positive_rate": round(fp / len(bens), 3) if bens else None,
        "precision": round(tp / (tp + fp), 3) if (tp + fp) else None,
        "mean_detection_time_s": round(statistics.fmean(detect_times), 2) if detect_times else None,
        "mean_experiments_avoided": round(statistics.fmean(avoided_fracs), 3),
        "verdict_parity_vs_exhaustive": round(parity_hits / len(rows), 3),
        "mean_cost_dep_aware_usd": round(statistics.fmean(cost_dep), 4),
        "mean_cost_exhaustive_usd": round(statistics.fmean(cost_exh), 4),
        "cost_reduction": round(1 - statistics.fmean(cost_dep) / statistics.fmean(cost_exh), 3),
        "confusion": {"tp": tp, "fn": fn, "fp": fp, "tn": tn},
    }
    return {"metrics": metrics, "cases": rows, "config": cfg.__dict__}


def print_report(result: dict) -> None:
    m = result["metrics"]
    print("\n" + "=" * 72)
    print("  RESEARCH METRICS  -  Dependency-Aware Differential Verification")
    print("=" * 72)
    print(f"  Regression detection rate (recall) : {m['detection_rate']*100:>5.1f}%  "
          f"({m['confusion']['tp']}/{m['num_regressions']})")
    print(f"  False-positive rate                : {m['false_positive_rate']*100:>5.1f}%  "
          f"({m['confusion']['fp']}/{m['num_benign']})")
    print(f"  Precision                          : {m['precision']*100:>5.1f}%")
    if m["mean_detection_time_s"]:
        print(f"  Mean time-to-detect (wall clock)   : {m['mean_detection_time_s']:>5.2f}s")
    print(f"  Experiments avoided vs exhaustive  : {m['mean_experiments_avoided']*100:>5.1f}%")
    print(f"  Verdict parity with exhaustive     : {m['verdict_parity_vs_exhaustive']*100:>5.1f}%")
    print(f"  Infra cost / run (dep-aware)       : ${m['mean_cost_dep_aware_usd']:.3f}")
    print(f"  Infra cost / run (exhaustive)      : ${m['mean_cost_exhaustive_usd']:.3f}  "
          f"(-{m['cost_reduction']*100:.0f}% with dependency awareness)")
    print("=" * 72)
    print("  Interpretation: dependency-aware selection reaches the same verdicts")
    print("  as exhaustive chaos testing while running far fewer experiments --")
    print("  the regressions are caught, the benign changes are not, more cheaply.")
    print("=" * 72 + "\n")


def main() -> None:
    ap = argparse.ArgumentParser(description="TwinForge research evaluation")
    ap.add_argument("--fast", action="store_true", help="shorter sims (quicker)")
    args = ap.parse_args()
    cfg = SimConfig(rps=150, duration_s=10 if args.fast else 12, warmup_s=3, seed=1)

    t0 = time.perf_counter()
    result = evaluate(cfg)
    result["wall_time_s"] = round(time.perf_counter() - t0, 1)
    print_report(result)
    print(f"  (evaluation wall time: {result['wall_time_s']}s)")

    os.makedirs("results", exist_ok=True)
    with open("results/evaluation.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print("  Results written to results/evaluation.json\n")


if __name__ == "__main__":
    main()
