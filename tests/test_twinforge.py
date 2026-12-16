#!/usr/bin/env python3
"""
Lightweight test suite for TwinForge (no third-party dependencies).

Run:  python tests/test_twinforge.py
Exits non-zero if any check fails.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from twinforge.apps import ecommerce
from twinforge.changes import Change, payment_v2_fixed, payment_v2_regression
from twinforge.chaos import NetworkLatency
from twinforge.dependency import blast_radius, plan_experiments
from twinforge.des import Environment, Resource
from twinforge.differential import SLO, SimConfig, run_scenario, verify
from twinforge.gate import BLOCK, PROMOTE, decide
from twinforge.simulator import Simulator

_failures = []


def check(cond, msg):
    if cond:
        print(f"  ok   {msg}")
    else:
        print(f"  FAIL {msg}")
        _failures.append(msg)


def test_des_timeouts_order():
    env = Environment()
    fired = []
    env.process((lambda: (yield env.timeout(30, "c")))())
    env.process((lambda: (yield env.timeout(10, "a")))())
    env.process((lambda: (yield env.timeout(20, "b")))())
    # collect fire order via a watcher
    order = []
    for d, v in [(10, "a"), (20, "b"), (30, "c")]:
        pass
    # simpler: schedule three timeouts and record now
    env2 = Environment()
    seen = []
    def p(delay, tag):
        yield env2.timeout(delay)
        seen.append((env2.now, tag))
    env2.process(p(30, "c")); env2.process(p(10, "a")); env2.process(p(20, "b"))
    env2.run(100)
    check(seen == [(10, "a"), (20, "b"), (30, "c")], "DES fires events in time order")


def test_resource_capacity():
    env = Environment()
    res = env.resource(2)
    grants = []
    def worker(tag, hold):
        r = res.request()
        yield r
        grants.append((env.now, tag))
        yield env.timeout(hold)
        res.release()
    for i in range(4):
        env.process(worker(i, 10))
    env.run(100)
    # first two at t=0, next two at t=10 (capacity 2)
    times = sorted(t for t, _ in grants)
    check(times[:2] == [0, 0] and times[2:] == [10, 10], "Resource enforces capacity (queueing)")


def test_topology_graph():
    t = ecommerce()
    deps = t.transitive_dependencies("payment-service")
    check("postgres" in deps and "kafka" in deps, "payment transitively depends on postgres+kafka")
    dependents = t.transitive_dependents("payment-service")
    check("order-service" in dependents and "api-gateway" in dependents,
          "payment is depended on by order-service and api-gateway")
    check(t.entry_services() == ["api-gateway"], "api-gateway is the only entry service")


def test_blast_radius_and_selection():
    t = ecommerce()
    ch = payment_v2_regression()
    b = blast_radius(t, ch)
    check(b.target == "payment-service", "blast radius targets the changed service")
    check("inventory-service" not in b.affected,
          "inventory-service is outside the payment blast radius")
    dep = plan_experiments(t, ch, "dependency_aware")
    exh = plan_experiments(t, ch, "exhaustive")
    check(len(dep.faults) < len(exh.faults),
          "dependency-aware selects fewer experiments than exhaustive")


def test_change_apply():
    t = ecommerce()
    ch = payment_v2_regression()
    cand = ch.apply(t)
    check(cand.services["payment-service"].capacity < t.services["payment-service"].capacity,
          "regression change shrinks payment pool")
    check(t.services["payment-service"].capacity == 80,
          "applying a change does not mutate the baseline")


def test_baseline_healthy():
    t = ecommerce()
    r = Simulator(t, rps=150, duration_s=8, seed=1, warmup_s=2).run()
    check(r.error_rate < 0.02, f"baseline error rate healthy ({r.error_rate:.3%})")
    check(r.p95_ms < 300, f"baseline p95 healthy ({r.p95_ms:.0f}ms)")


def test_flagship_regression_detected():
    t = ecommerce()
    cfg = SimConfig(rps=150, duration_s=10, warmup_s=2, seed=1)
    cand = payment_v2_regression().apply(t)
    cr = run_scenario(t, cand, [NetworkLatency("payment-service", 300.0)], cfg, SLO())
    check(not cr.baseline_unstable, "baseline stays healthy under 300ms payment latency")
    check(cr.candidate["error_rate"] > 0.5 and cr.regression,
          f"candidate collapses and is flagged (err {cr.candidate['error_rate']:.0%})")


def test_fix_promotes():
    t = ecommerce()
    cfg = SimConfig(rps=150, duration_s=10, warmup_s=2, seed=1)
    cand = payment_v2_fixed().apply(t)
    cr = run_scenario(t, cand, [NetworkLatency("payment-service", 300.0)], cfg, SLO())
    check(not cr.regression, "corrected candidate is not a regression under the same fault")


def test_gate_verdicts():
    t = ecommerce()
    cfg = SimConfig(rps=150, duration_s=9, warmup_s=2, seed=1)
    # regression -> BLOCK
    ch = payment_v2_regression()
    plan = plan_experiments(t, ch, "dependency_aware")
    rep = verify(t, ch.apply(t), plan, cfg, SLO(), ch.description, parallel=False)
    check(decide(rep, t).verdict == BLOCK, "gate BLOCKs the pool-cut regression")
    # benign -> PROMOTE
    benign = Change("auth-service", service_ms_add=2.0, description="benign")
    planb = plan_experiments(t, benign, "dependency_aware")
    repb = verify(t, benign.apply(t), planb, cfg, SLO(), benign.description, parallel=False)
    check(decide(repb, t).verdict == PROMOTE, "gate PROMOTEs the benign change")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    print(f"Running {len(tests)} test groups...\n")
    for t in tests:
        print(t.__name__)
        t()
    print()
    if _failures:
        print(f"{len(_failures)} check(s) FAILED")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
