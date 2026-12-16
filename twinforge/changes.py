"""
changes.py — Proposed-change model.

A `Change` is the thing a developer submits in a pull request: a new version of
a service plus a set of configuration deltas (a shrunk connection pool, a slower
DB call, an extra network hop, a bumped error rate, more replicas, ...). Applying
a Change to the baseline topology yields the *candidate* topology. Baseline and
candidate differ only by the change, which is exactly what makes a differential
comparison attributable to the change.

Changes also describe (via `.config`) what the change *touched*, which the
dependency engine uses to compute the blast radius.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from .topology import Service, Topology


@dataclass
class Change:
    target: str                      # the service being changed
    version: str = "v2"
    # multiplicative / additive deltas applied to the target service:
    service_ms_add: float = 0.0      # +ms to local processing (e.g. new logic)
    service_ms_mult: float = 1.0     # x local processing (e.g. slower code path)
    capacity_mult: float = 1.0       # x pool size (e.g. smaller connection pool)
    error_rate_add: float = 0.0      # +intrinsic error probability (e.g. a bug)
    # extra calls this version makes to an existing dependency (e.g. N+1 query):
    extra_calls: Dict[str, int] = field(default_factory=dict)
    description: str = ""

    def touched_config(self) -> List[str]:
        """Human-readable list of what the change modifies — for the report."""
        bits = []
        if self.service_ms_mult != 1.0:
            bits.append(f"processing x{self.service_ms_mult:g}")
        if self.service_ms_add:
            bits.append(f"processing +{self.service_ms_add:g}ms")
        if self.capacity_mult != 1.0:
            bits.append(f"pool x{self.capacity_mult:g}")
        if self.error_rate_add:
            bits.append(f"error rate +{self.error_rate_add:.3%}")
        for dep, n in self.extra_calls.items():
            bits.append(f"+{n} call(s) to {dep}")
        return bits or ["no behavioural delta"]

    def apply(self, baseline: Topology) -> Topology:
        """Return a candidate topology with this change applied."""
        cand = baseline.clone()
        cand.name = f"{baseline.name}:{self.target}@{self.version}"
        svc: Service = cand.services[self.target]
        svc.base_service_ms = svc.base_service_ms * self.service_ms_mult + self.service_ms_add
        svc.capacity = max(1, int(round(svc.capacity * self.capacity_mult)))
        svc.error_rate = min(1.0, svc.error_rate + self.error_rate_add)
        for dep in cand.dependencies:
            if dep.caller == self.target and dep.callee in self.extra_calls:
                dep.calls_per_request += self.extra_calls[dep.callee]
        return cand


# ----------------------------------------------------------------------------
# Named changes used by the flagship demo.
# ----------------------------------------------------------------------------

def payment_v2_regression() -> Change:
    """The demo's bad release: payment-service v2.0.

    Ships a slower DB code path (+a per-call latency bump), and — the real
    footgun — cuts the connection pool from 80 to 16. Under checkout load the
    pool saturates, payment workers block on postgres, and the regression
    cascades up through order-service to the gateway.
    """
    return Change(
        target="payment-service",
        version="v2.0",
        service_ms_add=5.0,      # the genuinely-new ledger logic costs a little
        capacity_mult=0.1,       # 80 -> 8 connections (the latent footgun)
        error_rate_add=0.0015,
        extra_calls={},
        description="payment-service v2.0: new ledger path, smaller DB pool",
    )


def payment_v2_fixed() -> Change:
    """The demo's corrected release: restore the pool, drop the extra query."""
    return Change(
        target="payment-service",
        version="v2.1",
        service_ms_add=5.0,      # the genuinely-new ledger logic is kept
        capacity_mult=1.0,       # pool restored to 80 (the fix)
        error_rate_add=0.0,
        extra_calls={},
        description="payment-service v2.1: ledger path kept, connection pool restored",
    )
