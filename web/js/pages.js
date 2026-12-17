// Run history, research results and "how it works" pages.

import { api, $, $$, esc, pct, badge, toast, timeAgo } from "./api.js";
import { gauge, experimentBars, condLabel } from "./charts.js";

// ---------------------------------------------------------------- runs
const picked = new Set();

export async function renderRuns() {
  let runs = [];
  try { runs = await api.runs(); } catch (e) { toast(e.message); }
  const tb = $("#runs-table tbody");
  $("#runs-empty").classList.toggle("hidden", runs.length > 0);
  $("#runs-table").classList.toggle("hidden", runs.length === 0);
  tb.innerHTML = runs.map((r) => `
    <tr>
      <td><input type="checkbox" data-id="${r.id}" ${picked.has(r.id) ? "checked" : ""} ${r.status !== "done" ? "disabled" : ""}></td>
      <td>${timeAgo(r.created)}</td>
      <td>${esc(r.change || r.target)}</td>
      <td>${r.strategy === "exhaustive" ? "Exhaustive" : "Dependency-aware"}</td>
      <td class="num">${r.experiments_run ?? "—"}</td>
      <td class="num">${r.safety_score ?? "—"}</td>
      <td>${r.verdict ? badge(r.verdict, true) : `<span class="badge RUNNING sm">${r.status.toUpperCase()}</span>`}</td>
      <td class="num">${r.wall_time_s != null ? r.wall_time_s + " s" : "—"}</td>
      <td>${r.status === "done" ? `<a href="#/verify/${r.id}">Open →</a>` : ""}</td>
    </tr>`).join("");
  $$("input[type=checkbox]", tb).forEach((cb) => cb.addEventListener("change", () => {
    if (cb.checked) picked.add(cb.dataset.id); else picked.delete(cb.dataset.id);
    while (picked.size > 2) { const first = picked.values().next().value; picked.delete(first); }
    $$("input[type=checkbox]", tb).forEach((x) => (x.checked = picked.has(x.dataset.id)));
    updateCompareBtn();
  }));
  updateCompareBtn();
}

function updateCompareBtn() {
  $("#btn-compare").disabled = picked.size !== 2;
  $("#compare-hint").textContent = picked.size === 2 ? "Ready to compare." : `Tick two runs to compare (${picked.size}/2).`;
}

async function compare() {
  const ids = [...picked];
  try {
    const res = await Promise.all(ids.map((id) => api.run(id).then((x) => x.result)));
    const steadyOf = (r) => r.conditions.find((c) => !c.fault);
    const worstOf = (r) => [...r.conditions].sort((a, b) => b.candidate.p95_ms - a.candidate.p95_ms)[0];
    $("#compare").innerHTML = res.map((r) => {
      const st = steadyOf(r), w = worstOf(r);
      const regs = r.conditions.filter((c) => c.regression).length;
      return `<div class="panel cmp-card">
        <div class="vb-top">${gauge(r.safety_score, r.verdict)}<div>${badge(r.verdict)}<div class="vb-change">${esc(r.change)}</div>
        <div class="vb-line">${r.params.strategy === "exhaustive" ? "Exhaustive" : "Dependency-aware"} · ${r.params.rps} req/s · ${r.params.duration_s} s per experiment</div></div></div>
        <div class="stats" style="margin-top:14px">
          <div class="stat"><b>${r.experiments_run}</b><span>conditions</span></div>
          <div class="stat ${regs ? "bad" : "good"}"><b>${regs}</b><span>regressions</span></div>
          <div class="stat"><b>$${r.estimated_cost_usd.toFixed(3)}</b><span>cost / run</span></div>
          <div class="stat"><b>${Math.round(st.candidate.p95_ms)} ms</b><span>steady p95</span></div>
          <div class="stat"><b>${pct(st.candidate.error_rate, 2)}</b><span>steady errors</span></div>
          <div class="stat"><b>${r.wall_time_s} s</b><span>wall time</span></div>
        </div>
        <div class="block-title" style="margin-top:14px">Worst experiment</div>
        <div class="vb-line">${esc(condLabel(w))}: p95 ${Math.round(w.baseline.p95_ms)} → ${Math.round(w.candidate.p95_ms)} ms, errors ${pct(w.baseline.error_rate, 1)} → ${pct(w.candidate.error_rate, 1)}</div>
      </div>`;
    }).join("");
    $("#compare").classList.remove("hidden");
    $("#compare").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    toast(e.message);
  }
}

