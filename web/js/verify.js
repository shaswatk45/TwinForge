// "Verify a change" view: build a change, see its blast radius, run it live.

import { api, $, $$, esc, pct, ms, signed, badge, toast, FAULT_ORDER, FAULT_NAME } from "./api.js";
import { createGraph } from "./graph.js";
import { gauge, dumbbell, condLabel } from "./charts.js";

const S = {
  topo: null,
  presets: [],
  preset: null,         // selected preset object (null = custom)
  dirty: false,         // form edited after picking a preset
  duration: 14,
  strategy: "dependency_aware",
  plan: null,
  graph: null,
  run: null,            // { id, plan, conds: Map(index -> cond), result, running }
  selected: null,       // selected condition index
  es: null,
};

const FIXES = { payment_v2: "payment_fix" };

// ---------------------------------------------------------------- form
function params() {
  const target = $("#f-target").value;
  const version = $("#f-version").value.trim() || "candidate";
  const capacity_mult = +$("#f-cap").value;
  const service_ms_add = +$("#f-ms").value;
  const error_rate_add = +$("#f-err").value;
  let description = `${target} ${version}: pool ×${capacity_mult.toFixed(2)}, +${service_ms_add} ms, +${(error_rate_add * 100).toFixed(2)}% errors`;
  if (S.preset && !S.dirty) description = S.preset.change.description;
  return {
    target, version, capacity_mult, service_ms_add, error_rate_add, description,
    rps: +$("#f-rps").value, duration_s: S.duration, strategy: S.strategy, seed: 1,
  };
}

function paintRange(inp) {
  const p = ((inp.value - inp.min) / (inp.max - inp.min)) * 100;
  inp.style.setProperty("--p", `${p}%`);
}

function refreshOutputs() {
  const p = params();
  const svc = S.topo.services.find((x) => x.name === p.target);
  const cand = Math.max(1, Math.round(svc.capacity * p.capacity_mult));
  $("#o-cap-mult").textContent = `×${p.capacity_mult.toFixed(2)}`;
  const out = $("#o-capacity");
  out.textContent = `${svc.capacity} → ${cand}`;
  out.className = `pill-out ${cand < svc.capacity * 0.5 ? "bad" : cand > svc.capacity ? "good" : ""}`;
  $("#o-ms").textContent = `+${p.service_ms_add} ms`;
  $("#o-err").textContent = `+${(p.error_rate_add * 100).toFixed(2)}%`;
  $("#o-rps").textContent = `${p.rps} req/s`;
  $$("#change-form input[type=range]").forEach(paintRange);
}

function setForm(change) {
  $("#f-target").value = change.target;
  $("#f-version").value = change.version;
  $("#f-cap").value = change.capacity_mult;
  $("#f-ms").value = change.service_ms_add;
  $("#f-err").value = change.error_rate_add;
}

function selectPreset(p, { replan = true } = {}) {
  S.preset = p;
  S.dirty = false;
  $$(".preset").forEach((b) => b.classList.toggle("on", p && b.dataset.id === p.id));
  if (p) setForm(p.change);
  refreshOutputs();
  if (replan) schedulePlan();
}

function setSeg(id, value) {
  $$(`#${id} button`).forEach((b) => b.classList.toggle("on", b.dataset.v === String(value)));
}

let planTimer = null;
function schedulePlan() {
  clearTimeout(planTimer);
  planTimer = setTimeout(loadPlan, 120);
}

async function loadPlan() {
  const p = params();
  try {
    const plan = await api.plan(p);
    S.plan = plan;
    if (!S.run?.running) {
      S.graph.setBlast(plan, p.target, plan.candidate_capacity);
      renderPlanStrip(plan);
      if (!S.run) renderMatrix();
    }
    const avoided = 1 - plan.num_experiments / plan.exhaustive_experiments;
    $("#plan-hint").innerHTML = `${plan.num_experiments + 1} conditions · ${plan.num_experiments} chaos experiments` +
      (p.strategy === "dependency_aware" ? ` · <b style="color:#17803d">${Math.round(avoided * 100)}% fewer</b> than exhaustive` : "");
  } catch (e) {
    toast(e.message);
  }
}

