// Hand-rolled SVG charts (no external libraries, works offline).

import { esc, verdictColor, FAULT_NAME } from "./api.js";

export function gauge(score, verdict) {
  const r = 48, c = 2 * Math.PI * r;
  const v = Math.max(0, Math.min(100, score ?? 0));
  const col = verdictColor(verdict);
  return `<div class="gauge">
    <svg viewBox="0 0 116 116">
      <circle cx="58" cy="58" r="${r}" fill="none" stroke="#e3e1da" stroke-width="11"/>
      <circle cx="58" cy="58" r="${r}" fill="none" stroke="${col}" stroke-width="11" stroke-linecap="round"
        stroke-dasharray="${(c * v) / 100} ${c}" style="transition:stroke-dasharray .8s ease"/>
    </svg>
    <div class="gv"><b style="color:${col}">${score == null ? "…" : Math.round(v)}</b><span>safety / 100</span></div>
  </div>`;
}

export function condLabel(c) {
  if (!c.fault) return "steady state (no fault)";
  const [kind, svc] = c.fault.split(":");
  return `${FAULT_NAME[kind] || kind} · ${svc}`;
}

// Dumbbell plot: baseline vs candidate p95 for every experiment, log x-axis.
export function dumbbell(conds, slo = 800) {
  if (!conds.length) return `<div class="detail-empty">Results appear here as experiments finish.</div>`;
  const rows = [...conds].sort((a, b) => b.candidate.p95_ms - a.candidate.p95_ms);
  const L = 200, R = 20, T = 26, rowH = 17;
  const W = 640, H = T + rows.length * rowH + 14;
  const lo = Math.log10(30), hi = Math.log10(Math.max(4000, ...rows.map((r) => r.candidate.p95_ms * 1.1)));
  const x = (v) => L + ((Math.log10(Math.max(30, v)) - lo) / (hi - lo)) * (W - L - R);
  const ticks = [50, 100, 200, 500, 1000, 2000, 5000].filter((t) => Math.log10(t) <= hi);
  let out = `<svg viewBox="0 0 ${W} ${H}">`;
  for (const t of ticks) {
    out += `<line class="axis" x1="${x(t)}" x2="${x(t)}" y1="${T - 6}" y2="${H - 10}" stroke-opacity=".5"/>`;
    out += `<text x="${x(t)}" y="${T - 10}" text-anchor="middle">${t >= 1000 ? t / 1000 + "s" : t}</text>`;
  }
  out += `<line class="slo" x1="${x(slo)}" x2="${x(slo)}" y1="${T - 6}" y2="${H - 10}"/>`;
  rows.forEach((c, i) => {
    const y = T + i * rowH + rowH / 2;
    const b = c.baseline.p95_ms, cd = c.candidate.p95_ms;
    const col = c.baseline_unstable ? "#7c818a" : c.regression ? "#c42b1c" : "#17803d";
    out += `<text x="${L - 8}" y="${y + 4}" text-anchor="end" style="fill:${c.regression ? "#c42b1c" : "#9c9ea3"}">${esc(condLabel(c))}</text>`;
    out += `<line x1="${x(b)}" x2="${x(cd)}" y1="${y}" y2="${y}" stroke="${col}" stroke-width="2.5" stroke-opacity=".6"/>`;
    out += `<circle cx="${x(b)}" cy="${y}" r="4" fill="#9c9ea3"><title>baseline ${Math.round(b)} ms</title></circle>`;
    out += `<circle cx="${x(cd)}" cy="${y}" r="4.5" fill="${col}"><title>candidate ${Math.round(cd)} ms</title></circle>`;
  });
  out += `</svg>`;
  out += `<div class="legend" style="margin-top:6px"><span><i class="lg" style="background:#9c9ea3;border-radius:50%"></i>Baseline</span><span><i class="lg pass" style="border-radius:50%"></i>Candidate (ok)</span><span><i class="lg fail" style="border-radius:50%"></i>Candidate (regression)</span></div>`;
  return out;
}

// Grouped bars: experiments run, dependency-aware vs exhaustive, per case.
export function experimentBars(cases) {
  const L = 210, W = 760, rowH = 30, T = 10;
  const H = T + cases.length * rowH + 30;
  const max = Math.max(...cases.map((c) => c.exhaustive_experiments));
  const x = (v) => (v / max) * (W - L - 50);
  let out = `<svg viewBox="0 0 ${W} ${H}">`;
  cases.forEach((c, i) => {
    const y = T + i * rowH;
    out += `<text x="${L - 10}" y="${y + 15}" text-anchor="end">${esc(c.change.split(":")[0])} <tspan style="fill:${c.is_regression ? "#c42b1c" : "#17803d"}">${c.is_regression ? "●" : "○"}</tspan></text>`;
    out += `<rect x="${L}" y="${y + 3}" width="${x(c.exhaustive_experiments)}" height="9" rx="3" fill="#dcdad2"/>`;
    out += `<rect x="${L}" y="${y + 13}" width="${x(c.dep_aware_experiments)}" height="9" rx="3" fill="#16181d"/>`;
    out += `<text x="${L + x(c.exhaustive_experiments) + 6}" y="${y + 11}" style="font-family:var(--mono)">${c.exhaustive_experiments}</text>`;
    out += `<text x="${L + x(c.dep_aware_experiments) + 6}" y="${y + 22}" style="font-family:var(--mono);fill:#16181d">${c.dep_aware_experiments}</text>`;
  });
  out += `</svg><div class="legend"><span><i class="lg" style="background:#dcdad2"></i>Exhaustive</span><span><i class="lg" style="background:#16181d"></i>Dependency-aware</span><span style="color:#c42b1c">● regression</span><span style="color:#17803d">○ harmless</span></div>`;
  return out;
}