export function initRuns() {
  $("#btn-compare").addEventListener("click", compare);
}

// ---------------------------------------------------------------- research
export async function renderResearch() {
  const box = $("#research");
  let ev;
  try { ev = await api.evaluation(); } catch (e) {
    box.innerHTML = `<div class="panel empty">${esc(e.message)}</div>`;
    return;
  }
  const m = ev.metrics, cf = m.confusion;
  box.innerHTML = `
    <div class="kpis">
      <div class="kpi good"><b>${pct(m.detection_rate, 0)}</b><span>Regression detection rate</span><small>${cf.tp} of ${cf.tp + cf.fn} real regressions blocked</small></div>
      <div class="kpi good"><b>${pct(m.false_positive_rate, 0)}</b><span>False-positive rate</span><small>${cf.fp} of ${cf.fp + cf.tn} harmless changes blocked</small></div>
      <div class="kpi blue"><b>${pct(m.mean_experiments_avoided, 0)}</b><span>Experiments avoided</span><small>dependency-aware vs exhaustive chaos</small></div>
      <div class="kpi violet"><b>${pct(m.verdict_parity_vs_exhaustive, 0)}</b><span>Verdict parity</span><small>same decision as running every experiment</small></div>
      <div class="kpi"><b>${m.mean_detection_time_s} s</b><span>Mean time to first detection</span><small>wall clock, across regressions</small></div>
      <div class="kpi"><b>$${m.mean_cost_dep_aware_usd.toFixed(3)}</b><span>Cost per verification run</span><small>vs $${m.mean_cost_exhaustive_usd.toFixed(3)} exhaustive (−${pct(m.cost_reduction, 0)})</small></div>
      <div class="kpi"><b>${pct(m.precision, 0)}</b><span>Precision</span><small>every BLOCK was a real regression</small></div>
      <div class="kpi"><b>${m.num_changes}</b><span>Labelled changes</span><small>${m.num_regressions} regressions · ${m.num_benign} harmless</small></div>
    </div>
    <div class="two">
      <div class="panel">
        <div class="panel-head"><div><h2>Confusion matrix</h2><p class="sub">Ground truth vs TwinForge verdict</p></div></div>
        <div class="confusion">
          <div></div><div class="h">Blocked</div><div class="h">Promoted</div>
          <div class="h" style="text-align:right">Regression</div><div class="${cf.tp ? "ok" : "no"}"><div class="cnum">${cf.tp}</div>true positive</div><div class="no"><div class="cnum">${cf.fn}</div>missed</div>
          <div class="h" style="text-align:right">Harmless</div><div class="no"><div class="cnum">${cf.fp}</div>false alarm</div><div class="${cf.tn ? "ok" : "no"}"><div class="cnum">${cf.tn}</div>true negative</div>
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><div><h2>Experiments needed per change</h2><p class="sub">Same verdicts, fewer experiments: only services in the change's blast radius are perturbed.</p></div></div>
        <div class="chart">${experimentBars(ev.cases)}</div>
      </div>
    </div>
    <div class="panel">
      <div class="panel-head"><div><h2>Benchmark cases</h2><p class="sub">Every case was verified twice (dependency-aware and exhaustive).</p></div></div>
      <table class="table"><thead><tr><th>Change</th><th>Ground truth</th><th>Dependency-aware</th><th>Score</th><th>Exhaustive</th><th>Experiments</th><th>Cost</th><th>Detected in</th><th>Correct</th></tr></thead><tbody>
      ${ev.cases.map((c) => `<tr>
        <td>${esc(c.change)}</td>
        <td>${c.is_regression ? `<span style="color:#c42b1c">regression</span>` : `<span style="color:#17803d">harmless</span>`}</td>
        <td>${badge(c.dep_aware_verdict, true)}</td>
        <td class="num">${c.dep_aware_score}</td>
        <td>${badge(c.exhaustive_verdict, true)}</td>
        <td class="num">${c.dep_aware_experiments} / ${c.exhaustive_experiments}</td>
        <td class="num">$${c.dep_aware_cost_usd.toFixed(3)}</td>
        <td class="num">${c.detection_time_s != null ? c.detection_time_s + " s" : "—"}</td>
        <td>${c.correct ? "✅" : "❌"}</td></tr>`).join("")}
      </tbody></table>
    </div>`;
}

