"use strict";

let statusTimer = null;
let deviceProfiles = null;
let currentProfile = "optimized";

const LANGS = ["en", "zh", "es", "fr", "de", "ja", "ko", "ru", "pt", "it", "ar",
  "hi", "tr", "pl", "nl", "vi", "id", "th"];

function setDrawerOpen(open) {
  $("drawer").classList.toggle("hidden", !open);
  $("gear").classList.toggle("on", open);
  $("gear").setAttribute("aria-pressed", String(open));
  if (open) {
    if (!statusTimer) statusTimer = setInterval(refreshMetrics, 3000);
    MicMeter.start();
    updateMicMeterUI(0);
  } else {
    if (statusTimer) {
      clearInterval(statusTimer);
      statusTimer = null;
    }
    MicMeter.stop();
  }
}

function bindSettingsTabs() {
  const btns = document.querySelectorAll("#drawer .tab-btn");
  const panes = document.querySelectorAll("#drawer .tab-pane");
  btns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      btns.forEach((b) => {
        const active = b.dataset.tab === target;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", String(active));
      });
      panes.forEach((p) => {
        p.classList.toggle("active", p.dataset.pane === target);
      });
    });
  });
}

function setProfileUI(profile) {
  currentProfile = profile || "manual";
  document.querySelectorAll("#drawer .prof-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.profile === currentProfile);
  });
  const info = $("sProfileInfo");
  if (!info || !deviceProfiles) return;
  const d = deviceProfiles.device || {};
  const ramGb = d.ram_mb ? (d.ram_mb / 1024).toFixed(1) + " GB RAM" : "RAM unknown";
  const gpuText = d.gpu ? (d.gpu_name || "GPU") + " (" + (d.gpu_backend || "gpu") + ")" : "CPU only";
  if (currentProfile === "default") {
    info.textContent = "Default baseline: ctx 4096, ngl 0, TTS full, sensitivity 45";
  } else if (currentProfile === "optimized") {
    const opt = deviceProfiles.optimized || {};
    info.textContent = "Detected: " + gpuText + ", " + ramGb + " -> ctx " + opt.ctx + ", ngl " + opt.ngl + ", TTS " + opt.tts_mode;
  } else {
    info.textContent = "Manual configuration active (custom values kept as set below)";
  }
}

function applyProfilePreset(profile) {
  if (!deviceProfiles) {
    setProfileUI(profile);
    return;
  }
  setProfileUI(profile);
  if (profile === "manual") return;
  const preset = deviceProfiles[profile];
  if (!preset) return;
  if (preset.ctx !== undefined) $("sCtx").value = String(preset.ctx);
  if (preset.ngl !== undefined) $("sNgl").value = String(preset.ngl);
  if (preset.style !== undefined) $("sStyle").value = preset.style;
  if (preset.tts_mode !== undefined) $("sTtsMode").value = preset.tts_mode;
  if (preset.mic_sensitivity !== undefined) {
    $("sMicSens").value = String(preset.mic_sensitivity);
    STATE.settings.mic_sensitivity = preset.mic_sensitivity;
    updateMicSensLabel();
  }
  if (preset.wait_for_ai_voice !== undefined) {
    $("sWaitAiVoice").value = preset.wait_for_ai_voice ? "wait" : "interrupt";
  }
  if (preset.echo_cancel !== undefined) $("sEcho").checked = !!preset.echo_cancel;
  if (preset.noise_suppress !== undefined) $("sNoise").checked = !!preset.noise_suppress;
  if (preset.auto_gain !== undefined) $("sGain").checked = !!preset.auto_gain;
  updateMicMeterUI(0);
}

function updateMicSensLabel() {
  const el = $("sMicSens");
  const lab = $("sMicSensVal");
  if (!el || !lab) return;
  lab.textContent = el.value + " / 100 (lower ignores more background noise)";
}

