// SVG renderer for the digital-twin service graph.

const NS = "http://www.w3.org/2000/svg";
const W = 1000, H = 500, NW = 184, NH = 64;

// Hand-tuned layout for the e-commerce twin; other apps fall back to layers.
const LAYOUT = {
  "api-gateway": [500, 58],
  "order-service": [210, 188],
  "inventory-service": [500, 188],
  "auth-service": [790, 188],
  "payment-service": [190, 318],
  "kafka": [130, 444],
  "postgres": [450, 444],
  "redis": [790, 444],
};

function s(tag, attrs = {}, parent) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
}

function layered(topo) {
  const names = topo.services.map((x) => x.name);
  const callees = new Set(topo.dependencies.map((d) => d.callee));
  const depth = Object.fromEntries(names.map((n) => [n, callees.has(n) ? -1 : 0]));
  for (let it = 0; it < names.length; it++)
    for (const d of topo.dependencies)
      if (depth[d.caller] >= 0) depth[d.callee] = Math.max(depth[d.callee], depth[d.caller] + 1);
  const layers = {};
  for (const n of names) (layers[Math.max(0, depth[n])] ??= []).push(n);
  const keys = Object.keys(layers).map(Number).sort((a, b) => a - b);
  const pos = {};
  keys.forEach((k, li) => {
    const row = layers[k];
    row.forEach((n, i) => {
      pos[n] = [((i + 1) * W) / (row.length + 1), 58 + (li * (H - 116)) / Math.max(1, keys.length - 1)];
    });
  });
  return pos;
}

export function createGraph(svg, topo) {
  const pos = topo.services.every((x) => LAYOUT[x.name]) ? LAYOUT : layered(topo);
  const svc = Object.fromEntries(topo.services.map((x) => [x.name, x]));
  svg.innerHTML = "";
  s("defs", {}, svg).innerHTML = `
    <marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M0,0 L10,5 L0,10 z" fill="#bdbab0"/></marker>
    <marker id="arr-hot" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M0,0 L10,5 L0,10 z" fill="#d98a00"/></marker>`;

  const gEdges = s("g", {}, svg);
  const gNodes = s("g", {}, svg);
  const edges = [];
  for (const d of topo.dependencies) {
    const [x1, y1] = pos[d.caller];
    const [x2, y2] = pos[d.callee];
    const sx = x1 + Math.max(-50, Math.min(50, (x2 - x1) * 0.25));
    const sy = y1 + NH / 2;
    const ey = y2 - NH / 2 - 2;
    const my = (sy + ey) / 2;
    const path = s("path", {
      d: `M${sx},${sy} C${sx},${my} ${x2},${my} ${x2},${ey}`,
      class: "edge",
      "marker-end": "url(#arr)",
    }, gEdges);
    if (d.optional) path.setAttribute("stroke-dasharray", "2 5");
    edges.push({ d, path });
  }

  const nodes = {};
  for (const name of Object.keys(svc)) {
    const [x, y] = pos[name];
    const g = s("g", { class: "node", transform: `translate(${x - NW / 2},${y - NH / 2})` }, gNodes);
    s("rect", { class: "halo", x: -4, y: -4, width: NW + 8, height: NH + 8, rx: 16, style: `transform-origin:${NW / 2}px ${NH / 2}px` }, g);
    s("rect", { width: NW, height: NH, rx: 12 }, g);
    const kind = s("text", { class: "kind", x: 14, y: 17 }, g);
    kind.textContent = svc[name].kind;
    const nm = s("text", { class: "nm", x: 14, y: 37 }, g);
    nm.textContent = name;
    const meta = s("text", { class: "meta", x: 14, y: 54 }, g);
    meta.textContent = `pool ${svc[name].capacity}`;
    // utilisation bars (baseline / candidate), shown when inspecting an experiment
    const bars = s("g", { class: "bars", visibility: "hidden" }, g);
    s("rect", { class: "bar-bg", x: NW - 62, y: 44, width: 50, height: 4, rx: 2 }, bars);
    const bb = s("rect", { class: "bar-b", x: NW - 62, y: 44, width: 0, height: 4, rx: 2 }, bars);
    s("rect", { class: "bar-bg", x: NW - 62, y: 51, width: 50, height: 4, rx: 2 }, bars);
    const bc = s("rect", { class: "bar-c", x: NW - 62, y: 51, width: 0, height: 4, rx: 2 }, bars);
    nodes[name] = { g, meta, bars, bb, bc };
  }

  let affected = new Set();

  return {
    setBlast(plan, target, candCap) {
      affected = new Set(plan ? plan.blast_radius.affected : []);
      for (const [name, n] of Object.entries(nodes)) {
        n.g.classList.remove("target", "blast", "out");
        if (!plan) continue;
        if (name === target) n.g.classList.add("target");
        else if (affected.has(name)) n.g.classList.add("blast");
        else n.g.classList.add("out");
        const cap = svc[name].capacity;
        n.meta.textContent = name === target && candCap != null && candCap !== cap ? `pool ${cap} → ${candCap}` : `pool ${cap}`;
      }
      for (const e of edges) {
        const hot = affected.has(e.d.caller) && affected.has(e.d.callee);
        e.path.classList.toggle("hot", hot);
        e.path.setAttribute("marker-end", hot ? "url(#arr-hot)" : "url(#arr)");
      }
    },
    setFlow(on) {
      for (const e of edges) e.path.classList.toggle("flow", on);
    },
    // Show per-service utilisation (baseline vs candidate) for one experiment.
    setHeat(cond) {
      for (const [name, n] of Object.entries(nodes)) {
        if (!cond) { n.bars.setAttribute("visibility", "hidden"); continue; }
        const b = cond.baseline.per_service?.[name]?.utilization ?? 0;
        const c = cond.candidate.per_service?.[name]?.utilization ?? 0;
        n.bars.setAttribute("visibility", "visible");
        n.bb.setAttribute("width", Math.max(1, b * 50));
        n.bc.setAttribute("width", Math.max(1, c * 50));
        n.bc.setAttribute("class", `bar-c ${c > 0.9 ? "hot" : c > 0.7 ? "warm" : ""}`);
      }
    },
  };
}
