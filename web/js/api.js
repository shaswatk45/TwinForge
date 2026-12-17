// Thin client for the TwinForge HTTP API.

async function req(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
  return data;
}

export const api = {
  topology: () => req("GET", "/api/topology"),
  presets: () => req("GET", "/api/presets"),
  plan: (p) => req("POST", "/api/plan", p),
  startRun: (p) => req("POST", "/api/runs", p),
  runs: () => req("GET", "/api/runs"),
  run: (id) => req("GET", `/api/runs/${id}`),
  evaluation: () => req("GET", "/api/evaluation"),

  // Live stream of a run: handlers = { plan, condition, done, error }
  stream(id, handlers) {
    const es = new EventSource(`/api/runs/${id}/events`);
    let finished = false;
    // ("failed", not "error": "error" is EventSource's own connection event)
    for (const kind of ["plan", "condition", "done", "failed"]) {
      es.addEventListener(kind, (e) => {
        if (finished) return;
        const data = JSON.parse(e.data);
        if (kind === "done" || kind === "failed") { finished = true; es.close(); }
        handlers[kind === "failed" ? "error" : kind]?.(data);
      });
    }
    // If the stream drops, fall back to polling the run until it finishes.
    es.onerror = () => {
      if (finished) return;
      es.close();
      const poll = async () => {
        if (finished) return;
        try {
          const r = await req("GET", `/api/runs/${id}`);
          if (r.result) { finished = true; return handlers.done?.(r.result); }
          if (r.error) { finished = true; return handlers.error?.({ message: r.error }); }
        } catch { /* server busy, retry */ }
        setTimeout(poll, 1000);
      };
      poll();
    };
    return es;
  },
};

// ---------- small helpers ----------
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "html") n.innerHTML = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return n;
}

export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const pct = (x, d = 1) => `${(x * 100).toFixed(d)}%`;
export const ms = (x) => (x >= 1000 ? `${(x / 1000).toFixed(2)} s` : `${Math.round(x)} ms`);
export const signed = (x, d = 0) => `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(d)}%`;

export const VERDICT_LABEL = { PROMOTE: "PROMOTE", BLOCK: "BLOCK", PROMOTE_WITH_CAUTION: "CAUTION", RUNNING: "RUNNING" };
export const verdictColor = (v) => (v === "PROMOTE" ? "#17803d" : v === "BLOCK" ? "#c42b1c" : v === "RUNNING" ? "#16181d" : "#b26b00");

export function badge(v, small = false) {
  return `<span class="badge ${v}${small ? " sm" : ""}">${VERDICT_LABEL[v] || v}</span>`;
}

export const FAULT_ORDER = ["network_latency", "pool_exhaustion", "pod_kill", "cpu_pressure", "dependency_outage"];
export const FAULT_NAME = {
  network_latency: "Latency +300 ms",
  pool_exhaustion: "Pool → 15%",
  pod_kill: "Kill 60% pods",
  cpu_pressure: "CPU ×2.5",
  dependency_outage: "50% errors",
};

export function toast(msg, kind = "error") {
  const t = $("#toast");
  t.textContent = msg;
  t.className = `toast ${kind === "info" ? "info" : ""}`;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 4200);
}

export function timeAgo(epochS) {
  const d = Date.now() / 1000 - epochS;
  if (d < 60) return "just now";
  if (d < 3600) return `${Math.floor(d / 60)} min ago`;
  if (d < 86400) return `${Math.floor(d / 3600)} h ago`;
  return new Date(epochS * 1000).toLocaleString();
}
