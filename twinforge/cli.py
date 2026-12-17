#!/usr/bin/env python3
"""
cli.py — TwinForge command-line interface.

    python -m twinforge.cli verify [--change payment_v2|payment_fix] [--strategy ...]
    python -m twinforge.cli demo [--quick]
    python -m twinforge.cli evaluate [--fast]
    python -m twinforge.cli dashboard         build results/dashboard.html
    python -m twinforge.cli serve             web console at http://localhost:8000

`verify` is the single-change entry point used in CI: it prints the verdict and,
with --json, writes the full evidence. `dashboard` renders a self-contained HTML
report from whatever result JSON exists in results/.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from .apps import get_app
from .changes import payment_v2_fixed, payment_v2_regression
from .differential import SimConfig, SLO
from .pipeline import verify_change

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
_TEMPLATE = os.path.join(_ROOT, "dashboard", "template.html")
_RESULTS = os.path.join(os.getcwd(), "results")

CHANGES = {
    "payment_v2": payment_v2_regression,
    "payment_fix": payment_v2_fixed,
}


def cmd_verify(args) -> int:
    topo = get_app(args.app)
    change = CHANGES[args.change]()
    cfg = SimConfig(rps=args.rps, duration_s=args.duration, seed=args.seed)
    run = verify_change(topo, change, strategy=args.strategy, cfg=cfg, slo=SLO())
    d = run.decision
    print(f"\nchange    : {run.change}")
    print(f"strategy  : {args.strategy}  ({run.experiments_run} experiments, "
          f"${run.estimated_cost_usd:.3f}/run)")
    print(f"verdict   : {d.verdict}   safety {d.safety_score:.0f}/100   "
          f"regressions {len(run.report.regressions)}")
    for r in d.reasons[:5]:
        print(f"  - {r}")
    if args.json:
        os.makedirs(_RESULTS, exist_ok=True)
        out = os.path.join(_RESULTS, "verify.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(run.as_dict(), f, indent=2)
        print(f"\nwrote {out}")
    # Non-zero exit when a release should not proceed (useful as a CI gate).
    return 0 if d.verdict == "PROMOTE" else 1


def cmd_demo(args) -> int:
    import demo  # noqa: E402  (project-root script)
    sys.argv = ["demo"] + (["--quick"] if args.quick else [])
    demo.main()
    return 0


def cmd_evaluate(args) -> int:
    import evaluate  # noqa: E402
    sys.argv = ["evaluate"] + (["--fast"] if args.fast else [])
    evaluate.main()
    return 0


def cmd_dashboard(args) -> int:
    with open(_TEMPLATE, encoding="utf-8") as f:
        tmpl = f.read()

    payload: dict = {}
    flag = os.path.join(_RESULTS, "flagship.json")
    ev = os.path.join(_RESULTS, "evaluation.json")
    if os.path.exists(flag):
        with open(flag, encoding="utf-8") as f:
            payload.update(json.load(f))
    if os.path.exists(ev):
        with open(ev, encoding="utf-8") as f:
            payload["evaluation"] = json.load(f)
    if "topology" not in payload:
        print("No results found. Run 'python demo.py' first (and optionally "
              "'python evaluate.py').", file=sys.stderr)
        return 2

    html = tmpl.replace("/*__TWINFORGE_DATA__*/", json.dumps(payload))
    os.makedirs(_RESULTS, exist_ok=True)
    out = os.path.join(_RESULTS, "dashboard.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Dashboard written to {out}")
    print("Open it in a browser (it is fully self-contained).")
    return 0


def cmd_serve(args) -> int:
    from .server import serve
    serve(args.host, args.port)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="twinforge", description="TwinForge CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("verify", help="verify a single proposed change")
    v.add_argument("--app", default="ecommerce")
    v.add_argument("--change", choices=list(CHANGES), default="payment_v2")
    v.add_argument("--strategy", default="dependency_aware",
                   choices=["dependency_aware", "exhaustive", "target_only"])
    v.add_argument("--rps", type=float, default=150.0)
    v.add_argument("--duration", type=float, default=14.0)
    v.add_argument("--seed", type=int, default=1)
    v.add_argument("--json", action="store_true", help="write results/verify.json")
    v.set_defaults(fn=cmd_verify)

    d = sub.add_parser("demo", help="run the flagship demonstration")
    d.add_argument("--quick", action="store_true")
    d.set_defaults(fn=cmd_demo)

    e = sub.add_parser("evaluate", help="run the research evaluation")
    e.add_argument("--fast", action="store_true")
    e.set_defaults(fn=cmd_evaluate)

    db = sub.add_parser("dashboard", help="build the HTML report from results/")
    db.set_defaults(fn=cmd_dashboard)

    s = sub.add_parser("serve", help="run the TwinForge web console")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_serve)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