function formatStatusMetrics(st) {
  const lines = [];
  const lc = st.llamacpp || {};
  lines.push("llama.cpp : " + (lc.ok ? "ok" : "missing/old")
    + (lc.build ? " (build " + lc.build + ")" : ""));
  lines.push("model     : " + (st.model && st.model.ok ? "ok" : "missing"));
  lines.push("mmproj    : " + (st.mmproj && st.mmproj.ok ? "ok" : "missing"));
  const sub = st.subprocess || {};
  if (sub.external) {
    lines.push("process   : external (" + (st.server && st.server.up ? "up" : "down") + ")");
  } else {
    const state = sub.running ? "running (PID " + sub.pid + ", :" + sub.port + ")" : "stopped";
    lines.push("process   : " + state + (st.server && st.server.up ? " [up]" : " [down]"));
  }
  const ram = st.ram || {};
  if (ram.total_mb > 0) {
    lines.push("RAM       : " + ram.used_mb + " / " + ram.total_mb + " MB (" + ram.pct + "%)");
  }
  const gpu = st.gpu || {};
  if (gpu.ok) {
    let g = (gpu.name || "GPU") + " [" + (gpu.backend || "gpu") + "]";
    if (gpu.util_pct !== null && gpu.util_pct !== undefined) g += " " + gpu.util_pct + "%";
    if (gpu.vram_total_mb) g += " (" + gpu.vram_used_mb + "/" + gpu.vram_total_mb + " MB)";
    lines.push("GPU       : " + g);
    const lb = gpu.llama_backend || (lc.backend || "unknown");
    lines.push("accel     : llama.cpp=" + lb + ", ngl=" + (gpu.ngl ?? 0)
      + (gpu.mismatch ? " [WARNING: CPU build!]" : ""));
  } else {
    lines.push("GPU       : none (CPU mode)");
  }
  return lines.join("\n");
}

async function refreshMetrics() {
  if ($("drawer").classList.contains("hidden")) return;
  try {
    const st = await api("/api/status");
    const box = $("sMetrics");
    if (box) box.textContent = formatStatusMetrics(st);
  } catch (e) {}
}

function bindSettings() {
  setDrawerOpen(false);
  bindSettingsTabs();
  $("gear").addEventListener("click", () => {
    const open = $("drawer").classList.contains("hidden");
    if (open) openDrawer();
    else closeDrawer();
  });
  $("drawerClose").addEventListener("click", closeDrawer);
  $("sSave").addEventListener("click", saveSettings);
  $("sRestart").addEventListener("click", restartLlama);
  const autoBtn = $("sAutoSetupBtn");
  if (autoBtn) autoBtn.addEventListener("click", retryAutoSetupFromSettings);
  const saveCheck = $("sSaveHistorySetting");
  if (saveCheck) {
    saveCheck.addEventListener("change", () => {
      const sideSave = $("sSaveHistory");
      if (sideSave) sideSave.checked = saveCheck.checked;
    });
  }
  document.querySelectorAll("#drawer .prof-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyProfilePreset(btn.dataset.profile));
  });
  const sens = $("sMicSens");
  if (sens) {
    sens.addEventListener("input", () => {
      STATE.settings.mic_sensitivity = parseInt(sens.value, 10) || 45;
      updateMicSensLabel();
      updateMicMeterUI(0);
      if (currentProfile !== "manual") setProfileUI("manual");
    });
  }
  ["sCtx", "sNgl", "sStyle", "sTtsMode", "sWaitAiVoice", "sEcho", "sNoise", "sGain"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("change", () => {
      if (currentProfile !== "manual") setProfileUI("manual");
    });
  });
}

