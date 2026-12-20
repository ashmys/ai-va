"use strict";

const SETUP_ITEMS = [
  {
    id: "llamacpp",
    job: "llamacpp",
    title: "llama.cpp runtime",
    desc: "Runs the model. Missing or too old (needs build 11960+).",
    check: (st) => st.llamacpp.ok,
    info: (st) => st.llamacpp.path ? "installed (" + st.llamacpp.path + ")" : "installed",
    action: { label: "Install llama.cpp", post: "/api/install/llamacpp", note: "~50 MB download into bin/ - nothing else is touched" },
  },
  {
    id: "model",
    job: "model",
    title: "LLM model (default: Qwen3-0.6B-Q8_0.gguf)",
    desc: "Chat model (or LFM3-Omni-2B Q4_K_M). Put .gguf files under user_data/models/.",
    check: (st) => st.model.ok && st.mmproj.ok,
    info: (st) => "installed: " + (st.model.name || st.model.path || "external") + (st.mmproj && st.mmproj.name ? " + " + st.mmproj.name : ""),
    action: { label: "Download LFM3-Omni", post: "/api/install/model", note: "saved under user_data/models/omni/lfm3-omni-2b - downloads with resume" },
  },
  {
    id: "stt",
    job: null,
    title: "STT model (default: Qwen3-ASR-0.6B-Q8_0.gguf)",
    desc: "Optional speech recognition model + mmproj-Qwen3-ASR-0.6B-Q8_0.gguf.",
    check: (st) => !!(st.stt && st.stt.found) || !!(st.model && st.model.ok && st.mmproj && st.mmproj.ok),
    info: (st) => st.stt && st.stt.found ? "installed: " + st.stt.name + " (" + st.stt.engine + ")" : "using active omni model",
    optional: true,
    action: null,
  },
  {
    id: "tts",
    job: "kokoro",
    title: "TTS model & runtime (Kokoro / Chotu / LFM3)",
    desc: "Kokoro ONNX files found locally, but kokoro-onnx is not installed yet.",
    check: (st) => !(st.tts && st.tts.runtime_needed),
    info: (st) => st.tts && st.tts.found ? "installed: " + st.tts.name + " (" + st.tts.engine + ")" : "using configured TTS engine (" + ((st.tts && st.tts.engine) || "lfm3") + ")",
    optional: true,
    action: { label: "Install kokoro-onnx", post: "/api/install/kokoro", note: "runs: python -m pip install kokoro-onnx" },
  },
  {
    id: "server",
    job: null,
    title: "start llama.cpp server",
    desc: "The local llama-server process that serves the model.",
    check: (st) => st.server.up,
    info: (st) => "running (" + (st.server.url || "local") + ")",
    action: { label: "Start", post: "/api/llama/start", note: "loads the model, takes up to a minute on CPU" },
  },
];

let setupVisible = false;
let pollTimer = null;
let autoSetupTriggered = false;

async function checkSetup(force) {
  let st;
  try { st = await api("/api/status"); }
  catch (e) { setStatus("server unreachable", "err"); return; }
  if (st.ready && !(st.tts && st.tts.runtime_needed)) {
    STATE.status = "ok";
    STATE.modelReady = true;
    if (setupVisible || force) hideSetup();
    refreshStatus();
    if (typeof onModelReady === "function") onModelReady();
    return;
  }
  STATE.modelReady = false;
  const depsOk = st.llamacpp && st.llamacpp.ok && st.model && st.model.ok && st.mmproj && st.mmproj.ok && !(st.tts && st.tts.runtime_needed);
  if (depsOk && !(st.server && st.server.error)) {
    STATE.status = "checking";
    setStatus("starting llama-server...", "thinking");
    if (setupVisible) hideSetup();
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(() => checkSetup(false), 1500);
    return;
  }
  STATE.status = "setup";
  setStatus("setup needed", "err");
  renderSetup(st);
  if (!autoSetupTriggered) {
    try {
      const cfg = await api("/api/settings");
      if (cfg.auto_setup) {
        autoSetupTriggered = true;
        runAutoSetup(true);
      }
    } catch (e) {}
  }
}

