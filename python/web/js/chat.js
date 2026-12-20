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
let tempChatActive = false;

const SessionRowPool = {
  free: [],
  acquire() {
    if (this.free.length) return this.free.pop();
    const row = document.createElement("div");
    row.className = "ses";
    const main = document.createElement("div");
    main.className = "ses-main";
    const pr = document.createElement("div");
    pr.className = "p";
    const mt = document.createElement("div");
    mt.className = "m";
    main.appendChild(pr);
    main.appendChild(mt);
    const del = document.createElement("button");
    del.type = "button";
    del.className = "ses-del";
    del.title = "Delete chat session";
    del.setAttribute("aria-label", "Delete chat session");
    del.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
    del.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const sid = row.dataset.sid;
      if (!sid) return;
      if (!window.confirm("Delete this chat session and its saved file?")) return;
      wsSend({ type: "delete_session", id: sid });
    });
    row.appendChild(main);
    row.appendChild(del);
    row.addEventListener("click", () => {
      const sid = row.dataset.sid;
      if (!sid) return;
      pendingQueue = [];
      setSttBar("");
      if (STATE.speaking || STATE.thinking) interruptAI();
      STATE.thinking = false;
      STATE.speaking = false;
      updateTempChatUI(false);
      closeJsonlEditor();
      wsSend({ type: "open_session", id: sid });
      refreshStatus();
      if (window.innerWidth <= 900) setSidebarOpen(false);
    });
    return row;
  },
  releaseAll(container) {
    while (container.firstChild) {
      const el = container.firstChild;
      container.removeChild(el);
      el.className = "ses";
      el.dataset.sid = "";
      if (this.free.length < 128) this.free.push(el);
    }
  },
};

const BubblePool = {
  free: [],
  acquire(role) {
    let el = null;
    if (this.free.length) {
      el = this.free.pop();
    } else {
      el = document.createElement("div");
      const txt = document.createElement("div");
      txt.className = "msg-text";
      el.appendChild(txt);
    }
    el.className = "msg " + role;
    el.removeAttribute("data-idx");
    el.removeAttribute("data-turn-id");
    el.removeAttribute("data-lang");
    const extra = Array.from(el.children).slice(1);
    for (const c of extra) c.remove();
    const txt = el.querySelector(".msg-text");
    if (txt) {
      txt.className = "msg-text";
      txt.textContent = "";
    }
    return el;
  },
  releaseAll(container) {
    while (container.firstChild) {
      const el = container.firstChild;
      container.removeChild(el);
      if (el.classList.contains("msg") && this.free.length < 160) {
        const extra = Array.from(el.children).slice(1);
        for (const c of extra) c.remove();
        this.free.push(el);
      }
    }
  },
};

let jsonlOpen = false;
let jsonlOriginal = "";

function closeJsonlEditor() {
  jsonlOpen = false;
  jsonlOriginal = "";
  const panel = $("jsonlPanel");
  const thread = $("thread");
  const dock = $("dock");
  const btn = $("jsonlBtn");
  const ed = $("jsonlEditor");
  if (panel) panel.classList.add("hidden");
  if (thread) thread.classList.remove("hidden");
  if (dock) dock.classList.remove("hidden");
  if (btn) {
    btn.classList.remove("on");
    btn.setAttribute("aria-pressed", "false");
    btn.title = "Edit chat history JSONL";
  }
  if (ed) ed.value = "";
}

function toggleJsonlEditor() {
  if (!jsonlOpen) {
    if (!wsOpen()) {
      toast("not connected");
      return;
    }
    jsonlOpen = true;
    const panel = $("jsonlPanel");
    const btn = $("jsonlBtn");
    const status = $("jsonlStatus");
    if (panel) panel.classList.remove("hidden");
    const thread = $("thread");
    const dock = $("dock");
    if (thread) thread.classList.add("hidden");
    if (dock) dock.classList.add("hidden");
    if (btn) {
      btn.classList.add("on");
      btn.setAttribute("aria-pressed", "true");
      btn.title = "Save & close chat history JSONL";
    }
    if (status) status.textContent = "Loading session JSONL...";
    wsSend({ type: "get_session_raw" });
    return;
  }
  const ed = $("jsonlEditor");
  const current = ed ? ed.value : "";
  if (current === jsonlOriginal) {
    closeJsonlEditor();
    return;
  }
  const status = $("jsonlStatus");
  if (status) status.textContent = "Saving JSONL...";
  wsSend({ type: "save_session_raw", raw: current });
}