function renderPlanStrip(plan) {
  const avoided = 1 - plan.num_experiments / plan.exhaustive_experiments;
  const br = plan.blast_radius;
  $("#plan-strip").innerHTML = `
    <div class="chip"><b>${br.affected.length}</b>of ${S.topo.services.length} services in blast radius</div>
    <div class="chip"><b>${br.dependencies.length}</b>dependencies · <b>${br.dependents.length}</b>dependents</div>
    <div class="chip"><b>${plan.num_experiments}</b>chaos experiments planned</div>
    <div class="chip ${avoided > 0 ? "good" : ""}"><b>${Math.round(avoided * 100)}%</b>avoided vs exhaustive (${plan.exhaustive_experiments})</div>
    <div class="chip">change: <b style="font-size:12px">${esc(plan.touched.join(", "))}</b></div>`;
}

// ---------------------------------------------------------------- matrix
function serviceOrder(plan) {
  const names = S.topo.services.map((x) => x.name);
  if (!plan) return names;
  const br = plan.blast_radius;
  const rank = (n) => (n === br.target ? 0 : br.affected.includes(n) ? 1 : 2);
  return [...names].sort((a, b) => rank(a) - rank(b));
}

function condByLabel() {
  const m = new Map();
  if (S.run) for (const c of S.run.conds.values()) m.set(c.fault || "steady", c);
  return m;
}

function cellClass(c) {
  if (c.baseline_unstable) return "inc";
  return c.regression ? "fail" : "pass";
}

function cellBody(c) {
  if (c.baseline_unstable) return `<span class="c1">${ms(c.candidate.p95_ms)}</span><span class="c2">inconclusive</span>`;
  const e = c.candidate.error_rate;
  const sub = e > 0.02 ? `${pct(e, 0)} errors` : `${signed(c.latency_increase)} p95`;
  return `<span class="c1">${ms(c.candidate.p95_ms)}</span><span class="c2">${sub}</span>`;
}

function renderMatrix() {
  const plan = S.run?.plan || S.plan;
  const box = $("#matrix");
  if (!plan) { box.innerHTML = ""; return; }
  const planned = new Set(plan.faults);
  const br = plan.blast_radius;
  const conds = condByLabel();
  const running = S.run?.running;

  let html = `<div class="steady"><div class="mx-svc"><span class="sw" style="background:#16181d"></span>Steady state</div>`;
  const st = conds.get("steady");
  html += st
    ? `<div class="cell done ${cellClass(st)} ${S.selected === st.index ? "sel" : ""}" data-i="${st.index}"><span class="c1">p95 ${ms(st.baseline.p95_ms)} → ${ms(st.candidate.p95_ms)}</span><span class="c2">${signed(st.latency_increase)} with no fault injected · errors ${pct(st.candidate.error_rate, 2)}</span></div>`
    : `<div class="cell ${running ? "pending" : ""}"><span class="c2">${running ? "running…" : "baseline vs candidate, no fault"}</span></div>`;
  html += `</div>`;

  html += `<div class="mx-row"><div></div>${FAULT_ORDER.map((k) => `<div class="mx-head">${FAULT_NAME[k]}</div>`).join("")}</div>`;
  for (const svc of serviceOrder(plan)) {
    const cls = svc === br.target ? "target" : br.affected.includes(svc) ? "blast" : "out";
    html += `<div class="mx-row"><div class="mx-svc ${cls}"><span class="sw"></span>${esc(svc)}</div>`;
    for (const k of FAULT_ORDER) {
      const label = `${k}:${svc}`;
      const c = conds.get(label);
      if (c) html += `<div class="cell done ${cellClass(c)} ${S.selected === c.index ? "sel" : ""}" data-i="${c.index}" title="${esc(condLabel(c))}">${cellBody(c)}</div>`;
      else if (planned.has(label)) html += `<div class="cell ${running ? "pending" : ""}"><span class="c2">${running ? "running…" : "planned"}</span></div>`;
      else html += `<div class="cell skip"><span class="c2">skipped</span></div>`;
    }
    html += `</div>`;
  }
  box.innerHTML = html;
}

