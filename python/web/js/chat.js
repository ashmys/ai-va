"use strict";

let chatWs = null;
let chatBackoff = 1000;
let streamEl = null;
let streamText = "";
let msgCount = 0;
let serverDead = false;
let pendingQueue = [];
let turnBubbles = new Map();
let lastPlayBubble = null;
let lastPlayKey = null;

function wsOpen() { return chatWs && chatWs.readyState === 1; }

function wsSend(obj) {
  if (wsOpen()) chatWs.send(JSON.stringify(obj));
}

function wsSendBytes(bytes) {
  if (wsOpen()) chatWs.send(bytes);
}

function connectChat() {
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  chatWs = new WebSocket(proto + location.host + "/ws");
  chatWs.binaryType = "arraybuffer";
  chatWs.onopen = () => { chatBackoff = 1000; };
  chatWs.onmessage = (ev) => {
    if (ev.data instanceof ArrayBuffer) return;
    try { handleMsg(JSON.parse(ev.data)); } catch (e) { console.warn("bad ws msg", e); }
  };
  chatWs.onclose = () => {
    if (serverDead || STATE.status === "setup") return;
    setStatus("reconnecting", "err");
    setTimeout(connectChat, chatBackoff);
    chatBackoff = Math.min(chatBackoff * 2, 8000);
  };
}

function flushPendingQueue() {
  if (!STATE.modelReady || pendingQueue.length === 0) return;
  const waitForAi = STATE.settings.wait_for_ai_voice !== false;
  if (waitForAi && STATE.speaking) return;
  const next = pendingQueue.shift();
  const input = $("input");
  if (input && input.value.trim() === next) {
    input.value = "";
    input.style.height = "auto";
  }
  setSttBar("");
  wsSend({ type: "chat", text: next });
  STATE.thinking = true;
  refreshStatus();
}

function onModelReady() {
  flushPendingQueue();
}

function onAiSpeechFinished() {
  flushPendingQueue();
}

function submitOrQueueInput(text, fromVoice) {
  const val = (text || "").trim();
  if (!val || !wsOpen()) return;
  if (!STATE.modelReady) {
    pendingQueue.push(val);
    setSttBar("Waiting for model to load before sending...", "waiting");
    const input = $("input");
    if (fromVoice && input) {
      input.value = val;
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 132) + "px";
    }
    return;
  }
  const waitForAi = STATE.settings.wait_for_ai_voice !== false;
  if (waitForAi && STATE.speaking) {
    pendingQueue.push(val);
    setSttBar("Waiting for AI voice to finish before sending...", "waiting");
    const input = $("input");
    if (fromVoice && input) {
      input.value = val;
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 132) + "px";
    }
    return;
  }
  if (!waitForAi && (STATE.speaking || STATE.thinking)) {
    interruptAI();
  }
  const input = $("input");
  if (input) {
    input.value = "";
    input.style.height = "auto";
  }
  setSttBar("");
  wsSend({ type: "chat", text: val });
  STATE.thinking = true;
  refreshStatus();
}

