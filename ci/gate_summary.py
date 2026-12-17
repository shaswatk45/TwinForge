#!/usr/bin/env python3
"""Turn results/verify.json into a Markdown release-gate report.

In GitHub Actions the output is appended to $GITHUB_STEP_SUMMARY, so the
verdict, score and evidence show on the workflow run page.
"""
import json
import sys

ICON = {"PROMOTE": "✅", "PROMOTE_WITH_CAUTION": "⚠️", "BLOCK": "⛔"}


def main(path: str) -> int:
    try:
        with open(path, encoding="utf-8") as f:
            r = json.load(f)
    except (OSError, ValueError) as e:
        print(f"### TwinForge release gate\n\nNo verdict was produced ({e}).")
        return 0
    d = r.get("decision", {})
    verdict = r.get("verdict", "?")
    rep = r.get("report", {})
    det = r.get("detection_time_s")
    print(f"## {ICON.get(verdict, '')} TwinForge release gate: **{verdict}**\n")
    print(f"**Change:** {r.get('change', '')}\n")
    print("| Safety score | Experiments | Regressions | First detection | Est. cost / run | Wall time |")
    print("|---|---|---|---|---|---|")
    print(f"| {r.get('safety_score', '?')}/100 | {r.get('experiments_run', '?')} "
          f"| {rep.get('num_regressions', '?')} | {f'{det:.1f} s' if det is not None else '-'} "
          f"| ${r.get('estimated_cost_usd', 0):.3f} | {r.get('wall_time_s', 0):.1f} s |\n")
    if d.get("reasons"):
        print("### Evidence")
        for line in d["reasons"][:8]:
            print(f"- {line}")
        print()
    if d.get("recommendations"):
        print("### Recommended fixes")
        for line in d["recommendations"]:
            print(f"- {line}")
        print()
    print("Deployment proceeds only on **PROMOTE**; a **BLOCK** fails this job and "
          "the Docker build stage is skipped.")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "results/verify.json"))