// ---------------------------------------------------------------- verdict
function renderVerdictRunning() {
  const r = S.run;
  const done = r.conds.size, total = r.plan?.total_conditions || 1;
  const regs = [...r.conds.values()].filter((c) => c.regression).length;
  $("#verdict-empty").classList.add("hidden");
  const body = $("#verdict-body");
  body.classList.remove("hidden");
  body.innerHTML = `
    <div class="vb-top">${gauge(null, "RUNNING")}
      <div>${badge("RUNNING")}
        <div class="vb-change">${esc(r.params.description)}</div>
        <div class="vb-line">Running baseline + candidate twins under every experiment…</div></div></div>
    <div class="stats">
      <div class="stat"><b>${done}/${total}</b><span>conditions done</span></div>
      <div class="stat ${regs ? "bad" : ""}"><b>${regs}</b><span>regressions so far</span></div>
      <div class="stat"><b>${r.firstReg != null ? r.firstReg.toFixed(1) + " s" : "—"}</b><span>first detection</span></div>
    </div>`;
}

function parseReason(s) {
  const m = s.match(/^\[(-?\d+)\]\s*(.*)$/);
  return m ? { pen: m[1], text: m[2] } : { pen: "", text: s };
}

function renderVerdictDone(res) {
  const d = res.decision;
  const inc = res.conditions.filter((c) => c.baseline_unstable).length;
  const regs = res.conditions.filter((c) => c.regression).length;
  const avoided = res.exhaustive_experiments ? 1 - (res.experiments_run - 1) / res.exhaustive_experiments : 0;
  const fixId = S.preset && FIXES[S.preset.id];
  $("#verdict-empty").classList.add("hidden");
  const body = $("#verdict-body");
  body.classList.remove("hidden");
  body.innerHTML = `<div class="vb-main">
    <div class="vb-top">${gauge(res.safety_score, res.verdict)}
      <div>${badge(res.verdict)}
        <div class="vb-change">${esc(res.change)}</div>
        <div class="vb-line">${res.verdict === "BLOCK" ? "Blocked before reaching production." : res.verdict === "PROMOTE" ? "Safe to promote · canary with auto-rollback." : "Promote with caution · watch the canary closely."}</div></div></div>
    <div class="stats">
      <div class="stat"><b>${res.experiments_run}</b><span>conditions run</span></div>
      <div class="stat ${regs ? "bad" : "good"}"><b>${regs}</b><span>regressions</span></div>
      <div class="stat"><b>${inc}</b><span>inconclusive</span></div>
      <div class="stat"><b>${res.detection_time_s != null ? res.detection_time_s + " s" : "—"}</b><span>first detection</span></div>
      <div class="stat"><b>$${res.estimated_cost_usd.toFixed(3)}</b><span>est. cost / run</span></div>
      <div class="stat good"><b>${Math.round(Math.max(0, avoided) * 100)}%</b><span>experiments avoided</span></div>
    </div>
    <div class="vb-actions">
      ${fixId && res.verdict !== "PROMOTE" ? `<button class="btn primary" id="btn-fix">Apply the fix &amp; re-verify</button>` : ""}
      <a class="btn" href="#/runs">Run history</a>
    </div></div>
    <div class="vb-evidence">
    ${d.reasons.length ? `<div><div class="block-title">Evidence</div><ul class="evidence">${d.reasons.map((r) => { const p = parseReason(r); return `<li><span class="pen">${p.pen ? p.pen : "✓"}</span><span>${esc(p.text)}</span></li>`; }).join("")}</ul></div>` : ""}
    ${d.recommendations.length ? `<div><div class="block-title">Recommended fixes</div><ul class="evidence recs">${d.recommendations.map((r) => `<li><span class="pen">→</span><span>${esc(r)}</span></li>`).join("")}</ul></div>` : ""}
    </div>`;
  $("#btn-fix")?.addEventListener("click", () => {
    selectPreset(S.presets.find((p) => p.id === fixId));
    setTimeout(startRun, 150);
  });
}

function resetVerdict() {
  $("#verdict-empty").classList.remove("hidden");
  $("#verdict-body").classList.add("hidden");
}

// ---------------------------------------------------------------- detail
function bar(label, b, c, fmt, worseIsHigher = true) {
  const max = Math.max(b, c, 1e-9);
  const bad = worseIsHigher ? c > b * 1.25 + 1e-9 : c < b * 0.85;
  return `<div class="k">${label}</div><div class="cmp-bars">
    <div class="cbar"><span class="who">baseline</span><div class="track"><div class="fill" style="width:${(b / max) * 100}%"></div></div><span class="v">${fmt(b)}</span></div>
    <div class="cbar cand ${bad ? "bad" : ""}"><span class="who">candidate</span><div class="track"><div class="fill" style="width:${(c / max) * 100}%"></div></div><span class="v">${fmt(c)}</span></div></div>`;
}

