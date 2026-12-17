# TwinForge

[![TwinForge CI](https://github.com/shaswatk45/TwinForge/actions/workflows/twinforge-ci.yml/badge.svg?event=push)](https://github.com/shaswatk45/TwinForge/actions/workflows/twinforge-ci.yml)

**A production-grade digital twin for predicting, testing and preventing infrastructure failures before deployment.**

> *Test in the Twin. Trust in Production.*

TwinForge builds an isolated, virtual replica — a **digital twin** — of a
distributed microservices application, replays representative traffic against it,
subjects it to controlled failure experiments, and compares a proposed
infrastructure/application change against the current production baseline. It
produces an **explainable release verdict** — *promote*, *promote with caution*,
or *block* — backed by measured evidence, **before the change ever reaches
production.**

It answers one question: *will this change be safe in production?* — not by
hoping staging behaves like prod, but by **measuring** it on a twin.

---

## The central research contribution

### Dependency-Aware Differential Infrastructure Verification

Most release-safety tooling either (a) runs the same generic load/chaos suite
regardless of what changed, or (b) checks a change in isolation with no notion of
how it ripples through the system. TwinForge does neither. Given a proposed
change it:

1. **Computes the change's blast radius** from the live dependency graph — the
   changed service, everything it transitively *depends on* (a slow or failing
   dependency hurts it), and everything that transitively *depends on it* (its
   degradation propagates upward).
2. **Selects only the failure experiments inside that blast radius**, instead of
   perturbing every service blindly.
3. **Runs each experiment differentially** — baseline twin vs candidate twin,
   under an identical workload and random seed — so every measured difference is
   *attributable to the change*.
4. **Scores a release-safety verdict** from the measured evidence, excluding
   experiments where the baseline itself fails (those say nothing about the
   change).

The claim, and the thing the evaluation measures, is that **dependency-aware
selection reaches the same verdicts as exhaustive chaos testing while running
far fewer experiments** — catching the regressions, passing the benign changes,
at lower cost.

---

## What makes it work: a real simulator, not a mock

The twin is a **discrete-event simulation** (hand-written, dependency-free — see
[`twinforge/des.py`](twinforge/des.py)). Every request is simulated as it
traverses the service call graph:

- Services have **finite concurrency** (worker threads / connection pools).
- Calls are **blocking / thread-per-request**: a service holds one of its slots
  for its own processing time *plus* the time spent waiting on everything
  downstream. This is why a slow datastore exhausts its callers' pools and
  latency **cascades upward** — the exact behaviour differential verification is
  built to catch.
- Requests carry **deadlines**; when queueing blows the deadline the request
  **fails**, so saturation produces real errors, not just latency.
- Processing times are **stochastic** (lognormal), so p95/p99 are meaningful.

Nothing in the results is hard-coded — every latency, error rate and verdict is
measured from this simulation.

---

## The five engines

| Module | File | Role |
|---|---|---|
| **A · Infrastructure Digital Twin** | [`topology.py`](twinforge/topology.py), [`apps.py`](twinforge/apps.py) | Reconstructs the application as a service dependency graph with resource/perf characteristics. |
| **B · Traffic Replay** | [`simulator.py`](twinforge/simulator.py) | Replays representative user journeys (browse / add-to-cart / checkout) against baseline and candidate twins. |
| **C · Chaos Experiment** | [`chaos.py`](twinforge/chaos.py) | Injects network latency, connection-pool exhaustion, pod kills, CPU pressure and dependency outages. |
| **D · Differential Verification** | [`differential.py`](twinforge/differential.py) | Runs baseline vs candidate under each experiment; quantifies latency inflation, extra errors, lost throughput and SLO breaches. |
| **E · Intelligent Release Gate** | [`gate.py`](twinforge/gate.py) | Turns the evidence into a transparent safety score and an explainable PROMOTE / CAUTION / BLOCK verdict with recommended fixes. |

Dependency-aware experiment selection lives in
[`dependency.py`](twinforge/dependency.py); the end-to-end workflow in
[`pipeline.py`](twinforge/pipeline.py).

---

## TwinForge Console (web app)

An interactive release-verification console, served by a stdlib-only Python
API server; the frontend is vanilla ES modules with no build step and works
offline.

```bash
python app.py                 # -> http://localhost:8000
python app.py --port 9000     # or: python -m twinforge.cli serve --port 9000
```

- **Verify a change** — pick a pull request (or set your own pool / latency /
  error-rate change), see its blast radius on the live service graph, and run
  it. Each experiment streams into the chaos matrix as it finishes
  (Server-Sent Events, parallel worker processes). The release gate gives a
  safety score, a PROMOTE / CAUTION / BLOCK verdict, evidence and recommended
  fixes. Click any cell to compare baseline and candidate on that experiment.
- **Apply the fix & re-verify** — one click re-runs the same experiments on
  the fixed version (payment v2.0 BLOCK 0/100 → v2.1 PROMOTE 100/100).
- **Run history** — every run is saved to `results/runs/`; tick two to
  compare them side by side.
- **Research results** — the labelled-benchmark metrics, confusion matrix and
  experiments saved per change (needs `python evaluate.py` run once).
- **How it works** — the method, the gate formula and the twin.

API: `GET /api/topology · /api/presets · /api/runs · /api/runs/<id> ·
/api/runs/<id>/events (SSE) · /api/evaluation`, `POST /api/plan · /api/runs`.

---

## Docker

The console ships as a small image (`python:3.12-slim`, ~180 MB, runs as a
non-root user, with a container health check):

```bash
docker compose up --build          # -> http://localhost:8000
# or
docker build -t twinforge .
docker run -p 8000:8000 twinforge
```

`docker compose` mounts `./results` so run history survives restarts and the
Research page can read `results/evaluation.json`.

---

## CI/CD release gate (GitHub Actions)

`.github/workflows/twinforge-ci.yml` runs TwinForge as a real pipeline gate on
every push and pull request:

```
unit tests ──┬── gate self-check   (payment v2.0 must be BLOCKED, else fail)
             └── release gate      (twinforge verify on the proposed change)
                        │
                        └── Docker build + smoke test   (only if PROMOTE)
```

- **Release gate:** `python -m twinforge.cli verify --change <change> --json`
  exits non-zero on BLOCK, which fails the pipeline and skips the Docker stage,
  so a risky change never gets an image built. The verdict, safety score,
  evidence and fixes are written to the run's summary page, and
  `verify.json` is uploaded as an artifact.
- **Gate self-check:** proves the gate still catches a known regression, so a
  broken gate cannot silently promote everything.
- **Docker stage:** builds the image, waits for the health check, then
  `ci/smoke_test.py` drives the API and runs a full verification inside the
  container.
- **Try it:** Actions tab → *TwinForge CI* → *Run workflow*, pick
  `payment_v2` (pipeline goes red: BLOCK, Docker skipped) or `payment_fix`
  (green: PROMOTE, image built and tested).

---

## Quick start

No installation, no dependencies — Python 3.10+ standard library only.

```bash
# 0. The interactive console
python app.py                       # -> http://localhost:8000

# 1. The flagship demonstration (the full storyline, with measured numbers)
python demo.py

# 2. The research evaluation (labelled benchmark -> the metrics table)
python evaluate.py          # add --fast for shorter sims

# 3. Build the self-contained visual report
python -m twinforge.cli dashboard   # -> results/dashboard.html (open in a browser)

# 4. Verify a single change (usable as a CI gate: non-zero exit = do not ship)
python -m twinforge.cli verify --change payment_v2

# 5. Tests
python tests/test_twinforge.py
```

---

## The flagship scenario

An 8-service e-commerce application — *api-gateway, auth, order, payment,
inventory, PostgreSQL, Redis, Kafka*. A developer proposes **payment-service
v2.0**: a new ledger code path that also cuts the service's DB connection pool
from **80 to 8**.

1. **Steady state:** the candidate looks only ~8% slower — it would sail through
   staging and ship.
2. **Dependency-aware chaos:** TwinForge injects a realistic 300 ms latency on
   the payment path (a slow DB / noisy neighbour).
3. **Differential result (measured):**

   | | p95 latency | error rate | throughput |
   |---|---|---|---|
   | baseline (pool 80) | **~720 ms** | **~0.3 %** | ~150 rps |
   | candidate (pool 8) | **~2300 ms** | **~96 %** | ~5 rps |

   The baseline absorbs the latency; the candidate's tiny pool saturates,
   payment workers block, and checkout collapses.
4. **Release gate: `BLOCK`**, with the root cause (payment connection-pool
   exhaustion) and the fix (restore the pool / add replicas).
5. **The fix (v2.1, pool restored):** rerun the same experiments → the candidate
   now tracks the baseline → **`PROMOTE`**. Canary proceeds.

A latent, load-dependent fragility is caught in a disposable twin instead of a
3 a.m. production incident.

---

## Research evaluation

`evaluate.py` builds a labelled benchmark of proposed changes — half genuine
regressions (a request-path service's pool cut ~8×), half benign (a small
latency bump with capacity intact, or a capacity increase) — and measures both
the detection quality and the value of dependency awareness. Representative
measured results (`results/evaluation.json`):

| Metric | Result |
|---|---|
| Regression detection rate (recall) | **100 %** (5/5) |
| False-positive rate | **0 %** (0/5) |
| Verdict parity with exhaustive testing | **100 %** |
| Experiments avoided vs exhaustive | **~37 %** |
| Infra cost reduction vs exhaustive | **~37 %** |
| Mean time-to-detect | a few seconds |

**Interpretation:** dependency-aware selection catches every regression and
passes every benign change — the *same verdicts* exhaustive chaos testing
reaches — while running roughly a third fewer experiments.

(Exact numbers depend on the workload/seed; the harness measures them from the
simulator on each run. A full run takes a couple of minutes.)

---

## Project layout

```
twinforge/
  twinforge/
    des.py           # dependency-free discrete-event simulation core
    topology.py      # the digital-twin graph model (Module A)
    apps.py          # the 8-service e-commerce reference application
    simulator.py     # the twin runtime: traffic replay + queueing (Module B)
    chaos.py         # fault library + injection (Module C)
    changes.py       # proposed-change model (baseline -> candidate)
    dependency.py    # blast radius + dependency-aware experiment selection
    differential.py  # baseline-vs-candidate comparison + SLOs (Module D)
    gate.py          # release-safety score + verdict (Module E)
    pipeline.py      # end-to-end workflow + cost model
    server.py        # console API server (JSON + Server-Sent Events)
    cli.py           # command-line interface
  web/               # console frontend (index.html, css/, js/ ES modules)
  app.py             # starts the console
  Dockerfile         # container image (python:3.12-slim, non-root, health check)
  docker-compose.yml # one-command local run
  .github/workflows/ # CI: tests -> release gate -> Docker build + smoke test
  ci/                # gate report + container smoke test used by CI
  demo.py            # flagship demonstration
  evaluate.py        # research evaluation harness
  dashboard/
    template.html    # self-contained HTML report (filled by the CLI)
  tests/
    test_twinforge.py
```

---

## Design decision: simulation twin vs. live cloud

TwinForge's twin is a **high-fidelity simulation**, not a cloned production
cloud. This is deliberate and, for the research question, the stronger choice:

- A simulated twin is **reproducible** (seeded), **cheap**, and lets the
  evaluation run *hundreds* of controlled experiments to produce real,
  comparable metrics — impossible with a live cloud on a project budget.
- The contribution being evaluated is the **verification method**
  (dependency-aware differential analysis), which is independent of whether the
  twin underneath is a simulator or live infrastructure.

### Production deployment path (engineering roadmap)

The same architecture maps directly onto a production system. The intended
production stack: **Java 21 / Spring Boot + Spring Cloud** services, orchestrated
on **Kubernetes** with **Terraform**-provisioned isolated replicas; traffic
replay via **k6 / Locust**; chaos via **LitmusChaos**; observability via
**Prometheus / Grafana / OpenTelemetry**; delivery via **GitHub Actions / Helm**
with canary + automatic rollback. In that deployment, TwinForge's simulator is
replaced by a provisioned replica namespace and the engines read real telemetry
— the dependency-aware differential verification logic is unchanged.

---

## License

Built as a final-year / portfolio engineering project. Use freely.