function renderSetup(st) {
  const rows = $("setupRows");
  rows.innerHTML = "";
  for (const item of SETUP_ITEMS) {
    const ok = item.check(st);
    const row = document.createElement("div");
    row.className = "srow" + (ok ? " ok" : "");
    if (item.job) row.dataset.job = item.job;
    const t = document.createElement("div");
    t.className = "t";
    t.textContent = item.title;
    row.appendChild(t);
    const d = document.createElement("div");
    d.className = "d";
    d.textContent = ok ? (item.info ? item.info(st) : "installed")
      : (item.id === "server" && st.server && st.server.error ? st.server.error
        : (item.id === "model" && st.model && st.model.ok && !st.mmproj.ok
          ? "model found (" + (st.model.name || st.model.path) + "), missing matching mmproj" : item.desc));
    row.appendChild(d);
    if (!ok && item.action) {
      const bar = document.createElement("div");
      bar.className = "bar hidden";
      bar.innerHTML = "<i></i>";
      row.appendChild(bar);
      const log = document.createElement("div");
      log.className = "slog";
      row.appendChild(log);
      const btnRow = document.createElement("div");
      btnRow.className = "row actions";
      const btn = document.createElement("button");
      btn.className = "btn";
      btn.textContent = item.action.label;
      btn.addEventListener("click", () => runInstall(item, btn));
      btnRow.appendChild(btn);
      if (item.id === "tts" && st.tts) {
        const cmdText = st.tts.install_cmd || st.tts.global_cmd || "pip install kokoro-onnx";
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "btn ghost";
        copyBtn.textContent = "Copy command";
        copyBtn.title = cmdText;
        copyBtn.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(cmdText);
            toast("copied: " + cmdText);
          } catch (e) {
            window.prompt("Copy and run in cmd / terminal:", cmdText);
          }
        });
        btnRow.appendChild(copyBtn);
        const cmdHint = document.createElement("div");
        cmdHint.className = "slog";
        cmdHint.textContent = "Terminal (global): " + (st.tts.global_cmd || "pip install kokoro-onnx") + "\nActive Python: " + cmdText;
        row.appendChild(cmdHint);
      }
      row.appendChild(btnRow);
    }
    rows.appendChild(row);
  }
  $("setup").classList.remove("hidden");
  setupVisible = true;
  pollProgress();
}

async function runInstall(item, btn) {
  const yes = confirm(item.action.label + "?\n" + (item.action.note || ""));
  if (!yes) return;
  btn.disabled = true;
  btn.textContent = "working...";
  const row = btn.closest(".srow");
  row.querySelector(".bar").classList.remove("hidden");
  try { await apiPost(item.action.post); }
  catch (e) {
    toast("could not start: " + e.message);
    btn.disabled = false;
    btn.textContent = item.action.label;
  }
}

async function pollProgress() {
  if (!setupVisible) return;
  let prog;
  try { prog = await api("/api/install/progress"); } catch (e) { prog = {}; }
  for (const key of ["llamacpp", "model", "kokoro"]) {
    const j = prog[key];
    if (!j) continue;
    const row = $("setupRows").querySelector('[data-job="' + key + '"]');
    if (!row || row.classList.contains("ok")) continue;
    if (j.running || j.error) {
      const bar = row.querySelector(".bar");
      if (bar) bar.classList.remove("hidden");
      const fill = row.querySelector(".bar > i");
      if (fill) fill.style.width = (j.pct || 0) + "%";
      const log = row.querySelector(".slog");
      if (log) log.textContent = (j.error ? "error: " + j.error : (j.log || []).slice(-3).join("\n"));
    }
  }
  const autoJob = prog.auto;
  const autoLog = $("setupAutoLog");
  if (autoLog && autoJob && (autoJob.running || autoJob.error || (autoJob.log || []).length)) {
    autoLog.textContent = autoJob.error
      ? "auto setup error: " + autoJob.error
      : (autoJob.log || []).slice(-4).join("\n");
  }
  pollTimer = setTimeout(() => { pollProgress(); refreshSetupState(); }, 1200);
}

async function runAutoSetup(silent) {
  if (!silent) {
    const ok = confirm("Run auto setup? This will detect your GPU, install missing llama.cpp/model files, and start llama-server.");
    if (!ok) return;
  }
  const btn = $("setupAuto");
  if (btn) { btn.disabled = true; btn.textContent = "setting up..."; }
  try {
    await apiPost("/api/install/auto");
    toast("auto setup started");
  } catch (e) {
    toast("auto setup failed: " + e.message);
    if (btn) { btn.disabled = false; btn.textContent = "Auto setup all"; }
  }
}

async function refreshSetupState() {
  try {
    const st = await api("/api/status");
    if (st.ready) {
      hideSetup();
      STATE.status = "ok";
      STATE.modelReady = true;
      refreshStatus();
      if (typeof onModelReady === "function") onModelReady();
      toast("setup complete - you are ready");
    } else if (!setupVisible) {
      renderSetup(st);
    } else {
      const rows = $("setupRows").querySelectorAll(".srow");
      const checks = SETUP_ITEMS.map((item) => item.check(st));
      rows.forEach((row, i) => {
        if (checks[i] && !row.classList.contains("ok")) {
          row.classList.add("ok");
          const d = row.querySelector(".d");
          if (d) d.textContent = "installed";
        }
      });
    }
  } catch (e) {}
}

function hideSetup() {
  $("setup").classList.add("hidden");
  setupVisible = false;
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
}

function bindSetup() {
  const autoBtn = $("setupAuto");
  if (autoBtn) autoBtn.addEventListener("click", () => runAutoSetup(false));
  $("setupClose").addEventListener("click", hideSetup);
  $("setupRetry").addEventListener("click", () => checkSetup(true));
}
