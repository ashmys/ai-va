"use strict";

function main() {
  bindChat();
  bindSidebar();
  bindSetup();
  bindSettings();
  requestAnimationFrame(drawViz);
  checkSetup(true);
  connectChat();
  watchHealth();
  watchWindowBounds();
}

function saveWindowBounds(beacon) {
  const payload = JSON.stringify({
    window_x: Math.round(window.screenX || 0),
    window_y: Math.round(window.screenY || 0),
    window_w: Math.round(window.outerWidth || 0),
    window_h: Math.round(window.outerHeight || 0),
  });
  if (beacon && navigator.sendBeacon) {
    try {
      navigator.sendBeacon("/api/window", new Blob([payload], { type: "application/json" }));
      return;
    } catch (e) {}
  }
  fetch("/api/window", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: payload,
    keepalive: true,
  }).catch(() => {});
}

function watchWindowBounds() {
  let timer = null;
  const schedule = () => {
    clearTimeout(timer);
    timer = setTimeout(() => saveWindowBounds(false), 500);
  };
  window.addEventListener("resize", schedule);
  window.addEventListener("pagehide", () => saveWindowBounds(true));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") saveWindowBounds(true);
  });
}