function resetThreadDom() {
  Speaker.clearEntries();
  turnBubbles.clear();
  lastPlayBubble = null;
  lastPlayKey = null;
  BubblePool.releaseAll($("thread"));
  streamEl = null;
  streamText = "";
  msgCount = 0;
}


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

function updateTempChatUI(active) {
  tempChatActive = !!active;
  const btn = $("tempChat");
  if (!btn) return;
  btn.classList.toggle("active", tempChatActive);
  btn.setAttribute("aria-pressed", String(tempChatActive));
}

function handleMsg(m) {
  const t = m.type;
  if (t === "ready") {
    STATE.settings = m.settings || {};
    renderHistory(m.history || []);
    if (STATE.status !== "setup") refreshStatus();
  } else if (t === "history") {
    if (typeof m.temp === "boolean") updateTempChatUI(m.temp);
    renderHistory(m.history || []);
  } else if (t === "history_begin") {
    if (typeof m.temp === "boolean") updateTempChatUI(m.temp);
    pendingQueue = [];
    setSttBar("");
    STATE.thinking = false;
    STATE.speaking = false;
    resetThreadDom();
    refreshStatus();
  } else if (t === "history_chunk") {
    const items = m.items || [];
    for (const it of items) {
      const b = addBubble(it.role === "user" ? "user" : "assistant", it.text || "");
      if (it.partial) b.classList.add("cut");
      const tags = [];
      if (it.lang) {
        b.dataset.lang = it.lang;
        tags.push(LANG_NAMES[it.lang] || String(it.lang).toUpperCase());
      }
      if (typeof it.tps === "number" && it.tps > 0) {
        tags.push(it.tps.toFixed(1) + " tok/s");
      }
      if (tags.length) addMetaTags(b, tags);
    }
  } else if (t === "history_end") {
    scrollBottom();
    if (typeof Speaker !== "undefined" && Speaker.redrawVisible) Speaker.redrawVisible();
  } else if (t === "session_raw") {
    const ed = $("jsonlEditor");
    const status = $("jsonlStatus");
    jsonlOriginal = m.raw || "";
    if (ed) {
      ed.value = jsonlOriginal;
      ed.focus();
    }
    if (status) status.textContent = "Editing " + (m.id || "session") + ".jsonl (click edit icon again to save & close, Esc to cancel)";
  } else if (t === "session_raw_saved") {
    if (m.ok) {
      closeJsonlEditor();
      toast("chat history JSONL saved");
    } else {
      const status = $("jsonlStatus");
      if (status) status.textContent = "Error: " + (m.error || "invalid JSONL");
      toast("invalid JSONL: " + (m.error || "check format"), 4500);
    }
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
      if (typeof m.text === "string" && m.text.length) {
        const tEl = streamEl.querySelector(".msg-text");
        if (tEl) tEl.textContent = m.text;
        else streamEl.textContent = m.text;
      }
      if (m.partial) streamEl.classList.add("cut");
      const tags = [];
      if (m.lang) { streamEl.dataset.lang = m.lang; tags.push(LANG_NAMES[m.lang] || m.lang.toUpperCase()); }
      if (typeof m.tps === "number" && m.tps > 0) tags.push(m.tps.toFixed(1) + " tok/s");
      if (tags.length) addMetaTags(streamEl, tags);
    }
    streamEl = null;
    STATE.thinking = false;
    refreshStatus();
  } else if (t === "tts_state") {
    const tid = m.turn_id !== undefined && m.turn_id !== null ? String(m.turn_id) : null;
    const target = (tid && turnBubbles.has(tid)) ? turnBubbles.get(tid) : lastPlayBubble;
    if (target) {
      let badge = target.querySelector(".tts-proc");
      if (m.state === "generating") {
        if (!badge) {
          badge = document.createElement("div");
          badge.className = "tts-proc mini";
          badge.textContent = "Processing audio for TTS...";
          const meta = target.querySelector(".msg-meta");
          if (meta) target.insertBefore(badge, meta);
          else target.appendChild(badge);
        }
        scrollBottom();
      } else if (badge) {
        badge.remove();
      }
    }
  } else if (t === "audio") {
    document.querySelectorAll(".tts-proc").forEach((el) => el.remove());
    let target = null;
    let key = null;
    if (m.turn_id !== undefined && m.turn_id !== null) {
      const tid = String(m.turn_id);
      if (turnBubbles.has(tid)) {
        target = turnBubbles.get(tid);
        key = "t" + tid;
      } else if (lastPlayBubble && lastPlayKey === tid) {
        target = lastPlayBubble;
        key = tid;
      }
    }
    if (!target && lastPlayBubble) {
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
    if (typeof m.temp === "boolean") updateTempChatUI(m.temp);
    renderSessions(m.sessions || [], m.current, m.save !== false);
  } else if (t === "error") {
    if (streamEl) { streamEl.classList.remove("thinking"); streamEl = null; }
    STATE.thinking = false;
    addBubble("error", m.message || "something went wrong");
    scrollBottom();
  }
}

