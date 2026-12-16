"""
simulator.py — The digital-twin runtime.

Given a `Topology`, a workload (requests/second), a duration, and an optional set
of injected faults, this simulates every request as it traverses the service
call graph and records end-to-end latency and success/failure. It is the shared
execution substrate for both the baseline and candidate environments.

Modelling choices that make the numbers meaningful:

* Thread-per-request / blocking calls. A service acquires one of its finite
  slots and *holds it* for its own processing time plus the time spent waiting
  on all downstream calls. This is why a slow datastore exhausts its callers'
  pools and the latency cascades upward — the behaviour differential
  verification is designed to catch.

* Deadlines. Each request carries a deadline. Acquiring a slot races against the
  remaining deadline; if the queue wait would blow the deadline, the call fails
  with a timeout. Saturation therefore produces real errors, not just latency.

* Stochastic service times. Local processing time is drawn from a lognormal
  distribution around each service's mean, so percentiles (p95/p99) are
  meaningful rather than degenerate.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .des import Environment, Resource
from .topology import Topology

OK = 0
FAIL = 1


@dataclass
class RequestRecord:
    journey: str
    start: float
    latency_ms: float
    ok: bool
    failure: Optional[str] = None


@dataclass
class ServiceStats:
    requests: int = 0
    errors: int = 0
    busy_time_ms: float = 0.0
    peak_queue: int = 0
    queue_events: int = 0


@dataclass
class SimResult:
    """Aggregated, comparable output of one twin run."""

    completed: int = 0
    succeeded: int = 0
    failed: int = 0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    p99_ms: float = 0.0
    mean_ms: float = 0.0
    throughput_rps: float = 0.0
    error_rate: float = 0.0
    per_service: Dict[str, dict] = field(default_factory=dict)
    per_journey: Dict[str, dict] = field(default_factory=dict)
    duration_s: float = 0.0

    def as_dict(self) -> dict:
        return {
            "completed": self.completed,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "p50_ms": round(self.p50_ms, 2),
            "p95_ms": round(self.p95_ms, 2),
            "p99_ms": round(self.p99_ms, 2),
            "mean_ms": round(self.mean_ms, 2),
            "throughput_rps": round(self.throughput_rps, 2),
            "error_rate": round(self.error_rate, 5),
            "duration_s": round(self.duration_s, 2),
            "per_service": self.per_service,
            "per_journey": self.per_journey,
        }


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * pct
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return sorted_vals[int(k)]
    return sorted_vals[lo] * (hi - k) + sorted_vals[hi] * (k - lo)


class Simulator:
    """Runs one topology under one workload, with optional injected faults."""

    def __init__(
        self,
        topology: Topology,
        rps: float,
        duration_s: float = 60.0,
        faults: Optional[List] = None,
        seed: int = 0,
        warmup_s: float = 5.0,
    ) -> None:
        self.topo = topology
        self.rps = rps
        self.duration_s = duration_s
        self.warmup_s = warmup_s
        self.faults = faults or []
        self.rng = random.Random(seed)
        self.env = Environment()
        self.resources: Dict[str, Resource] = {}
        self.stats: Dict[str, ServiceStats] = {}
        self.records: List[RequestRecord] = []
        # Per-service dynamic overrides applied by faults (added latency, error).
        self.extra_latency_ms: Dict[str, float] = {}
        self.extra_error: Dict[str, float] = {}

    # --- setup -----------------------------------------------------------
    def _build(self) -> None:
        for name, svc in self.topo.services.items():
            self.resources[name] = self.env.resource(svc.capacity)
            self.stats[name] = ServiceStats()
            self.extra_latency_ms[name] = 0.0
            self.extra_error[name] = 0.0

    def _sample_service_time(self, name: str) -> float:
        svc = self.topo.services[name]
        mean = max(0.01, svc.base_service_ms + self.extra_latency_ms[name])
        cv = max(0.0, svc.service_cv)
        if cv <= 1e-6:
            return mean
        # Lognormal with the requested mean and coefficient of variation.
        sigma2 = math.log(1.0 + cv * cv)
        mu = math.log(mean) - 0.5 * sigma2
        return self.rng.lognormvariate(mu, math.sqrt(sigma2))

    # --- the call tree ---------------------------------------------------
    def _call(self, name: str, deadline: float, trace: dict):
        """Generator: execute one call to `name`, returning OK/FAIL via trace."""
        res = self.resources[name]
        st = self.stats[name]
        st.requests += 1

        remaining = deadline - self.env.now
        if remaining <= 0:
            st.errors += 1
            trace["failure"] = trace.get("failure") or f"deadline@{name}"
            return FAIL

        # Acquire a slot, racing the request against the remaining deadline.
        req = res.request()
        was_queued = res.count > res.capacity or len(res._waiters) > 0
        to = self.env.timeout(remaining)
        yield self.env.any_of([req, to])

        if not req.triggered:
            res.cancel(req)
            st.errors += 1
            st.queue_events += 1
            trace["failure"] = trace.get("failure") or f"timeout_pool@{name}"
            return FAIL

        if was_queued:
            st.queue_events += 1
        st.peak_queue = max(st.peak_queue, res.peak_queue)

        acquired_at = self.env.now
        status = OK
        try:
            # Local processing.
            proc = self._sample_service_time(name)
            yield self.env.timeout(proc)

            # Downstream calls (made while still holding our own slot).
            for dep in self.topo.downstream(name):
                for _ in range(dep.calls_per_request):
                    if self.env.now > deadline:
                        trace["failure"] = trace.get("failure") or f"deadline@{name}"
                        status = FAIL
                        break
                    sub = yield from self._call(dep.callee, deadline, trace)
                    if sub == FAIL and not dep.optional:
                        status = FAIL
                        break
                if status == FAIL:
                    break

            # Intrinsic / injected local error.
            err_p = self.topo.services[name].error_rate + self.extra_error[name]
            if status == OK and err_p > 0 and self.rng.random() < err_p:
                status = FAIL
                trace["failure"] = trace.get("failure") or f"error@{name}"

            if self.env.now > deadline and status == OK:
                status = FAIL
                trace["failure"] = trace.get("failure") or f"deadline@{name}"
        finally:
            st.busy_time_ms += self.env.now - acquired_at
            res.release()

        if status == FAIL:
            st.errors += 1
        return status

    def _request(self, journey):
        start = self.env.now
        deadline = start + journey.timeout_ms
        trace: dict = {}
        status = yield from self._call(journey.entry, deadline, trace)
        latency = self.env.now - start
        if start >= self.warmup_s * 1000.0:  # drop warmup requests from metrics
            self.records.append(
                RequestRecord(
                    journey=journey.name,
                    start=start,
                    latency_ms=latency,
                    ok=(status == OK),
                    failure=trace.get("failure"),
                )
            )

    # --- arrivals + fault scheduling ------------------------------------
    def _arrivals(self):
        journeys = self.topo.journeys
        weights = [j.weight for j in journeys]
        total_w = sum(weights)
        end = self.duration_s * 1000.0  # work in ms
        while self.env.now < end:
            gap = self.rng.expovariate(self.rps / 1000.0)  # ms between arrivals
            yield self.env.timeout(gap)
            if self.env.now >= end:
                break
            r = self.rng.random() * total_w
            acc = 0.0
            chosen = journeys[-1]
            for j, w in zip(journeys, weights):
                acc += w
                if r <= acc:
                    chosen = j
                    break
            self.env.process(self._request(chosen))

    def _schedule_faults(self) -> None:
        for fault in self.faults:
            fault.schedule(self)

    # --- run + aggregate -------------------------------------------------
    def run(self) -> SimResult:
        self._build()
        self._schedule_faults()
        self.env.process(self._arrivals())
        # Run a little past the arrival window to drain in-flight requests.
        self.env.run(until=(self.duration_s * 1000.0) + 5000.0)
        return self._aggregate()

    def _aggregate(self) -> SimResult:
        res = SimResult()
        res.duration_s = max(1e-6, self.duration_s - self.warmup_s)
        lat_ok = sorted(r.latency_ms for r in self.records if r.ok)
        res.completed = len(self.records)
        res.succeeded = sum(1 for r in self.records if r.ok)
        res.failed = res.completed - res.succeeded
        res.error_rate = (res.failed / res.completed) if res.completed else 0.0
        res.throughput_rps = res.succeeded / res.duration_s

        lat_all = sorted(r.latency_ms for r in self.records)
        if lat_all:
            res.p50_ms = _percentile(lat_all, 0.50)
            res.p95_ms = _percentile(lat_all, 0.95)
            res.p99_ms = _percentile(lat_all, 0.99)
            res.mean_ms = statistics.fmean(lat_all)

        for name, st in self.stats.items():
            util = (st.busy_time_ms / (res.duration_s * 1000.0)) / max(
                1, self.topo.services[name].capacity
            )
            res.per_service[name] = {
                "requests": st.requests,
                "errors": st.errors,
                "error_rate": round(st.errors / st.requests, 5) if st.requests else 0.0,
                "utilization": round(min(util, 1.0), 3),
                "peak_queue": st.peak_queue,
                "queue_events": st.queue_events,
            }

        by_journey: Dict[str, List[RequestRecord]] = {}
        for r in self.records:
            by_journey.setdefault(r.journey, []).append(r)
        for jn, recs in by_journey.items():
            oks = sorted(r.latency_ms for r in recs)
            fails = sum(1 for r in recs if not r.ok)
            res.per_journey[jn] = {
                "count": len(recs),
                "error_rate": round(fails / len(recs), 5) if recs else 0.0,
                "p95_ms": round(_percentile(oks, 0.95), 2),
            }
        return res
