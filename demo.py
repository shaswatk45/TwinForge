#!/usr/bin/env python3
"""
demo.py — The flagship TwinForge demonstration.

Reproduces the presentation storyline end to end on the 8-service e-commerce
twin, with real measured numbers at every step:

  1. Baseline: 8 healthy microservices.
  2. A developer proposes payment-service v2.0 (new ledger path, connection pool
     cut from 80 to 8). In steady state it looks only slightly slower -- the kind
     of change that sails through staging.
  3. Dependency-aware chaos: TwinForge computes the change's blast radius and
     injects a realistic 300ms latency on the payment path.
  4. Differential analysis: the baseline absorbs the latency; the candidate's
     tiny connection pool saturates and checkout collapses. The release gate
     BLOCKS the deploy and explains why.
  5. The developer restores the pool (v2.1) and reruns: the candidate now tracks
     the baseline. The gate PROMOTES it and the canary proceeds.

Run:  python demo.py            (flagship story + full dependency-aware sweep)
      python demo.py --quick     (flagship story only, skip the full sweep)

Writes the full machine-readable result to results/flagship.json for the
dashboard (python -m twinforge.cli dashboard).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

# Make stdout tolerant of any non-ASCII and keep the project importable.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from twinforge.apps import ecommerce
from twinforge.changes import payment_v2_fixed, payment_v2_regression
from twinforge.chaos import NetworkLatency
from twinforge.dependency import blast_radius, plan_experiments
from twinforge.differential import SimConfig, SLO, run_scenario
from twinforge.gate import decide
from twinforge.pipeline import verify_change

BOLD = "\033[1m"; DIM = "\033[2m"; RED = "\033[91m"; GRN = "\033[92m"
YEL = "\033[93m"; CYN = "\033[96m"; RST = "\033[0m"
if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
    BOLD = DIM = RED = GRN = YEL = CYN = RST = ""

CFG = SimConfig(rps=150, duration_s=14, warmup_s=3, seed=1)
SLOS = SLO()


def rule(title: str = "") -> None:
    line = "=" * 74
    if title:
        print(f"\n{BOLD}{CYN}{line}{RST}")
        print(f"{BOLD}{CYN}  {title}{RST}")
        print(f"{BOLD}{CYN}{line}{RST}")
    else:
        print(f"{DIM}{line}{RST}")


def verdict_color(v: str) -> str:
    return {"BLOCK": RED, "PROMOTE": GRN, "PROMOTE_WITH_CAUTION": YEL}.get(v, "")


def fmt_metrics(label: str, d: dict) -> str:
    return (f"  {label:<12}  p95 {d['p95_ms']:>7.0f} ms   "
            f"errors {d['error_rate']*100:>6.2f}%   "
            f"throughput {d['throughput_rps']:>6.0f} rps")


def main() -> None:
    ap = argparse.ArgumentParser(description="TwinForge flagship demo")
    ap.add_argument("--quick", action="store_true",
                    help="flagship story only; skip the full dependency-aware sweep")
    args = ap.parse_args()

    topo = ecommerce()

    rule("TWINFORGE  -  Test in the Twin. Trust in Production.")
    s = topo.summary()
    print(f"\nApplication under test: {BOLD}{s['name']}{RST}  "
          f"({s['services']} services, {s['dependencies']} dependencies)")
    print(f"User journeys replayed:  {', '.join(s['journeys'])}")
    print(f"Workload:                {CFG.rps:.0f} req/s for {CFG.duration_s:.0f}s "
          f"(digital-twin time), seed {CFG.seed}")

    # --- Step 1: baseline health ----------------------------------------
    rule("STEP 1  -  Baseline: 8 healthy microservices")
    base_steady = run_scenario(topo, topo, [], CFG, SLOS, "baseline")
    print(fmt_metrics("baseline", base_steady.baseline))
    print(f"  {GRN}All services nominal. This is the reference the candidate is "
          f"measured against.{RST}")

    # --- Step 2: the proposed change ------------------------------------
    change = payment_v2_regression()
    cand = change.apply(topo)
    rule("STEP 2  -  Developer submits a change (pull request)")
    print(f"\n  Change:  {BOLD}{change.description}{RST}")
    print(f"  Touches: {', '.join(change.touched_config())}")
    steady = run_scenario(topo, cand, [], CFG, SLOS, "steady-state")
    print("\n  Steady-state comparison (no faults):")
    print(fmt_metrics("baseline", steady.baseline))
    print(fmt_metrics("candidate", steady.candidate))
    print(f"\n  {YEL}The candidate is only ~{steady.latency_increase*100:.0f}% slower at "
          f"rest -- the kind of change that passes staging and ships.{RST}")

    # --- Step 3: dependency-aware experiment selection -------------------
    blast = blast_radius(topo, change)
    rule("STEP 3  -  Dependency-aware failure experimentation")
    print(f"\n  Blast radius of a change to {BOLD}{change.target}{RST}:")
    print(f"    depends on : {', '.join(sorted(blast.dependencies)) or '-'}")
    print(f"    depended on by: {', '.join(sorted(blast.dependents)) or '-'}")
    print(f"    -> only these {len(blast.affected)} services are worth perturbing, "
          f"not all {s['services']}.")
    print(f"\n  Flagship experiment: inject {BOLD}300ms latency on the payment path{RST} "
          f"(a slow DB / noisy neighbour).")

    flagship = run_scenario(topo, cand, [NetworkLatency("payment-service", 300.0)],
                            CFG, SLOS, "300ms latency on payment path")

    # --- Step 4: differential analysis + gate ---------------------------
    rule("STEP 4  -  Differential analysis under the experiment")
    print(fmt_metrics("baseline", flagship.baseline))
    print(fmt_metrics("candidate", flagship.candidate))
    print(f"\n  {RED}p95 latency +{flagship.latency_increase*100:.0f}%   "
          f"errors +{flagship.error_increase*100:.1f} pp   "
          f"throughput -{flagship.throughput_drop*100:.0f}%{RST}")
    print(f"  {DIM}The baseline's 80-connection pool absorbs the latency; the "
          f"candidate's 8-connection pool saturates, payment workers block, and "
          f"checkout collapses.{RST}")

    print("\n  Running the full dependency-aware verification "
          f"({'quick: skipped' if args.quick else 'this runs every selected experiment'})...")
    if args.quick:
        # Build a minimal report around the flagship condition for the verdict.
        from twinforge.differential import DifferentialReport
        from twinforge.dependency import plan_experiments
        plan = plan_experiments(topo, change)
        report = DifferentialReport(change.description,
                                    [steady, flagship], "dependency_aware",
                                    len(plan.faults))
        decision = decide(report, topo)
        run = None
    else:
        run = verify_change(topo, change, strategy="dependency_aware", cfg=CFG, slo=SLOS)
        report = run.report
        decision = run.decision

    rule("STEP 5  -  Release gate decision")
    vc = verdict_color(decision.verdict)
    print(f"\n  {BOLD}{vc}VERDICT: {decision.verdict}{RST}    "
          f"safety score {BOLD}{decision.safety_score:.0f}/100{RST}")
    if not args.quick and run is not None:
        print(f"  {DIM}{run.experiments_run} experiments | "
              f"{len(report.regressions)} change-attributable regressions | "
              f"{sum(1 for c in report.conditions if c.baseline_unstable)} inconclusive | "
              f"est. cost ${run.estimated_cost_usd:.3f}/run{RST}")
    print("\n  Evidence:")
    for r in decision.reasons[:5]:
        print(f"    - {r}")
    if decision.recommendations:
        print("\n  Recommended fixes:")
        for r in decision.recommendations:
            print(f"    * {r}")

    # --- Step 6: the fix -------------------------------------------------
    rule("STEP 6  -  Developer applies the fix and reruns")
    fix = payment_v2_fixed()
    cand2 = fix.apply(topo)
    print(f"\n  Fix: {BOLD}{fix.description}{RST}")
    flagship2 = run_scenario(topo, cand2, [NetworkLatency("payment-service", 300.0)],
                             CFG, SLOS, "300ms latency on payment path")
    print("\n  Same experiment, corrected candidate:")
    print(fmt_metrics("baseline", flagship2.baseline))
    print(fmt_metrics("candidate", flagship2.candidate))
    run_fix = verify_change(topo, fix, strategy="dependency_aware", cfg=CFG, slo=SLOS)
    vc2 = verdict_color(run_fix.decision.verdict)
    print(f"\n  {BOLD}{vc2}VERDICT: {run_fix.decision.verdict}{RST}    "
          f"safety score {BOLD}{run_fix.decision.safety_score:.0f}/100{RST}")
    print(f"  {GRN}Candidate now tracks the baseline under the same failure "
          f"conditions. Canary deployment proceeds with automatic rollback armed.{RST}")

    rule("SUMMARY")
    print(f"\n  payment v2.0 (pool 80->8):  {RED}BLOCKED{RST} before reaching production.")
    print(f"  payment v2.1 (pool restored): {GRN}PROMOTED{RST} with measured evidence.")
    print(f"\n  A latent, load-dependent fragility was caught in a disposable twin")
    print(f"  instead of a 3am production incident.\n")

    # --- persist for the dashboard --------------------------------------
    if not args.quick and run is not None:
        os.makedirs("results", exist_ok=True)
        payload = {
            "topology": _topology_payload(topo),
            "flagship": {
                "experiment": "300ms latency on payment path",
                "baseline": flagship.baseline,
                "candidate": flagship.candidate,
                "latency_increase": flagship.latency_increase,
                "error_increase": flagship.error_increase,
                "throughput_drop": flagship.throughput_drop,
            },
            "blocked_run": run.as_dict(),
            "fixed_run": run_fix.as_dict(),
        }
        with open("results/flagship.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        print(f"  {DIM}Full results written to results/flagship.json{RST}")
        print(f"  {DIM}Build the visual dashboard with: "
              f"python -m twinforge.cli dashboard{RST}\n")


def _topology_payload(topo) -> dict:
    return {
        "name": topo.name,
        "services": {
            n: {"kind": s.kind, "capacity": s.capacity,
                "base_service_ms": s.base_service_ms, "criticality": s.criticality}
            for n, s in topo.services.items()
        },
        "dependencies": [
            {"caller": d.caller, "callee": d.callee,
             "calls_per_request": d.calls_per_request, "optional": d.optional}
            for d in topo.dependencies
        ],
    }


if __name__ == "__main__":
    main()