async function loadSettings() {
  const [s, prof] = await Promise.all([
    api("/api/settings"),
    api("/api/device/profiles").catch(() => null),
  ]);
  if (prof) deviceProfiles = prof;
  $("sVoice").value = s.tts_voice || "female";
  $("sTtsAccent").value = s.tts_accent || "auto-us";
  $("sAsrEngine").value = s.asr_engine || "lfm3";
  $("sAsrUrl").value = s.asr_url || "";
  $("sTtsEngine").value = s.tts_engine || "lfm3";
  $("sKokoroUrl").value = s.kokoro_url || "http://127.0.0.1:8880";
  $("sKokoroVoice").value = s.kokoro_voice || "af_heart";
  $("sTtsMode").value = s.tts_mode || "full";
  $("sTtsTemp").value = String(s.tts_temp ?? 0.4);
  $("sTtsRepeat").value = String(s.tts_repeat_penalty ?? 1.2);
  $("sStyle").value = s.style || "short";
  $("sLang").value = s.lang || "auto";
  $("sCtx").value = String(s.ctx || 4096);
  $("sNgl").value = String(s.ngl ?? 0);
  $("sLlamaServer").value = s.llama_server || "";
  $("sBaseUrl").value = s.base_url || "";
  $("sApiKey").value = s.api_key || "";
  $("sEcho").checked = s.echo_cancel !== false;
  $("sNoise").checked = s.noise_suppress !== false;
  $("sGain").checked = s.auto_gain !== false;
  $("sMaximized").checked = s.start_maximized !== false;
  $("sAutoSetup").checked = s.auto_setup === true;
  if ($("sSaveHistorySetting")) $("sSaveHistorySetting").checked = s.save_chat !== false;
  if ($("sWaitAiVoice")) $("sWaitAiVoice").value = s.wait_for_ai_voice !== false ? "wait" : "interrupt";
  if ($("sMicSens")) {
    $("sMicSens").value = String(s.mic_sensitivity ?? 45);
    STATE.settings.mic_sensitivity = s.mic_sensitivity ?? 45;
    updateMicSensLabel();
  }
  setProfileUI(s.config_profile || "optimized");
  const st = await api("/api/status");
  const box = $("sMetrics");
  if (box) box.textContent = formatStatusMetrics(st);
  $("sStatus").textContent = st.llamacpp.path ? "llama.cpp: " + st.llamacpp.path + " (build " + st.llamacpp.build + ")"
    : "llama.cpp: not found";
  if (st.model.path) $("sStatus").textContent += "\nmodel: " + st.model.path;
  $("sStatus").textContent += "\nsettings: user_data/settings.json";
}

async function openDrawer() {
  try {
    await loadSettings();
    setDrawerOpen(true);
  } catch (e) {
    toast("cannot load settings: " + e.message);
  }
}

function closeDrawer() { setDrawerOpen(false); }