function renderDetail() {
  const c = S.selected != null && S.run ? S.run.conds.get(S.selected) : null;
  S.graph.setHeat(c);
  if (!c) {
    $("#detail-title").textContent = "Experiment detail";
    $("#detail-sub").textContent = "Select an experiment in the matrix.";
    $("#detail").innerHTML = `<div class="detail-empty">Click any coloured cell to compare the baseline and candidate twins for that experiment.</div>`;
    return;
  }
  $("#detail-title").textContent = condLabel(c);
  $("#detail-sub").innerHTML = c.baseline_unstable
    ? "Inconclusive — the baseline also breaks under this fault, so it says nothing about the change."
    : c.regression ? `<span style="color:#c42b1c">Regression caused by the change</span>` : `<span style="color:#17803d">Candidate behaves like the baseline</span>`;
  const B = c.baseline, C = c.candidate;
  const svcs = serviceOrder(S.run.plan);
  $("#detail").innerHTML = `
    <div class="cmp">
      ${bar("p95 latency", B.p95_ms, C.p95_ms, ms)}
      ${bar("error rate", B.error_rate, C.error_rate, (v) => pct(v, 2))}
      ${bar("throughput", B.throughput_rps, C.throughput_rps, (v) => `${v.toFixed(0)} rps`, false)}
    </div>
    ${c.reasons.length ? `<ul class="reasons">${c.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}
    <table class="svc-table"><thead><tr><th>Service</th><th>Baseline load</th><th>Candidate load</th><th>Cand. errors</th></tr></thead><tbody>
    ${svcs.map((n) => {
      const b = B.per_service?.[n] || {}, cc = C.per_service?.[n] || {};
      const u = (v) => `<span class="ubar"><i class="${v > 0.9 ? "hot" : v > 0.7 ? "warm" : ""}" style="width:${(v || 0) * 100}%"></i></span>${pct(v || 0, 0)}`;
      return `<tr><td>${esc(n)}</td><td>${u(b.utilization)}</td><td>${u(cc.utilization)}</td><td>${pct(cc.error_rate || 0, 1)}</td></tr>`;
    }).join("")}</tbody></table>
    <p class="hint">The service graph above now shows load bars on each node (top = baseline, bottom = candidate).</p>`;
}

function renderCharts() {
  const conds = S.run ? [...S.run.conds.values()] : [];
  $("#dumbbell").innerHTML = dumbbell(conds, S.topo.slo.p95_ms);
}

function renderAll() {
  renderMatrix();
  renderDetail();
  renderCharts();
}

// ---------------------------------------------------------------- running
function setBusy(on) {
  const b = $("#btn-run");
  b.disabled = on;
  b.classList.toggle("busy", on);
  $("#btn-run-text").textContent = on ? "Verifying in the twin…" : "Run verification";
  S.graph.setFlow(on);
}

function setProgress() {
  const r = S.run;
  const p = $("#progress");
  if (!r || !r.running) { p.classList.add("hidden"); return; }
  const total = r.plan?.total_conditions || 1;
  p.classList.remove("hidden");
  $("#progress-bar").style.width = `${(r.conds.size / total) * 100}%`;
  $("#progress-text").textContent = `${r.conds.size} / ${total} conditions · ${(((performance.now() - r.t0) / 1000)).toFixed(1)} s`;
}

export async function startRun() {
  if (S.run?.running) return;
  const p = params();
  try {
    const { id } = await api.startRun(p);
    S.es?.close();
    S.run = { id, params: p, plan: null, conds: new Map(), result: null, running: true, t0: performance.now(), firstReg: null };
    S.selected = null;
    setBusy(true);
    renderVerdictRunning();
    renderAll();
    const tick = setInterval(setProgress, 200);
    S.es = api.stream(id, {
      plan(plan) {
        S.run.plan = plan;
        S.graph.setBlast(plan, p.target, plan.candidate_capacity);
        renderPlanStrip(plan);
        renderMatrix();
      },
      condition(c) {
        S.run.conds.set(c.index, c);
        if (c.regression && S.run.firstReg == null) S.run.firstReg = c.elapsed_s;
        if (S.selected == null && c.regression) S.selected = c.index;
        renderVerdictRunning();
        renderAll();
      },
      done(res) {
        clearInterval(tick);
        S.run.running = false;
        S.run.result = res;
        for (const c of res.conditions) S.run.conds.set(c.index, c);
        if (S.selected == null) S.selected = 0;
        setBusy(false);
        setProgress();
        renderVerdictDone(res);
        renderAll();
        history.replaceState(null, "", `#/verify/${res.id}`);
      },
      error(e) {
        clearInterval(tick);
        S.run.running = false;
        setBusy(false);
        setProgress();
        toast(`Run failed: ${e.message}`);
      },
    });
  } catch (e) {
    toast(e.message);
  }
}