function handleMsg(m) {
  const t = m.type;
  if (t === "ready") {
    STATE.settings = m.settings || {};
    renderHistory(m.history || []);
    if (STATE.status !== "setup") refreshStatus();
  } else if (t === "history") {
    renderHistory(m.history || []);
  } else if (t === "stt_state") {
    if (m.state === "transcribing") setSttBar("Transcribing audio...", "transcribing");
    else if (m.state === "idle") setSttBar("");
  } else if (t === "stt_result") {
    const text = (m.text || "").trim();
    if (!text) {
      setSttBar("");
      return;
    }
    const input = $("input");
    if (input) {
      input.value = text;
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 132) + "px";
    }
    submitOrQueueInput(text, true);
  } else if (t === "user") {
    STATE.thinking = false;
    const b = addBubble("user", m.text);
    if (m.lang) addMetaTags(b, [LANG_NAMES[m.lang] || m.lang.toUpperCase()]);
  } else if (t === "turn") {
    streamText = "";
    streamEl = addBubble("assistant", "");
    streamEl.classList.add("thinking");
    if (m.id !== undefined) {
      streamEl.dataset.turnId = String(m.id);
      turnBubbles.set(String(m.id), streamEl);
    }
    STATE.thinking = true;
    refreshStatus();
    scrollBottom();
  } else if (t === "text") {
    if (!streamEl) {
      streamEl = addBubble("assistant", "");
      STATE.thinking = true;
    }
    streamEl.classList.remove("thinking");
    streamText += m.delta;
    const tEl = streamEl.querySelector(".msg-text");
    if (tEl) tEl.textContent = streamText;
    else streamEl.textContent = streamText;
    scrollBottom();
  } else if (t === "done") {
    if (streamEl) {
      streamEl.classList.remove("thinking");
      if (m.partial) streamEl.classList.add("cut");
      const tags = [];
      if (m.lang) { streamEl.dataset.lang = m.lang; tags.push(LANG_NAMES[m.lang] || m.lang.toUpperCase()); }
      if (typeof m.tps === "number" && m.tps > 0) tags.push(m.tps.toFixed(1) + " tok/s");
      if (tags.length) addMetaTags(streamEl, tags);
    }
    streamEl = null;
    STATE.thinking = false;
    refreshStatus();
  } else if (t === "audio") {
    let target = null;
    let key = null;
    if (m.turn_id !== undefined && turnBubbles.has(String(m.turn_id))) {
      target = turnBubbles.get(String(m.turn_id));
      key = "t" + String(m.turn_id);
    } else if (lastPlayBubble) {
      target = lastPlayBubble;
      key = lastPlayKey || ("b" + target.dataset.idx);
    }
    Speaker.push(m.data, target, key);
  } else if (t === "interrupted") {
    if (streamEl) {
      streamEl.classList.remove("thinking");
      streamEl.classList.add("cut");
      streamEl = null;
    }
    STATE.thinking = false;
    STATE.speaking = false;
    refreshStatus();
  } else if (t === "sessions") {
    renderSessions(m.sessions || [], m.current, m.save !== false);
  } else if (t === "error") {
    if (streamEl) { streamEl.classList.remove("thinking"); streamEl = null; }
    STATE.thinking = false;
    addBubble("error", m.message || "something went wrong");
    scrollBottom();
  }
}

function renderSessions(sessions, current, save) {
  const sideSave = $("sSaveHistory");
  if (sideSave) sideSave.checked = save;
  const setSave = $("sSaveHistorySetting");
  if (setSave) setSave.checked = save;
  const list = $("sideList");
  list.innerHTML = "";
  $("sideEmpty").classList.toggle("hidden", sessions.length > 0);
  for (const s of sessions) {
    const row = document.createElement("div");
    row.className = "ses" + (s.id === current ? " cur" : "");
    const p = document.createElement("div");
    p.className = "p";
    p.textContent = s.preview || "(empty)";
    row.appendChild(p);
    const m = document.createElement("div");
    m.className = "m";
    const d = new Date((s.time || 0) * 1000);
    m.textContent = d.toLocaleDateString() + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      + " · " + (s.count || 0) + " messages";
    row.appendChild(m);
    row.addEventListener("click", () => {
      if (STATE.speaking || STATE.thinking) interruptAI();
      wsSend({ type: "open_session", id: s.id });
      if (window.innerWidth <= 900) setSidebarOpen(false);
    });
    list.appendChild(row);
  }
}

function setSidebarOpen(open) {
  $("sidebar").classList.toggle("hidden", !open);
  $("histBtn").classList.toggle("hidden", open);
  $("histBtn").classList.toggle("on", open);
  $("histBtn").setAttribute("aria-pressed", String(open));
  if (open) wsSend({ type: "sessions" });
}

function bindSidebar() {
  setSidebarOpen(window.innerWidth > 900);
  $("histBtn").addEventListener("click", () => {
    setSidebarOpen($("sidebar").classList.contains("hidden"));
  });
  $("sideClose").addEventListener("click", () => setSidebarOpen(false));
  $("sSaveHistory").addEventListener("change", () => {
    const on = $("sSaveHistory").checked;
    const setSave = $("sSaveHistorySetting");
    if (setSave) setSave.checked = on;
    wsSend({ type: "set_save", on });
    toast(on ? "history will be saved"
      : "history off - runs start fresh and nothing is saved");
  });
  $("sideDelete").addEventListener("click", () => {
    if (!confirm("Delete all saved chat history? This cannot be undone.")) return;
    wsSend({ type: "delete_sessions" });
    toast("all saved sessions deleted");
  });
}

function stoppedOverlay() {
  const ov = document.createElement("div");
  ov.className = "overlay";
  const card = document.createElement("div");
  card.className = "card";
  card.innerHTML = "<h2>AI VA stopped</h2><p class=\"hint\">The app or its terminal was closed. You can close this window.</p>";
  ov.appendChild(card);
  document.body.appendChild(ov);
}

