"use strict";

function $(id) { return document.getElementById(id); }

const STATE = {
  status: "checking",
  modelReady: false,
  voiceMode: false,
  muted: false,
  speaking: false,
  thinking: false,
  listening: false,
  sttState: "idle",
  settings: {},
};

const LANG_NAMES = {
  en: "EN", zh: "ZH", es: "ES", fr: "FR", de: "DE", ja: "JA", ko: "KO",
  ru: "RU", pt: "PT", it: "IT", ar: "AR", he: "HE", hi: "HI", th: "TH",
  el: "EL", bn: "BN", ta: "TA", pl: "PL", tr: "TR", nl: "NL", vi: "VI",
  id: "ID", uk: "UK",
};

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text().catch(() => "")) || ("HTTP " + r.status));
  return r.json();
}

function apiPost(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
}

function toast(msg, ms) {
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = msg;
  $("toasts").appendChild(t);
  setTimeout(() => t.remove(), ms || 3200);
}

function setStatus(word, cls) {
  $("stWord").textContent = word;
  $("stDot").className = "dot " + (cls || "");
}

function setSttBar(text, cls) {
  const bar = $("sttBar");
  const label = $("sttText");
  if (!bar || !label) return;
  if (!text) {
    bar.classList.add("hidden");
    bar.className = "stt-bar hidden";
    STATE.sttState = "idle";
    return;
  }
  bar.className = "stt-bar" + (cls ? " " + cls : "");
  label.textContent = text;
  STATE.sttState = cls || "listening";
}

function refreshStatus() {
  const sendBtn = $("send");
  const busy = !!(STATE.thinking || STATE.speaking);
  if (sendBtn) {
    sendBtn.classList.toggle("stop-mode", busy);
    sendBtn.type = busy ? "button" : "submit";
    sendBtn.title = busy ? "Stop reply and speech" : "Send";
    sendBtn.setAttribute("aria-label", busy ? "Stop reply and speech" : "Send");
  }
  if (STATE.status === "setup") return;
  if (!STATE.modelReady) setStatus("loading model...", "thinking");
  else if (STATE.speaking) setStatus("speaking", "speaking");
  else if (STATE.thinking) setStatus("thinking", "thinking");
  else if (STATE.voiceMode) setStatus("listening - just talk", "listening");
  else setStatus("ready", "ok");
}
