"use strict";

let cachedModels = null;

function shortModelName(path) {
  if (!path) return "auto";
  const parts = String(path).replace(/\\/g, "/").split("/");
  return parts[parts.length - 1] || path;
}

async function fetchModels(force) {
  if (cachedModels && !force) return cachedModels;
  cachedModels = await api("/api/models");
  return cachedModels;
}

function populateSelect(id, items, selected, emptyLabel) {
  const sel = $(id);
  if (!sel) return;
  const cur = selected !== undefined ? String(selected || "") : sel.value;
  sel.innerHTML = "";
  if (emptyLabel !== null) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = emptyLabel;
    sel.appendChild(opt);
  }
  for (const item of items || []) {
    const opt = document.createElement("option");
    opt.value = item.path;
    const tag = item.role ? "[" + item.role.toUpperCase() + "] " : "";
    opt.textContent = tag + item.rel;
    if (item.path === cur) opt.selected = true;
    sel.appendChild(opt);
  }
  if (cur && !Array.from(sel.options).some((o) => o.value === cur)) {
    const opt = document.createElement("option");
    opt.value = cur;
    opt.textContent = "[CUSTOM] " + shortModelName(cur);
    opt.selected = true;
    sel.appendChild(opt);
  }
}

async function syncModelUI(force) {
  let data;
  try { data = await fetchModels(force); }
  catch (e) { return; }
  const items = data.items || [];
  const active = data.active || {};
  const llmItems = items.filter((m) => m.role === "llm" || m.role === "omni" || m.role === "a2a");
  const sttItems = items.filter((m) => m.role === "stt" || m.role === "omni");
  const ttsItems = items.filter((m) => m.role === "tts" || m.role === "omni");

  populateSelect("sLlmModel", llmItems, active.llm_model, "auto (user_data/models)");
  populateSelect("sAsrModel", sttItems, active.asr_model, "auto / built-in");
  populateSelect("sTtsModel", ttsItems, active.tts_model, "auto / built-in");

  populateSelect("mpLlm", llmItems, active.llm_model, "auto");
  populateSelect("mpStt", sttItems, active.asr_model, "auto / built-in");
  populateSelect("mpTts", ttsItems, active.tts_model, "auto / built-in");

  const label = $("modelBtnLabel");
  if (label) {
    const name = shortModelName(active.llm_model).replace(/\.gguf$/i, "");
    label.textContent = name.length > 18 ? name.slice(0, 17) + "…" : name;
  }
  await loadSelectedModelSettings(active.llm_model);
}

async function loadSelectedModelSettings(modelPath) {
  const target = modelPath || ($("sLlmModel") ? $("sLlmModel").value : "");
  const keyEl = $("sMsKey");
  if (keyEl) keyEl.textContent = target ? shortModelName(target) : "global default";
  if (!target) return;
  try {
    const res = await api("/api/models/settings?model=" + encodeURIComponent(target));
    const ms = res.settings || {};
    if ($("sMsTemp")) $("sMsTemp").value = ms.temperature ?? "";
    if ($("sMsTopK")) $("sMsTopK").value = ms.top_k ?? "";
    if ($("sMsRep")) $("sMsRep").value = ms.repeat_penalty ?? "";
    if ($("sMsMaxTok")) $("sMsMaxTok").value = ms.max_tokens ?? "";
    if ($("sMsCtx")) $("sMsCtx").value = ms.ctx ?? "";
    if ($("sMsNgl")) $("sMsNgl").value = ms.ngl ?? "";
    if ($("sMsAudioMode")) $("sMsAudioMode").value = ms.audio_input_mode || "";
  } catch (e) {}
}

async function saveSelectedModelSettings() {
  const target = ($("sLlmModel") && $("sLlmModel").value) || (cachedModels && cachedModels.active && cachedModels.active.llm_model) || "";
  if (!target) { toast("select a model first"); return; }
  const settings = {};
  const num = (id, fn) => {
    const el = $(id);
    if (!el || el.value.trim() === "") return;
    const v = fn(el.value);
    if (!isNaN(v)) settings[el.dataset.ms] = v;
  };
  num("sMsTemp", parseFloat);
  num("sMsTopK", (v) => parseInt(v, 10));
  num("sMsRep", parseFloat);
  num("sMsMaxTok", (v) => parseInt(v, 10));
  num("sMsCtx", (v) => parseInt(v, 10));
  num("sMsNgl", (v) => parseInt(v, 10));
  if ($("sMsAudioMode") && $("sMsAudioMode").value) {
    settings.audio_input_mode = $("sMsAudioMode").value;
  }
  try {
    await apiPost("/api/models/settings", { model: target, settings });
    toast("saved settings for " + shortModelName(target));
  } catch (e) {
    toast("failed to save model settings: " + e.message);
  }
}

async function selectRoleModel(role, path) {
  try {
    const res = await apiPost("/api/models/select", { role, path });
    cachedModels = res.models || null;
    if (res.patch) Object.assign(STATE.settings, res.patch);
    await syncModelUI(false);
    if (res.restarting) {
      STATE.modelReady = false;
      refreshStatus();
      toast("switching " + role.toUpperCase() + " model - restarting llama.cpp...");
    } else {
      toast("switched " + role.toUpperCase() + " model");
    }
  } catch (e) {
    toast("model switch failed: " + e.message);
  }
}

function bindModelPicker() {
  const btn = $("modelBtn");
  const pop = $("modelPopover");
  if (!btn || !pop) return;
  const setOpen = (open) => {
    pop.classList.toggle("hidden", !open);
    btn.setAttribute("aria-expanded", String(open));
    if (open) syncModelUI(true);
  };
  btn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    setOpen(pop.classList.contains("hidden"));
  });
  document.addEventListener("click", (ev) => {
    if (!pop.classList.contains("hidden") && !pop.contains(ev.target) && ev.target !== btn && !btn.contains(ev.target)) {
      setOpen(false);
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !pop.classList.contains("hidden")) setOpen(false);
  });
  const bindSel = (id, role) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener("change", () => selectRoleModel(role, el.value));
  };
  bindSel("mpLlm", "llm");
  bindSel("mpStt", "stt");
  bindSel("mpTts", "tts");

  const rescanBtn = $("sRescanModels");
  if (rescanBtn) {
    rescanBtn.addEventListener("click", async () => {
      const raw = $("sModelDirs") ? $("sModelDirs").value : "";
      try {
        cachedModels = await apiPost("/api/models/scan", { model_dirs: raw });
        await syncModelUI(false);
        toast("found " + ((cachedModels.items || []).length) + " model file(s)");
      } catch (e) {
        toast("scan failed: " + e.message);
      }
    });
  }
  const sLlm = $("sLlmModel");
  if (sLlm) sLlm.addEventListener("change", () => loadSelectedModelSettings(sLlm.value));
  const msSave = $("sMsSave");
  if (msSave) msSave.addEventListener("click", saveSelectedModelSettings);
  syncModelUI(false);
}