function watchHealth() {
  const done = () => {
    if (serverDead) return;
    serverDead = true;
    try { window.close(); } catch (e) {}
    setTimeout(() => { if (!window.closed) stoppedOverlay(); }, 400);
  };
  const tick = async () => {
    if (serverDead) return;
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 2500);
      const r = await fetch("/api/health", { cache: "no-store", signal: ctrl.signal });
      clearTimeout(t);
      if (!r.ok) done();
    } catch (e) { done(); }
    if (!STATE.modelReady && !serverDead) {
      try {
        const st = await api("/api/status");
        if (st.ready) {
          STATE.modelReady = true;
          STATE.status = "ok";
          refreshStatus();
          flushPendingQueue();
        }
      } catch (e) {}
    }
    if (!serverDead) setTimeout(tick, STATE.modelReady ? 3000 : 1500);
  };
  tick();
}

function ensureMetaRow(bubble) {
  let meta = bubble.querySelector(".msg-meta");
  if (!meta) {
    meta = document.createElement("div");
    meta.className = "msg-meta";
    bubble.appendChild(meta);
  }
  return meta;
}

function makeIconBtn(title, svgPath, onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "act-icon";
  btn.title = title;
  btn.setAttribute("aria-label", title);
  btn.innerHTML = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + svgPath + "</svg>";
  btn.addEventListener("click", onClick);
  return btn;
}

function addBubble(role, text) {
  const div = document.createElement("div");
  div.className = "msg " + role;
  if (role === "user" || role === "assistant") {
    div.dataset.idx = String(msgCount++);
  }
  const txt = document.createElement("div");
  txt.className = "msg-text";
  txt.textContent = text || "";
  div.appendChild(txt);
  if (role === "user" || role === "assistant") {
    attachBubbleActions(div, role);
  }
  $("thread").appendChild(div);
  scrollBottom();
  return div;
}

function attachBubbleActions(bubble, role) {
  const meta = ensureMetaRow(bubble);
  const copyBtn = makeIconBtn(
    "Copy",
    '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    async () => {
      const t = bubble.querySelector(".msg-text");
      const val = t ? t.textContent : "";
      try {
        await navigator.clipboard.writeText(val);
        toast("copied");
      } catch (e) {
        toast("copy failed");
      }
    }
  );
  const editBtn = makeIconBtn(
    "Edit",
    '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    () => startInlineEdit(bubble)
  );
  meta.appendChild(copyBtn);
  meta.appendChild(editBtn);

  if (role === "assistant") {
    const playBtn = makeIconBtn(
      "Play audio",
      '<polygon points="6 4 20 12 6 20 6 4"/>',
      () => {
        const t = bubble.querySelector(".msg-text");
        const val = (t ? t.textContent : "").trim();
        if (!val) return;
        Speaker.ensure();
        lastPlayBubble = bubble;
        lastPlayKey = bubble.dataset.turnId ? ("t" + bubble.dataset.turnId) : ("b" + bubble.dataset.idx);
        const existing = Speaker.entries.get(lastPlayKey);
        if (existing && existing.buffer) {
          Speaker.playEntry(existing, 0);
          return;
        }
        wsSend({ type: "tts_play", text: val, lang: bubble.dataset.lang || "", index: parseInt(bubble.dataset.idx, 10) });
        toast("playing audio...");
      }
    );
    meta.appendChild(playBtn);
  }
}

function startInlineEdit(bubble) {
  if (bubble.querySelector(".msg-edit-box")) return;
  const txt = bubble.querySelector(".msg-text");
  if (!txt) return;
  const orig = txt.textContent || "";
  const ta = document.createElement("textarea");
  ta.className = "msg-edit-box";
  ta.rows = Math.max(2, Math.min(8, orig.split("\n").length + 1));
  ta.value = orig;

  const actions = document.createElement("div");
  actions.className = "msg-edit-actions";
  const saveBtn = document.createElement("button");
  saveBtn.type = "button";
  saveBtn.className = "act-btn";
  saveBtn.textContent = "Save";
  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "act-btn";
  cancelBtn.textContent = "Cancel";
  actions.appendChild(cancelBtn);
  actions.appendChild(saveBtn);

  txt.classList.add("hidden");
  txt.after(actions);
  txt.after(ta);
  ta.focus();

  const cleanup = () => {
    ta.remove();
    actions.remove();
    txt.classList.remove("hidden");
  };
  cancelBtn.addEventListener("click", cleanup);
  saveBtn.addEventListener("click", () => {
    const val = ta.value.trim();
    const idx = parseInt(bubble.dataset.idx, 10);
    cleanup();
    if (!val || isNaN(idx)) return;
    txt.textContent = val;
    wsSend({ type: "edit_msg", index: idx, text: val });
    toast("message updated");
  });
}

