"use strict";

let statusTimer = null;
let deviceProfiles = null;
let currentProfile = "optimized";

const LANGS = ["en", "zh", "es", "fr", "de", "ja", "ko", "ru", "pt", "it", "ar",
  "hi", "tr", "pl", "nl", "vi", "id", "th"];

function setDrawerOpen(open) {
  $("drawer").classList.toggle("hidden", !open);
  $("gear").classList.toggle("active", open);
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

function syncDspSubUI() {
  const on = !!($("sDspEnabled") && $("sDspEnabled").checked);
  const sub = $("dspSubChecks");
  if (sub) sub.classList.toggle("disabled", !on);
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
    info.textContent = "Default baseline: ctx 4096, ngl 0, TTS full, gate 25%";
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
  if (preset.mic_threshold !== undefined) {
    STATE.settings.mic_threshold = Number(preset.mic_threshold);
    updateMicMeterUI(0);
  }
  if (preset.wait_for_ai_voice !== undefined) {
    $("sWaitAiVoice").value = preset.wait_for_ai_voice ? "wait" : "interrupt";
  }
  if (preset.echo_cancel !== undefined) $("sEcho").checked = !!preset.echo_cancel;
  if (preset.noise_suppress !== undefined) $("sNoise").checked = !!preset.noise_suppress;
  if (preset.auto_gain !== undefined) $("sGain").checked = !!preset.auto_gain;
  if (preset.dsp_enabled !== undefined && $("sDspEnabled")) $("sDspEnabled").checked = !!preset.dsp_enabled;
  if (preset.dsp_hpf !== undefined && $("sDspHpf")) $("sDspHpf").checked = !!preset.dsp_hpf;
  if (preset.dsp_spectral !== undefined && $("sDspSpectral")) $("sDspSpectral").checked = !!preset.dsp_spectral;
  if (preset.dsp_gate !== undefined && $("sDspGate")) $("sDspGate").checked = !!preset.dsp_gate;
  syncDspSubUI();
}

function bindMicThresholdDrag() {
  const meter = $("micMeter");
  if (!meter) return;
  let dragging = false;
  const setFromEvent = (ev) => {
    const rect = meter.getBoundingClientRect();
    const frac = Math.max(0.02, Math.min(0.98, (ev.clientX - rect.left) / Math.max(1, rect.width)));
    STATE.settings.mic_threshold = Math.round(frac * 100) / 100;
    updateMicMeterUI(0);
    if (currentProfile !== "manual") setProfileUI("manual");
  };
  meter.addEventListener("pointerdown", (ev) => {
    dragging = true;
    meter.setPointerCapture(ev.pointerId);
    setFromEvent(ev);
  });
  meter.addEventListener("pointermove", (ev) => {
    if (!dragging) return;
    setFromEvent(ev);
  });
  const end = (ev) => {
    if (!dragging) return;
    dragging = false;
    try { meter.releasePointerCapture(ev.pointerId); } catch (e) {}
  };
  meter.addEventListener("pointerup", end);
  meter.addEventListener("pointercancel", end);
  meter.addEventListener("keydown", (ev) => {
    const cur = getMicThresholdFraction();
    if (ev.key === "ArrowLeft" || ev.key === "ArrowDown") {
      ev.preventDefault();
      STATE.settings.mic_threshold = Math.max(0.02, Math.round((cur - 0.02) * 100) / 100);
      updateMicMeterUI(0);
      if (currentProfile !== "manual") setProfileUI("manual");
    } else if (ev.key === "ArrowRight" || ev.key === "ArrowUp") {
      ev.preventDefault();
      STATE.settings.mic_threshold = Math.min(0.98, Math.round((cur + 0.02) * 100) / 100);
      updateMicMeterUI(0);
      if (currentProfile !== "manual") setProfileUI("manual");
    }
  });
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
  bindMicThresholdDrag();
  $("gear").addEventListener("click", () => {
    const open = $("drawer").classList.contains("hidden");
    if (open) openDrawer();
    else closeDrawer();
  });
  const backBtn = $("drawerBack");
  if (backBtn) backBtn.addEventListener("click", closeDrawer);
  $("sSave").addEventListener("click", saveSettings);
  $("sRestart").addEventListener("click", restartLlama);
  const delBtn = $("sDeleteAll");
  if (delBtn) {
    delBtn.addEventListener("click", () => {
      if (!confirm("Delete all saved chat history? This cannot be undone.")) return;
      wsSend({ type: "delete_sessions" });
      toast("all saved sessions deleted");
    });
  }
  const autoBtn = $("sAutoSetupBtn");
  if (autoBtn) autoBtn.addEventListener("click", retryAutoSetupFromSettings);
  document.querySelectorAll("#drawer .prof-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyProfilePreset(btn.dataset.profile));
  });
  ["sCtx", "sNgl", "sStyle", "sTtsMode", "sWaitAiVoice", "sEcho", "sNoise", "sGain", "sDspEnabled", "sDspHpf", "sDspSpectral", "sDspGate"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("change", () => {
      if (id === "sDspEnabled") syncDspSubUI();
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
  if ($("sAudioInputMode")) $("sAudioInputMode").value = s.audio_input_mode || "16khz_mono";
  if ($("sChotuUrl")) $("sChotuUrl").value = s.chotu_url || "";
  if ($("sModelDirs")) $("sModelDirs").value = Array.isArray(s.model_dirs) ? s.model_dirs.join("\n") : (s.model_dirs || "");
  if (typeof syncModelUI === "function") syncModelUI(true);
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
  if ($("sDspEnabled")) $("sDspEnabled").checked = s.dsp_enabled === true;
  if ($("sDspHpf")) $("sDspHpf").checked = s.dsp_hpf !== false;
  if ($("sDspSpectral")) $("sDspSpectral").checked = s.dsp_spectral !== false;
  if ($("sDspGate")) $("sDspGate").checked = s.dsp_gate !== false;
  syncDspSubUI();
  $("sMaximized").checked = s.start_maximized !== false;
  $("sAutoSetup").checked = s.auto_setup === true;
  if ($("sSaveHistorySetting")) $("sSaveHistorySetting").checked = s.save_chat !== false;
  if ($("sWaitAiVoice")) $("sWaitAiVoice").value = s.wait_for_ai_voice !== false ? "wait" : "interrupt";
  STATE.settings.mic_threshold = (s.mic_threshold === undefined || s.mic_threshold === null) ? 0.25 : Number(s.mic_threshold);
  updateMicMeterUI(0);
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
    audio_input_mode: $("sAudioInputMode") ? $("sAudioInputMode").value : "16khz_mono",
    model_dirs: $("sModelDirs") ? $("sModelDirs").value.split(/\r?\n/).map((x) => x.trim()).filter(Boolean) : [],
    llm_model: $("sLlmModel") ? $("sLlmModel").value : "",
    model: $("sLlmModel") && $("sLlmModel").value ? $("sLlmModel").value : (STATE.settings.model || ""),
    asr_model: $("sAsrModel") ? $("sAsrModel").value : "",
    tts_model: $("sTtsModel") ? $("sTtsModel").value : "",
    chotu_url: $("sChotuUrl") ? $("sChotuUrl").value.trim() : "",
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
    dsp_enabled: $("sDspEnabled") ? $("sDspEnabled").checked : false,
    dsp_hpf: $("sDspHpf") ? $("sDspHpf").checked : true,
    dsp_spectral: $("sDspSpectral") ? $("sDspSpectral").checked : true,
    dsp_gate: $("sDspGate") ? $("sDspGate").checked : true,
    start_maximized: $("sMaximized").checked,
    auto_setup: $("sAutoSetup").checked,
    save_chat: $("sSaveHistorySetting") ? $("sSaveHistorySetting").checked : true,
    wait_for_ai_voice: $("sWaitAiVoice") ? $("sWaitAiVoice").value === "wait" : true,
    mic_threshold: getMicThresholdFraction(),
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