function renderSessions(sessions, current, save) {
  const setSave = $("sSaveHistorySetting");
  if (setSave) setSave.checked = save;
  const list = $("sideList");
  SessionRowPool.releaseAll(list);
  $("sideEmpty").classList.toggle("hidden", sessions.length > 0);
  for (const s of sessions) {
    const row = SessionRowPool.acquire();
    row.dataset.sid = s.id || "";
    row.className = "ses" + (s.id === current && !tempChatActive ? " cur" : "");
    const pEl = row.querySelector(".p");
    const mEl = row.querySelector(".m");
    if (pEl) pEl.textContent = s.preview || "(empty)";
    const d = new Date((s.time || 0) * 1000);
    if (mEl) mEl.textContent = d.toLocaleDateString() + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      + " · " + (s.count || 0) + " messages";
    list.appendChild(row);
  }
}

function setSidebarOpen(open) {
  const sb = $("sidebar");
  sb.classList.toggle("collapsed", !open);
  const toggle = $("sideToggle");
  if (toggle) {
    toggle.setAttribute("aria-expanded", String(open));
    toggle.title = open ? "Close chat history" : "Open chat history";
  }
  if (open) wsSend({ type: "sessions" });
  setTimeout(() => { if (typeof Speaker !== "undefined" && Speaker.redrawVisible) Speaker.redrawVisible(); }, 190);
}

function bindSidebar() {
  setSidebarOpen(false);
  $("sideToggle").addEventListener("click", () => {
    setSidebarOpen($("sidebar").classList.contains("collapsed"));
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
  const div = BubblePool.acquire(role);
  if (role === "user" || role === "assistant") {
    div.dataset.idx = String(msgCount++);
  }
  const txt = div.querySelector(".msg-text");
  if (txt) txt.textContent = text || "";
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
        wsSend({ type: "tts_play", text: val, lang: bubble.dataset.lang || "", key: lastPlayKey, index: parseInt(bubble.dataset.idx, 10) });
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
  resetThreadDom();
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

function startNewChat(isTemp) {
  pendingQueue = [];
  setSttBar("");
  closeJsonlEditor();
  resetThreadDom();
  interruptAI();
  updateTempChatUI(isTemp);
  wsSend({ type: "new", temp: !!isTemp });
  toast(isTemp ? "temporary chat - not saved to disk" : "new chat");
}

function bindChat() {
  $("composer").addEventListener("submit", (ev) => {
    ev.preventDefault();
    if (STATE.thinking || STATE.speaking) {
      pendingQueue = [];
      setSttBar("");
      interruptAI();
      toast("stopped");
      return;
    }
    sendText();
  });
  const sendBtn = $("send");
  if (sendBtn) sendBtn.addEventListener("click", (ev) => {
    if (STATE.thinking || STATE.speaking) {
      ev.preventDefault();
      pendingQueue = [];
      setSttBar("");
      interruptAI();
      toast("stopped");
    }
  });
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
  const jsonlBtn = $("jsonlBtn");
  if (jsonlBtn) jsonlBtn.addEventListener("click", toggleJsonlEditor);
  const jsonlEditor = $("jsonlEditor");
  if (jsonlEditor) jsonlEditor.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeJsonlEditor();
    }
  });
  $("muteBtn").addEventListener("click", () => {
    STATE.muted = !STATE.muted;
    $("muteBtn").classList.toggle("on", STATE.muted);
    $("muteBtn").setAttribute("aria-pressed", String(STATE.muted));
    if (STATE.muted) Speaker.stopAll();
    toast(STATE.muted ? "replies muted" : "replies will be spoken");
  });
  $("newChat").addEventListener("click", () => startNewChat(false));
  const tempBtn = $("tempChat");
  if (tempBtn) tempBtn.addEventListener("click", () => startNewChat(!tempChatActive));
  document.body.addEventListener("pointerdown", () => Speaker.ensure(), { once: true });
}