async function saveSettings() {
  const patch = {
    config_profile: currentProfile,
    tts_voice: $("sVoice").value,
    tts_accent: $("sTtsAccent").value,
    asr_engine: $("sAsrEngine").value,
    asr_url: $("sAsrUrl").value.trim(),
    tts_engine: $("sTtsEngine").value,
    kokoro_url: $("sKokoroUrl").value.trim(),
    kokoro_voice: $("sKokoroVoice").value.trim() || "af_heart",
    tts_mode: $("sTtsMode").value,
    tts_temp: parseFloat($("sTtsTemp").value) || 0.4,
    tts_repeat_penalty: parseFloat($("sTtsRepeat").value) || 1.2,
    style: $("sStyle").value,
    lang: $("sLang").value,
    ctx: parseInt($("sCtx").value, 10) || 4096,
    ngl: parseInt($("sNgl").value, 10) || 0,
    llama_server: $("sLlamaServer").value.trim(),
    base_url: $("sBaseUrl").value.trim(),
    api_key: $("sApiKey").value.trim(),
    echo_cancel: $("sEcho").checked,
    noise_suppress: $("sNoise").checked,
    auto_gain: $("sGain").checked,
    start_maximized: $("sMaximized").checked,
    auto_setup: $("sAutoSetup").checked,
    save_chat: $("sSaveHistorySetting") ? $("sSaveHistorySetting").checked : true,
    wait_for_ai_voice: $("sWaitAiVoice") ? $("sWaitAiVoice").value === "wait" : true,
    mic_sensitivity: $("sMicSens") ? (parseInt($("sMicSens").value, 10) || 45) : 45,
  };
  const oldServer = {
    ctx: STATE.settings.ctx,
    ngl: STATE.settings.ngl,
    llama_server: STATE.settings.llama_server,
    base_url: STATE.settings.base_url,
  };
  try { await apiPost("/api/settings", patch); }
  catch (e) { toast("save failed: " + e.message); return; }
  Object.assign(STATE.settings, patch);
  STATE.settings.voice = patch.tts_voice;
  if ($("sSaveHistory")) $("sSaveHistory").checked = patch.save_chat;
  wsSend({ type: "set_save", on: patch.save_chat });
  const needsRestart = patch.ctx !== oldServer.ctx || patch.ngl !== oldServer.ngl
    || patch.llama_server !== oldServer.llama_server || patch.base_url !== oldServer.base_url;
  if (needsRestart) {
    STATE.modelReady = false;
    refreshStatus();
    await restartLlama(true);
  }
  if (STATE.voiceMode) {
    Mic.stop();
    try { await Mic.start(); } catch (e) { toast("microphone restarted with error: " + e.message); }
  }
  toast("settings saved" + (needsRestart ? " - llama.cpp restarted" : ""));
}

async function restartLlama(silent) {
  $("sStatus").textContent = "restarting llama.cpp...";
  try {
    await apiPost("/api/llama/restart");
    const t0 = Date.now();
    const tick = setInterval(async () => {
      try {
        const st = await api("/api/status");
        if (st.server.up) {
          clearInterval(tick);
          STATE.modelReady = true;
          refreshStatus();
          if (typeof onModelReady === "function") onModelReady();
          $("sStatus").textContent = "llama.cpp is up";
          if (!silent) toast("llama.cpp restarted");
        } else if (Date.now() - t0 > 120000) {
          clearInterval(tick);
          $("sStatus").textContent = st.server.error || "llama.cpp did not come up";
        }
      } catch (e) { clearInterval(tick); }
    }, 1500);
  } catch (e) {
    $("sStatus").textContent = "restart failed: " + e.message;
  }
}

async function retryAutoSetupFromSettings() {
  const btn = $("sAutoSetupBtn");
  if (btn) { btn.disabled = true; btn.textContent = "setting up..."; }
  $("sStatus").textContent = "running auto setup...";
  try {
    await apiPost("/api/install/auto");
    toast("auto setup started");
    const t0 = Date.now();
    const tick = setInterval(async () => {
      try {
        const prog = await api("/api/install/progress");
        const j = prog.auto || {};
        if (j.error) {
          clearInterval(tick);
          $("sStatus").textContent = "auto setup error: " + j.error;
          if (btn) { btn.disabled = false; btn.textContent = "Retry auto setup"; }
        } else if (j.done) {
          clearInterval(tick);
          $("sStatus").textContent = "auto setup complete";
          if (btn) { btn.disabled = false; btn.textContent = "Retry auto setup"; }
          refreshMetrics();
          toast("auto setup complete");
        } else if ((j.log || []).length) {
          $("sStatus").textContent = (j.log || []).slice(-3).join("\n");
        } else if (Date.now() - t0 > 300000) {
          clearInterval(tick);
          if (btn) { btn.disabled = false; btn.textContent = "Retry auto setup"; }
        }
      } catch (e) {
        clearInterval(tick);
        if (btn) { btn.disabled = false; btn.textContent = "Retry auto setup"; }
      }
    }, 1500);
  } catch (e) {
    $("sStatus").textContent = "auto setup failed: " + e.message;
    if (btn) { btn.disabled = false; btn.textContent = "Retry auto setup"; }
  }
}
