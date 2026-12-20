"use strict";

function main() {
  bindChat();
  bindSidebar();
  bindSetup();
  bindSettings();
  if (typeof bindModelPicker === "function") bindModelPicker();
  requestAnimationFrame(drawViz);
  checkSetup(true);
  connectChat();
  watchHealth();
  watchWindowBounds();
}

let lastBoundsKey = "";

function isWindowMaximized() {
  const sw = window.screen.availWidth || window.screen.width || 0;
  const sh = window.screen.availHeight || window.screen.height || 0;
  return sw > 0 && sh > 0 && window.outerWidth >= sw - 8 && window.outerHeight >= sh - 8;
}

function saveWindowBounds(beacon) {
  const x = Math.round(window.screenX || 0);
  const y = Math.round(window.screenY || 0);
  const w = Math.round(window.outerWidth || 0);
  const h = Math.round(window.outerHeight || 0);
  const max = isWindowMaximized();
  if (w < 400 || h < 300) return;
  const bodyObj = { window_maximized: max };
  if (!max) {
    bodyObj.window_x = x;
    bodyObj.window_y = y;
    bodyObj.window_w = w;
    bodyObj.window_h = h;
  }
  const key = JSON.stringify(bodyObj);
  if (!beacon && key === lastBoundsKey) return;
  lastBoundsKey = key;
  if (beacon && navigator.sendBeacon) {
    try {
      navigator.sendBeacon("/api/window", new Blob([key], { type: "application/json" }));
      return;
    } catch (e) {}
  }
  fetch("/api/window", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: key,
    keepalive: true,
  }).catch(() => {});
}

async function restoreWindowBoundsIfNeeded() {
  try {
    const s = await api("/api/settings");
    if (s.start_maximized !== false) return;
    if (typeof s.window_w === "number" && typeof s.window_h === "number" && s.window_w >= 400 && s.window_h >= 300) {
      window.resizeTo(s.window_w, s.window_h);
    }
    if (typeof s.window_x === "number" && typeof s.window_y === "number") {
      window.moveTo(s.window_x, s.window_y);
    }
  } catch (e) {}
}

function watchWindowBounds() {
  restoreWindowBoundsIfNeeded();
  let timer = null;
  const schedule = () => {
    clearTimeout(timer);
    timer = setTimeout(() => saveWindowBounds(false), 350);
  };
  window.addEventListener("resize", schedule);
  window.addEventListener("beforeunload", () => saveWindowBounds(true));
  window.addEventListener("pagehide", () => saveWindowBounds(true));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") saveWindowBounds(true);
  });
  setInterval(() => saveWindowBounds(false), 1200);
}