// ---------------------------------------------------------------- about
export function renderAbout(topo) {
  const steps = [
    ["Change submitted", "A pull request changes a service: new code, a smaller pool, a config tweak."],
    ["Build the twin", "TwinForge models the app as a dependency graph and builds a baseline and a candidate replica."],
    ["Replay traffic", "Browse, add-to-cart and checkout journeys are replayed at the same rate and seed on both twins."],
    ["Targeted chaos", "Faults are injected only inside the change's blast radius: what it calls and what calls it."],
    ["Differential analysis", "Baseline vs candidate on p95 latency, errors and throughput: any difference is caused by the change."],
    ["Release gate", "Evidence becomes a safety score and a PROMOTE / CAUTION / BLOCK verdict with recommended fixes."],
  ];
  $("#about").innerHTML = `
    <div class="page-head"><h1>How TwinForge works</h1>
      <p>TwinForge tests a proposed infrastructure change on a disposable digital twin of the whole application before it is deployed. Its research contribution is <b>dependency-aware differential infrastructure verification</b>.</p></div>
    <div class="steps">${steps.map((s, i) => `<div class="step"><div class="n">${i + 1}</div><h4>${s[0]}</h4><p>${s[1]}</p></div>`).join("")}</div>
    <div class="panel">
      <div class="panel-head"><div><h2>Release gate formula</h2><p class="sub">Every lost point is traceable to one experiment and one metric.</p></div></div>
      <div class="formula">Safety score = 100 − Σ ( penalty × service criticality )</div>
      <p class="hint center" style="margin-top:10px">PROMOTE ≥ 85 · CAUTION 60–85 · BLOCK &lt; 60 · regressions with no fault injected count double</p>
    </div>
    <div class="cards3">
      <div class="panel"><h2>Blast radius</h2><p>The changed service, everything it depends on, and everything that depends on it. Faults outside it cannot reveal anything about the change, so they are skipped.</p></div>
      <div class="panel"><h2>Differential, not absolute</h2><p>The twin does not need to be a perfect copy of production. Baseline and candidate run on the same twin with the same traffic and seed, so the <i>difference</i> between them is attributable to the change.</p></div>
      <div class="panel"><h2>Attribution guard</h2><p>If the baseline also breaks under a fault (e.g. a shared database outage), that experiment is marked inconclusive and excluded. The gate only blames the change for what the change caused.</p></div>
    </div>
    <div class="panel prose">
      <div class="panel-head"><div><h2>The twin in this console</h2></div></div>
      <p>${topo.services.length} services: ${topo.services.map((s) => `<b>${esc(s.name)}</b>`).join(", ")}. ${topo.dependencies.length} call dependencies. Five fault types: ${topo.faults.map((f) => esc(f.description)).join(", ")}.</p>
      <p>SLOs: p95 latency ≤ ${topo.slo.p95_ms} ms and error rate ≤ ${pct(topo.slo.error_rate, 0)}. A candidate also regresses if p95 rises more than ${pct(topo.slo.max_latency_increase, 0)}, errors rise more than ${pct(topo.slo.max_error_increase, 0)} points, or throughput drops more than ${pct(topo.slo.max_throughput_drop, 0)} versus the baseline.</p>
      <p>The engine is a seeded discrete-event simulator written in pure Python (finite connection pools, blocking calls, deadlines, lognormal service times). Experiments run in parallel worker processes and stream into this console as they finish.</p>
    </div>`;
}
