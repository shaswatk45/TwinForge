"""
server.py — TwinForge Console: HTTP API + web frontend.

A small, dependency-free web server (Python stdlib only) that exposes the
TwinForge engines as a JSON API and serves the single-page console in web/.

    python -m twinforge.cli serve            # http://localhost:8000

API
    GET  /api/topology              services, dependencies, journeys, fault catalogue
    GET  /api/presets               ready-made proposed changes for the demo
    POST /api/plan                  blast radius + experiment plan for a change (no run)
    POST /api/runs                  start a verification run, returns {id}
    GET  /api/runs                  run history (newest first)
    GET  /api/runs/<id>             full result of one run
    GET  /api/runs/<id>/events      Server-Sent Events: plan, condition..., done | failed
    GET  /api/evaluation            research evaluation (results/evaluation.json)

Experiments run in a shared process pool and stream back one by one as they
finish, so the console shows the verification happening live.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import mimetypes
import os
import threading
import time
import uuid
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional
from urllib.parse import urlparse

from .apps import get_app
from .changes import Change
from .chaos import FAULT_LIBRARY
from .dependency import plan_experiments
from .differential import DifferentialReport, SLO, SimConfig, _task
from .gate import GatePolicy, decide
from .pipeline import COST_PER_TWIN_SECOND

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
WEB_DIR = os.path.join(ROOT, "web")
RESULTS_DIR = os.path.join(ROOT, "results")
RUNS_DIR = os.path.join(RESULTS_DIR, "runs")

APP_NAME = "ecommerce"

PRESETS = [
    {
        "id": "payment_v2",
        "title": "payment-service v2.0",
        "subtitle": "New ledger path, DB pool cut 80 → 8",
        "expect": "regression",
        "change": dict(target="payment-service", version="v2.0", service_ms_add=5.0,
                       capacity_mult=0.1, error_rate_add=0.0015,
                       description="payment-service v2.0: new ledger path, smaller DB pool"),
    },
    {
        "id": "payment_fix",
        "title": "payment-service v2.1",
        "subtitle": "Ledger path kept, pool restored to 80",
        "expect": "safe",
        "change": dict(target="payment-service", version="v2.1", service_ms_add=5.0,
                       capacity_mult=1.0, error_rate_add=0.0,
                       description="payment-service v2.1: ledger path kept, connection pool restored"),
    },
    {
        "id": "order_pool",
        "title": "order-service v3.4",
        "subtitle": "Thread pool cut ~8x to save memory",
        "expect": "regression",
        "change": dict(target="order-service", version="v3.4", service_ms_add=4.0,
                       capacity_mult=0.12, error_rate_add=0.001,
                       description="order-service v3.4: worker pool cut ~8x"),
    },
    {
        "id": "inventory_scale",
        "title": "inventory-service v1.9",
        "subtitle": "30% more replicas",
        "expect": "safe",
        "change": dict(target="inventory-service", version="v1.9", service_ms_add=0.0,
                       capacity_mult=1.3, error_rate_add=0.0,
                       description="inventory-service v1.9: capacity increased 30%"),
    },
    {
        "id": "auth_minor",
        "title": "auth-service v5.2",
        "subtitle": "Extra token check, +2 ms",
        "expect": "safe",
        "change": dict(target="auth-service", version="v5.2", service_ms_add=2.0,
                       capacity_mult=1.0, error_rate_add=0.0,
                       description="auth-service v5.2: extra token validation (+2ms)"),
    },
]

_POOL: Optional[cf.ProcessPoolExecutor] = None
_POOL_LOCK = threading.Lock()


def _pool() -> cf.ProcessPoolExecutor:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = cf.ProcessPoolExecutor(max_workers=max(2, (os.cpu_count() or 4)))
        return _POOL


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------

class Run:
    def __init__(self, params: dict):
        self.id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.params = params
        self.status = "queued"
        self.created = time.time()
        self.events: List[dict] = []
        self.result: Optional[dict] = None
        self.error: Optional[str] = None
        self.cond = threading.Condition()

    def emit(self, kind: str, data: dict, status: Optional[str] = None) -> None:
        # The event and a terminal status change land together, so a stream
        # can never see "finished" without also seeing the final event.
        with self.cond:
            self.events.append({"event": kind, "data": data})
            if status:
                self.status = status
            self.cond.notify_all()

    def summary(self) -> dict:
        r = self.result or {}
        return {
            "id": self.id,
            "status": self.status,
            "created": self.created,
            "change": self.params.get("description") or self.params.get("target"),
            "target": self.params.get("target"),
            "strategy": self.params.get("strategy"),
            "verdict": r.get("verdict"),
            "safety_score": r.get("safety_score"),
            "experiments_run": r.get("experiments_run"),
            "wall_time_s": r.get("wall_time_s"),
        }


RUNS: Dict[str, Run] = {}
RUNS_LOCK = threading.Lock()


def _change_from(p: dict) -> Change:
    return Change(
        target=p["target"],
        version=str(p.get("version") or "candidate"),
        service_ms_add=float(p.get("service_ms_add", 0.0)),
        capacity_mult=float(p.get("capacity_mult", 1.0)),
        error_rate_add=float(p.get("error_rate_add", 0.0)),
        description=p.get("description") or f"{p['target']} {p.get('version') or ''}".strip(),
    )


def _cfg_from(p: dict) -> SimConfig:
    return SimConfig(rps=float(p.get("rps", 150.0)),
                     duration_s=float(p.get("duration_s", 14.0)),
                     warmup_s=3.0, seed=int(p.get("seed", 1)))


def _slim(cond: dict) -> dict:
    """Drop bulky per-journey stats before sending a condition to the browser."""
    out = dict(cond)
    for side in ("baseline", "candidate"):
        s = dict(out[side])
        s.pop("per_journey", None)
        out[side] = s
    return out


def plan_for(p: dict) -> dict:
    topo = get_app(APP_NAME)
    change = _change_from(p)
    strategy = p.get("strategy", "dependency_aware")
    plan = plan_experiments(topo, change, strategy=strategy)
    exhaustive = plan_experiments(topo, change, strategy="exhaustive")
    cand = change.apply(topo)
    d = plan.as_dict()
    d["exhaustive_experiments"] = len(exhaustive.faults)
    d["touched"] = change.touched_config()
    d["baseline_capacity"] = topo.services[change.target].capacity
    d["candidate_capacity"] = cand.services[change.target].capacity
    return d


def execute(run: Run) -> None:
    p = run.params
    run.status = "running"
    t0 = time.perf_counter()
    try:
        topo = get_app(APP_NAME)
        change = _change_from(p)
        cfg = _cfg_from(p)
        slo = SLO()
        strategy = p.get("strategy", "dependency_aware")
        candidate = change.apply(topo)
        plan = plan_experiments(topo, change, strategy=strategy)

        pd = plan_for(p)
        faults = [None] + list(plan.faults)
        pd["total_conditions"] = len(faults)
        run.emit("plan", pd)

        pool = _pool()
        futs = {pool.submit(_task, (topo, candidate, f, cfg, slo)): i
                for i, f in enumerate(faults)}
        results = [None] * len(faults)
        first_regression_s = None
        for fut in cf.as_completed(futs):
            i = futs[fut]
            c = fut.result()
            results[i] = c
            if c.regression and first_regression_s is None:
                first_regression_s = time.perf_counter() - t0
            d = _slim(c.as_dict())
            d["index"] = i
            d["elapsed_s"] = round(time.perf_counter() - t0, 2)
            run.emit("condition", d)

        report = DifferentialReport(change=change.description, conditions=results,
                                    strategy=plan.strategy, num_experiments=len(plan.faults))
        decision = decide(report, topo, GatePolicy())
        wall = time.perf_counter() - t0
        twin_seconds = len(results) * 2 * cfg.duration_s

        result = {
            "id": run.id,
            "created": run.created,
            "params": p,
            "change": change.description,
            "target": change.target,
            "verdict": decision.verdict,
            "safety_score": round(decision.safety_score, 1),
            "experiments_run": len(results),
            "exhaustive_experiments": pd["exhaustive_experiments"],
            "estimated_cost_usd": round(twin_seconds * COST_PER_TWIN_SECOND, 4),
            "wall_time_s": round(wall, 2),
            "detection_time_s": round(first_regression_s, 2) if first_regression_s else None,
            "plan": pd,
            "decision": decision.as_dict(),
            "conditions": [dict(_slim(c.as_dict()), index=i) for i, c in enumerate(results)],
            "slo": asdict(slo),
            "sim": asdict(cfg),
        }
        run.result = result
        os.makedirs(RUNS_DIR, exist_ok=True)
        with open(os.path.join(RUNS_DIR, f"{run.id}.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1)
        run.emit("done", result, status="done")
    except Exception as e:  # surface the failure to the browser
        run.error = f"{type(e).__name__}: {e}"
        run.emit("failed", {"message": run.error}, status="error")


def _load_saved_runs() -> None:
    if not os.path.isdir(RUNS_DIR):
        return
    for fn in sorted(os.listdir(RUNS_DIR)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(RUNS_DIR, fn), encoding="utf-8") as f:
                res = json.load(f)
        except (OSError, ValueError):
            continue
        r = Run(res.get("params", {}))
        r.id = res.get("id", fn[:-5])
        r.created = res.get("created", os.path.getmtime(os.path.join(RUNS_DIR, fn)))
        r.result = res
        r.emit("done", res, status="done")
        RUNS[r.id] = r


def topology_payload() -> dict:
    topo = get_app(APP_NAME)
    return {
        "name": topo.name,
        "services": [asdict(s) for s in topo.services.values()],
        "dependencies": [asdict(d) for d in topo.dependencies],
        "journeys": [asdict(j) for j in topo.journeys],
        "faults": [{"kind": ctor.__name__, "description": desc} for ctor, _, desc in FAULT_LIBRARY],
        "slo": asdict(SLO()),
        "sim": asdict(SimConfig()),
    }


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "TwinForge/1.0"

    def log_message(self, fmt, *args):  # quieter console: skip polling noise
        first = str(args[0]) if args else ""
        if "/events" in first or first.startswith("HEAD"):
            return
        super().log_message(fmt, *args)

    def do_HEAD(self):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html")
        self.end_headers()

    # -- helpers --
    def _json(self, obj, status=HTTPStatus.OK):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return {}

    def _static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        full = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not full.startswith(os.path.normpath(WEB_DIR)) or not os.path.isfile(full):
            full = os.path.join(WEB_DIR, "index.html")  # SPA fallback
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".js"):
            ctype = "text/javascript"
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _validate(self, p: dict) -> Optional[str]:
        topo = get_app(APP_NAME)
        if p.get("target") not in topo.services:
            return "unknown target service"
        if p.get("strategy", "dependency_aware") not in ("dependency_aware", "exhaustive", "target_only"):
            return "unknown strategy"
        try:
            cm = float(p.get("capacity_mult", 1.0))
            rps = float(p.get("rps", 150))
            dur = float(p.get("duration_s", 14))
        except (TypeError, ValueError):
            return "bad numeric parameter"
        if not (0.02 <= cm <= 5.0):
            return "capacity_mult must be between 0.02 and 5"
        if not (10 <= rps <= 400):
            return "rps must be between 10 and 400"
        if not (5 <= dur <= 30):
            return "duration_s must be between 5 and 30"
        return None

    # -- routes --
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/topology":
            return self._json(topology_payload())
        if path == "/api/presets":
            return self._json(PRESETS)
        if path == "/api/runs":
            with RUNS_LOCK:
                runs = sorted(RUNS.values(), key=lambda r: r.created, reverse=True)
            return self._json([r.summary() for r in runs])
        if path == "/api/evaluation":
            fn = os.path.join(RESULTS_DIR, "evaluation.json")
            if not os.path.exists(fn):
                return self._json({"error": "no evaluation yet - run python evaluate.py"},
                                  HTTPStatus.NOT_FOUND)
            with open(fn, encoding="utf-8") as f:
                return self._json(json.load(f))
        if path.startswith("/api/runs/"):
            parts = path.split("/")
            run = RUNS.get(parts[3]) if len(parts) > 3 else None
            if run is None:
                return self._json({"error": "run not found"}, HTTPStatus.NOT_FOUND)
            if len(parts) > 4 and parts[4] == "events":
                return self._sse(run)
            return self._json({"summary": run.summary(), "result": run.result,
                               "error": run.error})
        if path.startswith("/api/"):
            return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        return self._static(path)

    def do_POST(self):
        path = urlparse(self.path).path
        p = self._body()
        if path in ("/api/plan", "/api/runs"):
            err = self._validate(p)
            if err:
                return self._json({"error": err}, HTTPStatus.BAD_REQUEST)
        if path == "/api/plan":
            return self._json(plan_for(p))
        if path == "/api/runs":
            run = Run(p)
            with RUNS_LOCK:
                RUNS[run.id] = run
            threading.Thread(target=execute, args=(run,), daemon=True).start()
            return self._json({"id": run.id}, HTTPStatus.ACCEPTED)
        return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def _sse(self, run: Run):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        i = 0
        try:
            while True:
                with run.cond:
                    while i >= len(run.events) and run.status in ("queued", "running"):
                        if not run.cond.wait(timeout=10):
                            break
                    batch = run.events[i:]
                    finished = run.status in ("done", "error")
                if not batch:
                    if finished:
                        return
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                for ev in batch:
                    msg = f"event: {ev['event']}\ndata: {json.dumps(ev['data'])}\n\n"
                    self.wfile.write(msg.encode("utf-8"))
                self.wfile.flush()
                i += len(batch)
                if finished and i >= len(run.events):
                    return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    _load_saved_runs()
    _pool()  # warm the worker processes so the first run starts instantly
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    print(f"TwinForge Console running at http://localhost:{port}  (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        if _POOL is not None:
            _POOL.shutdown(cancel_futures=True)