function addMetaTags(bubble, labels) {
  const meta = ensureMetaRow(bubble);
  const firstIcon = meta.querySelector(".act-icon");
  for (const label of labels) {
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = label;
    if (firstIcon) meta.insertBefore(tag, firstIcon);
    else meta.appendChild(tag);
  }
}

function renderHistory(items) {
  Speaker.clearEntries();
  turnBubbles.clear();
  lastPlayBubble = null;
  lastPlayKey = null;
  $("thread").innerHTML = "";
  streamEl = null;
  streamText = "";
  msgCount = 0;
  for (const it of items) addBubble(it.role === "user" ? "user" : "assistant", it.text || "");
  scrollBottom();
}

function markCut() {
  if (streamEl) {
    streamEl.classList.remove("thinking");
    streamEl.classList.add("cut");
    streamEl = null;
  }
  STATE.thinking = false;
}

function scrollBottom() {
  const th = $("thread");
  const near = th.scrollHeight - th.scrollTop - th.clientHeight < 160;
  if (near) th.scrollTop = th.scrollHeight;
}

function sendText() {
  const input = $("input");
  const text = (input.value || "").trim();
  submitOrQueueInput(text, false);
}

function updateMicVizState(on) {
  const viz = $("micViz");
  if (!viz) return;
  viz.classList.toggle("on", on);
  viz.setAttribute("aria-pressed", String(on));
  viz.title = on ? "Microphone on - click to turn off" : "Click to turn microphone on";
}

async function toggleVoice() {
  if (STATE.voiceMode) {
    Mic.stop();
    Mic.finish();
    STATE.voiceMode = false;
    updateMicVizState(false);
    refreshStatus();
    return;
  }
  if (!navigator.mediaDevices || !window.AudioWorkletNode) {
    toast("this page has no microphone API - open http://127.0.0.1:" + location.port + " on this machine");
    return;
  }
  try {
    Speaker.ensure();
    await Mic.start();
    STATE.voiceMode = true;
    updateMicVizState(true);
    refreshStatus();
    toast("microphone on - just talk");
  } catch (e) {
    toast(micErrorText(e), 5200);
  }
}

function micErrorText(e) {
  const n = e && e.name || "";
  if (n === "NotAllowedError") return "microphone permission denied - allow it in the address bar, then try again";
  if (n === "NotFoundError") return "no microphone found - check the input device";
  if (n === "NotReadableError") return "the microphone is held by another app (Discord, Zoom, OBS)";
  return "microphone error: " + (e && e.message || n);
}

function bindChat() {
  $("composer").addEventListener("submit", (ev) => { ev.preventDefault(); sendText(); });
  $("input").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); sendText(); }
  });
  $("input").addEventListener("input", () => {
    const el = $("input");
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 132) + "px";
  });
  const micViz = $("micViz");
  if (micViz) {
    micViz.addEventListener("click", toggleVoice);
    micViz.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        toggleVoice();
      }
    });
  }
  const stopBtn = $("stopBtn");
  if (stopBtn) stopBtn.addEventListener("click", () => {
    pendingQueue = [];
    setSttBar("");
    interruptAI();
    toast("stopped");
  });
  $("muteBtn").addEventListener("click", () => {
    STATE.muted = !STATE.muted;
    $("muteBtn").classList.toggle("on", STATE.muted);
    $("muteBtn").setAttribute("aria-pressed", String(STATE.muted));
    if (STATE.muted) Speaker.stopAll();
    toast(STATE.muted ? "replies muted" : "replies will be spoken");
  });
  $("newChat").addEventListener("click", () => {
    pendingQueue = [];
    setSttBar("");
    Speaker.clearEntries();
    turnBubbles.clear();
    interruptAI();
    wsSend({ type: "new" });
    $("thread").innerHTML = "";
    streamEl = null;
    toast("new chat");
  });
  document.body.addEventListener("pointerdown", () => Speaker.ensure(), { once: true });
}
