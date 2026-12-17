#!/usr/bin/env python3
"""Smoke-test a running TwinForge console (used against the Docker container in CI).

    python ci/smoke_test.py http://localhost:8000

Checks the UI and API respond, then runs one short verification end to end
through the API and waits for its verdict.
"""
import json
import sys
import time
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        body = r.read().decode("utf-8")
    return json.loads(body) if path.startswith("/api/") else body


def post(path, data):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def check(ok, msg):
    print(("ok    " if ok else "FAIL  ") + msg)
    if not ok:
        raise SystemExit(1)


def main():
    check("TwinForge" in get("/"), "console page is served")
    topo = get("/api/topology")
    check(len(topo.get("services", [])) == 8, "topology has 8 services")
    presets = {p["id"]: p for p in get("/api/presets")}
    check("payment_fix" in presets, "presets are available")

    params = dict(presets["payment_fix"]["change"], rps=150, duration_s=5,
                  strategy="dependency_aware", seed=1)
    plan = post("/api/plan", params)
    check(plan.get("num_experiments", 0) > 0,
          f"plan: {plan.get('num_experiments')} chaos experiments "
          f"(exhaustive would run {plan.get('exhaustive_experiments')})")

    run_id = post("/api/runs", params)["id"]
    deadline = time.time() + 240
    while time.time() < deadline:
        run = get(f"/api/runs/{run_id}")
        if run.get("status") == "error":
            check(False, f"verification failed: {run.get('error')}")
        if run.get("result"):
            res = run["result"]
            check(res["verdict"] in ("PROMOTE", "PROMOTE_WITH_CAUTION", "BLOCK"),
                  f"verification finished: {res['verdict']} {res['safety_score']}/100 "
                  f"({res['experiments_run']} experiments, {res['wall_time_s']} s)")
            return 0
        time.sleep(2)
    check(False, "verification did not finish within 240 s")


if __name__ == "__main__":
    raise SystemExit(main())
