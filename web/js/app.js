// TwinForge Console — entry point and hash router.

import { api, $, $$, toast } from "./api.js";
import { initVerify, openRun } from "./verify.js";
import { initRuns, renderRuns, renderResearch, renderAbout } from "./pages.js";

let topo = null;

function show(view) {
  $$(".view").forEach((v) => v.classList.toggle("hidden", v.id !== `view-${view}`));
  $$("#tabs a").forEach((a) => a.classList.toggle("on", a.dataset.view === view));
}

async function route() {
  const [, view = "verify", arg] = location.hash.replace(/^#/, "").split("/");
  const v = ["verify", "runs", "research", "about"].includes(view) ? view : "verify";
  show(v);
  if (v === "verify" && arg) await openRun(arg);
  if (v === "runs") await renderRuns();
  if (v === "research") await renderResearch();
  if (v === "about") renderAbout(topo);
  window.scrollTo({ top: 0 });
}

async function boot() {
  const env = $("#env");
  try {
    const [t, presets] = await Promise.all([api.topology(), api.presets()]);
    topo = t;
    env.classList.add("ok");
    $("#env-text").textContent = `Twin online · ${t.services.length} services`;
    await initVerify(t, presets);
    initRuns();
    window.addEventListener("hashchange", route);
    await route();
  } catch (e) {
    env.classList.add("bad");
    $("#env-text").textContent = "Server unreachable";
    toast(`Cannot reach the TwinForge server: ${e.message}`);
  }
}

boot();