// Load a finished run (from history) into the view.
export async function openRun(id) {
  if (S.run?.id === id && S.run.result) return;
  try {
    const { result } = await api.run(id);
    if (!result) return;
    const p = result.params || {};
    const match = S.presets.find((x) => x.change.description === result.change);
    S.preset = match || null;
    S.dirty = !match;
    $$(".preset").forEach((b) => b.classList.toggle("on", match && b.dataset.id === match.id));
    setForm({ target: p.target, version: p.version, capacity_mult: p.capacity_mult, service_ms_add: p.service_ms_add, error_rate_add: p.error_rate_add });
    $("#f-rps").value = p.rps ?? 150;
    S.duration = p.duration_s ?? 14; setSeg("seg-duration", S.duration);
    S.strategy = p.strategy ?? "dependency_aware"; setSeg("seg-strategy", S.strategy);
    refreshOutputs();
    S.run = { id, params: p, plan: result.plan, conds: new Map(result.conditions.map((c) => [c.index, c])), result, running: false };
    S.selected = result.conditions.find((c) => c.regression)?.index ?? 0;
    S.graph.setBlast(result.plan, p.target, result.plan.candidate_capacity);
    renderPlanStrip(result.plan);
    renderVerdictDone(result);
    renderAll();
  } catch (e) {
    toast(`Could not open run: ${e.message}`);
  }
}

// ---------------------------------------------------------------- init
export async function initVerify(topo, presets) {
  S.topo = topo;
  S.presets = presets;
  $("#app-name").textContent = topo.name;
  $("#twin-sub").textContent = `${topo.services.length} services · ${topo.dependencies.length} dependencies · ${topo.journeys.map((j) => j.name).join(", ")} traffic`;
  S.graph = createGraph($("#graph"), topo);

  $("#f-target").innerHTML = topo.services.filter((x) => x.kind !== "datastore" && x.kind !== "queue")
    .map((x) => `<option value="${x.name}">${x.name}</option>`).join("");

  $("#presets").innerHTML = presets.map((p) => `
    <button type="button" class="preset" data-id="${p.id}">
      <span class="pt">${esc(p.title)}</span>
      <span class="tag ${p.expect}">${p.expect === "regression" ? "RISKY" : "SAFE"}</span>
      <span class="ps">${esc(p.subtitle)}</span>
    </button>`).join("");
  $$(".preset").forEach((b) => b.addEventListener("click", () => {
    if (S.run?.running) return;
    selectPreset(presets.find((p) => p.id === b.dataset.id));
  }));

  const form = $("#change-form");
  form.addEventListener("input", (e) => {
    if (e.target.matches("#f-cap, #f-ms, #f-err, #f-target, #f-version")) {
      S.dirty = true;
      $$(".preset").forEach((b) => b.classList.remove("on"));
    }
    refreshOutputs();
    schedulePlan();
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); startRun(); });
  for (const [id, key] of [["seg-duration", "duration"], ["seg-strategy", "strategy"]]) {
    $(`#${id}`).addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      S[key] = key === "duration" ? +b.dataset.v : b.dataset.v;
      setSeg(id, b.dataset.v);
      schedulePlan();
    });
  }
  $("#matrix").addEventListener("click", (e) => {
    const cell = e.target.closest(".cell.done");
    if (!cell) return;
    S.selected = +cell.dataset.i;
    renderMatrix();
    renderDetail();
  });

  selectPreset(presets[0], { replan: false });
  await loadPlan();
  renderAll();
}
