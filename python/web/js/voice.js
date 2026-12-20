"use strict";

const WORKLET_SRC = `
class Tap extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) this.port.postMessage(ch.slice(0));
    return true;
  }
}
registerProcessor("tap", Tap);
`;

const VIZ = { blocks: [], max: 64 };
const METER_MAX_RMS = 0.08;

function getMicThresholdFraction() {
  const raw = STATE.settings && STATE.settings.mic_threshold;
  const v = (raw === undefined || raw === null || isNaN(Number(raw))) ? 0.25 : Number(raw);
  return Math.max(0.02, Math.min(0.98, v));
}

function micThresholds() {
  const frac = getMicThresholdFraction();
  const open = Math.max(0.002, frac * METER_MAX_RMS);
  const close = open * 0.58;
  return { open, close, frac };
}

function updateMicMeterUI(level) {
  const fill = $("micLevelFill");
  const val = $("micLevelVal");
  const thresh = $("micLevelThresh");
  const meter = $("micMeter");
  if (!fill && !val && !thresh) return;
  const pct = Math.max(0, Math.min(100, Math.round((level / METER_MAX_RMS) * 100)));
  const th = micThresholds();
  const gatePct = Math.round(th.frac * 100);
  if (fill) fill.style.width = pct + "%";
  if (val) val.textContent = pct + "% | gate " + gatePct + "%";
  if (thresh) thresh.style.left = gatePct + "%";
  if (meter) meter.setAttribute("aria-valuenow", String(gatePct));
}

const MicMeter = {
  stream: null,
  ctx: null,
  analyser: null,
  data: null,
  timer: null,
  active: false,

  async start() {
    if (this.active) return;
    if (Mic.active) {
      this.active = true;
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: STATE.settings.echo_cancel !== false,
          noiseSuppression: STATE.settings.noise_suppress !== false,
          autoGainControl: STATE.settings.auto_gain !== false,
        },
      });
      const AC = window.AudioContext || window.webkitAudioContext;
      this.ctx = new AC();
      if (this.ctx.state === "suspended") await this.ctx.resume();
      const src = this.ctx.createMediaStreamSource(this.stream);
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 512;
      this.data = new Float32Array(this.analyser.fftSize);
      src.connect(this.analyser);
      this.active = true;
      this.timer = setInterval(() => {
        if (!this.active || Mic.active) return;
        this.analyser.getFloatTimeDomainData(this.data);
        let s = 0;
        for (let i = 0; i < this.data.length; i++) s += this.data[i] * this.data[i];
        updateMicMeterUI(Math.sqrt(s / this.data.length));
      }, 60);
    } catch (e) {
      this.active = false;
    }
  },

  stop() {
    this.active = false;
    if (this.timer) { clearInterval(this.timer); this.timer = null; }
    try { this.stream && this.stream.getTracks().forEach((t) => t.stop()); } catch (e) {}
    try { this.ctx && this.ctx.close(); } catch (e) {}
    this.stream = null;
    this.ctx = null;
    this.analyser = null;
  },
};

const Mic = {
  stream: null,
  ctx: null,
  worklet: null,
  rate: 16000,
  pending: null,
  pendingLen: 0,
  pre: [],
  speech: false,
  above: 0,
  silMs: 0,
  totalMs: 0,
  active: false,

  async start() {
    if (this.active) return;
    const caps = {
      echoCancellation: STATE.settings.echo_cancel !== false,
      noiseSuppression: STATE.settings.noise_suppress !== false,
      autoGainControl: STATE.settings.auto_gain !== false,
    };
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: caps });
    const AC = window.AudioContext || window.webkitAudioContext;
    let ctx;
    try { ctx = new AC({ sampleRate: 16000 }); }
    catch (e) { ctx = new AC(); }
    this.ctx = ctx;
    if (ctx.state === "suspended") await ctx.resume();
    this.rate = ctx.sampleRate;
    if (typeof DSP !== "undefined") DSP.configure(16000);
    const url = URL.createObjectURL(new Blob([WORKLET_SRC], { type: "text/javascript" }));
    await ctx.audioWorklet.addModule(url);
    URL.revokeObjectURL(url);
    const src = ctx.createMediaStreamSource(this.stream);
    this.worklet = new AudioWorkletNode(ctx, "tap");
    this.worklet.port.onmessage = (ev) => this.feed(ev.data);
    src.connect(this.worklet);
    this.blockFrames = Math.round(0.064 * this.rate);
    this.pending = new Float32Array(this.blockFrames * 2);
    this.pendingLen = 0;
    this.reset();
    this.active = true;
  },

  stop() {
    if (!this.active) return;
    this.active = false;
    if (this.speech) {
      this.speech = false;
      this.flushRaw();
      wsSend({ type: "vad", on: false });
    }
    try { this.worklet && this.worklet.disconnect(); } catch (e) {}
    try { this.stream && this.stream.getTracks().forEach((t) => t.stop()); } catch (e) {}
    try { this.ctx && this.ctx.close(); } catch (e) {}
    this.ctx = null;
    this.stream = null;
    VIZ.blocks.length = 0;
    if (typeof setSttBar === "function") setSttBar("");
  },

  reset() {
    this.speech = false;
    this.above = 0;
    this.silMs = 0;
    this.totalMs = 0;
    this.pre = [];
    this.pendingSend = null;
    if (typeof DSP !== "undefined") DSP.reset();
  },

  feed(chunk) {
    if (!this.active) return;
    let off = 0;
    while (off < chunk.length) {
      const take = Math.min(chunk.length - off, this.blockFrames - this.pendingLen);
      this.pending.set(chunk.subarray(off, off + take), this.pendingLen);
      this.pendingLen += take;
      off += take;
      if (this.pendingLen >= this.blockFrames) {
        this.evaluate(this.pending.subarray(0, this.blockFrames));
        this.pendingLen = 0;
      }
    }
  },

  rms(buf) {
    let s = 0;
    for (let i = 0; i < buf.length; i++) s += buf[i] * buf[i];
    return Math.sqrt(s / (buf.length || 1));
  },

  to16k(buf) {
    if (this.rate === 16000) return buf.slice(0);
    const ratio = this.rate / 16000;
    const outLen = Math.max(1, Math.floor(buf.length / ratio));
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const start = Math.floor(i * ratio);
      const end = Math.min(buf.length, Math.floor((i + 1) * ratio));
      let sum = 0;
      let count = 0;
      for (let j = start; j < end; j++) {
        sum += buf[j];
        count++;
      }
      out[i] = count ? sum / count : buf[start] || 0;
    }
    return out;
  },

  i16(buf) {
    const out = new Int16Array(buf.length);
    for (let i = 0; i < buf.length; i++) {
      const v = Math.max(-1, Math.min(1, buf[i]));
      out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
    }
    return new Uint8Array(out.buffer);
  },

  evaluate(block) {
    const down = this.to16k(block);
    const th = micThresholds();
    const dspOpts = {
      enabled: STATE.settings.dsp_enabled === true,
      hpf: STATE.settings.dsp_hpf !== false,
      spectral: STATE.settings.dsp_spectral !== false,
      gate: STATE.settings.dsp_gate !== false,
    };
    const cleaned = (typeof DSP !== "undefined" && dspOpts.enabled)
      ? DSP.process(down, th.open, th.close, !this.speech, dspOpts)
      : down;
    const level = this.rms(cleaned);
    VIZ.blocks.push(Math.min(1, level / METER_MAX_RMS));
    if (VIZ.blocks.length > VIZ.max) VIZ.blocks.shift();
    updateMicMeterUI(level);
    const ms = Math.round(0.064 * 1000);
    const pcm = this.i16(cleaned);

    if (!this.speech) {
      if (level > th.open) {
        this.above += ms;
        if (this.above >= 192) {
          this.speech = true;
          this.silMs = 0;
          this.totalMs = 0;
          this.flushRaw();
          wsSend({ type: "vad", on: true });
          if (typeof setSttBar === "function") setSttBar("Listening...", "listening");
          const held = this.pre;
          this.pre = [];
          for (const p of held) wsSendBytes(p);
          this.raw(pcm);
          this.totalMs = ms;
        }
      } else {
        this.above = 0;
        this.pre.push(pcm);
        if (this.pre.length > 10) this.pre.shift();
      }
    } else {
      this.raw(pcm);
      this.totalMs += ms;
      if (typeof setSttBar === "function") {
        setSttBar("Listening... " + (this.totalMs / 1000).toFixed(1) + "s", "listening");
      }
      if (level < th.close) {
        this.silMs += ms;
        if (this.silMs >= 850 || this.totalMs >= 24000) this.finish();
      } else {
        this.silMs = 0;
      }
    }
  },

  raw(pcm) {
    if (!this.pendingSend) this.pendingSend = [];
    this.pendingSend.push(pcm);
    const size = this.pendingSend.reduce((a, b) => a + b.length, 0);
    if (size >= 6144) {
      wsSendBytes(this.concat(this.pendingSend));
      this.pendingSend = null;
    }
  },

  flushRaw() {
    if (this.pendingSend) {
      wsSendBytes(this.concat(this.pendingSend));
      this.pendingSend = null;
    }
  },

  concat(parts) {
    const n = parts.reduce((a, b) => a + b.length, 0);
    const out = new Uint8Array(n);
    let o = 0;
    for (const p of parts) { out.set(p, o); o += p.length; }
    return out;
  },

  finish() {
    if (!this.speech) return;
    this.speech = false;
    this.flushRaw();
    wsSend({ type: "vad", on: false });
    this.pre = [];
    if (typeof setSttBar === "function") setSttBar("Transcribing audio...", "transcribing");
  },
};

function fmtTime(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  return m + ":" + String(s % 60).padStart(2, "0");
}

function concatBuffers(ctx, a, b) {
  if (!a) return b;
  if (!b) return a;
  const channels = Math.max(a.numberOfChannels, b.numberOfChannels);
  const rate = a.sampleRate;
  const out = ctx.createBuffer(channels, a.length + b.length, rate);
  for (let ch = 0; ch < channels; ch++) {
    const dst = out.getChannelData(ch);
    const srcA = a.getChannelData(Math.min(ch, a.numberOfChannels - 1));
    const srcB = b.getChannelData(Math.min(ch, b.numberOfChannels - 1));
    dst.set(srcA, 0);
    dst.set(srcB, a.length);
  }
  return out;
}

function computePeaks(buf, count) {
  const data = buf.getChannelData(0);
  const step = Math.max(1, Math.floor(data.length / count));
  const peaks = new Array(count).fill(0);
  for (let i = 0; i < count; i++) {
    const start = i * step;
    const end = Math.min(data.length, start + step);
    let max = 0;
    for (let j = start; j < end; j++) {
      const v = Math.abs(data[j]);
      if (v > max) max = v;
    }
    peaks[i] = max;
  }
  return peaks;
}

const Speaker = {
  ctx: null,
  node: null,
  activeEntry: null,
  entries: new Map(),
  playing: false,
  startedAt: 0,
  offset: 0,

  ensure() {
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      this.ctx = new AC();
    }
    if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
    return this.ctx;
  },

  clearEntries() {
    this.stopAll();
    this.entries.clear();
  },

  attachPlayer(bubble, key) {
    if (this.entries.has(key)) return this.entries.get(key);
    const wrap = document.createElement("div");
    wrap.className = "ai-audio hidden";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ai-audio-btn";
    btn.title = "Play / Pause";
    btn.textContent = "▶";
    const track = document.createElement("div");
    track.className = "ai-audio-track";
    const canvas = document.createElement("canvas");
    canvas.className = "ai-audio-line";
    canvas.title = "Drag or click to seek";
    track.appendChild(canvas);
    const timeEl = document.createElement("span");
    timeEl.className = "ai-audio-time";
    timeEl.textContent = "0:00 / 0:00";
    wrap.appendChild(btn);
    wrap.appendChild(track);
    wrap.appendChild(timeEl);
    const meta = bubble.querySelector(".msg-meta");
    if (meta) bubble.insertBefore(wrap, meta);
    else bubble.appendChild(wrap);

    const entry = {
      key,
      bubble,
      wrap,
      btn,
      track,
      canvas,
      timeEl,
      buffer: null,
      peaks: [],
      progress: 0,
      offset: 0,
      dragging: false,
    };
    this.entries.set(key, entry);

    btn.addEventListener("click", () => {
      if (!entry.buffer) return;
      if (this.activeEntry === entry && this.playing) {
        this.pauseCurrent();
      } else {
        this.playEntry(entry, entry.offset >= entry.buffer.duration - 0.05 ? 0 : entry.offset);
      }
    });

    const seekFromEvent = (ev) => {
      if (!entry.buffer) return;
      const rect = track.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      entry.offset = frac * entry.buffer.duration;
      entry.progress = frac;
      this.drawEntry(entry);
      if (this.activeEntry === entry && this.playing) {
        this.playEntry(entry, entry.offset);
      }
    };

    track.addEventListener("pointerdown", (ev) => {
      if (!entry.buffer) return;
      entry.dragging = true;
      track.setPointerCapture(ev.pointerId);
      seekFromEvent(ev);
    });
    track.addEventListener("pointermove", (ev) => {
      if (!entry.dragging) return;
      seekFromEvent(ev);
    });
    const endDrag = (ev) => {
      if (!entry.dragging) return;
      entry.dragging = false;
      try { track.releasePointerCapture(ev.pointerId); } catch (e) {}
    };
    track.addEventListener("pointerup", endDrag);
    track.addEventListener("pointercancel", endDrag);
    return entry;
  },

  async push(b64, bubble, key) {
    if (STATE.muted) return;
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const ctx = this.ensure();
    let chunk;
    try { chunk = await ctx.decodeAudioData(bytes.buffer.slice(0)); }
    catch (e) { console.warn("audio decode failed", e); return; }
    if (!bubble) {
      this.playStandalone(chunk);
      return;
    }
    const entry = this.attachPlayer(bubble, key || bubble.dataset.turnId || ("b" + Date.now()));
    const wasPlayingThis = this.activeEntry === entry && this.playing;
    let resumeOffset = entry.offset;
    if (wasPlayingThis) {
      resumeOffset = Math.min(entry.buffer ? entry.buffer.duration : 0, this.currentTime());
    }
    entry.buffer = concatBuffers(ctx, entry.buffer, chunk);
    entry.peaks = computePeaks(entry.buffer, 72);
    if (wasPlayingThis) {
      this.playEntry(entry, resumeOffset);
    } else if (!this.playing) {
      this.playEntry(entry, 0);
    }
  },

  currentTime() {
    if (!this.activeEntry || !this.playing || !this.ctx) return this.offset;
    return Math.min(
      this.activeEntry.buffer ? this.activeEntry.buffer.duration : 0,
      this.offset + Math.max(0, this.ctx.currentTime - this.startedAt)
    );
  },

  playStandalone(buf) {
    this.stopAll();
    const ctx = this.ensure();
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    src.onended = () => {
      if (this.node !== src) return;
      this.node = null;
      this.playing = false;
      STATE.speaking = false;
      refreshStatus();
      if (typeof onAiSpeechFinished === "function") onAiSpeechFinished();
    };
    this.node = src;
    this.playing = true;
    STATE.speaking = true;
    STATE.thinking = false;
    refreshStatus();
    src.start(0);
  },

  playEntry(entry, startOffset) {
    if (STATE.muted || !entry || !entry.buffer) return;
    this.stopNodeOnly();
    for (const other of this.entries.values()) {
      if (other !== entry && other.wrap) other.wrap.classList.add("hidden");
    }
    entry.wrap.classList.remove("hidden");
    const ctx = this.ensure();
    const safeOffset = Math.max(0, Math.min(entry.buffer.duration - 0.01, startOffset || 0));
    const src = ctx.createBufferSource();
    src.buffer = entry.buffer;
    src.connect(ctx.destination);
    this.activeEntry = entry;
    this.offset = safeOffset;
    entry.offset = safeOffset;
    this.startedAt = ctx.currentTime;
    this.playing = true;
    STATE.speaking = true;
    STATE.thinking = false;
    entry.btn.textContent = "❚❚";
    this.drawEntry(entry);
    refreshStatus();
    src.onended = () => {
      if (this.node !== src) return;
      this.node = null;
      this.playing = false;
      STATE.speaking = false;
      entry.offset = entry.buffer.duration;
      entry.progress = 1;
      entry.btn.textContent = "▶";
      this.drawEntry(entry);
      refreshStatus();
      if (typeof onAiSpeechFinished === "function") onAiSpeechFinished();
    };
    this.node = src;
    src.start(0, safeOffset);
  },

  pauseCurrent() {
    if (!this.activeEntry) return;
    const t = this.currentTime();
    this.activeEntry.offset = t;
    this.offset = t;
    this.activeEntry.btn.textContent = "▶";
    this.stopNodeOnly();
    this.playing = false;
    STATE.speaking = false;
    refreshStatus();
    this.drawEntry(this.activeEntry);
  },

  stopNodeOnly() {
    if (this.node) {
      const n = this.node;
      this.node = null;
      n.onended = null;
      try { n.stop(); } catch (e) {}
      try { n.disconnect(); } catch (e) {}
    }
  },

  stopAll() {
    this.stopNodeOnly();
    if (this.activeEntry) {
      this.activeEntry.btn.textContent = "▶";
      this.drawEntry(this.activeEntry);
    }
    this.playing = false;
    STATE.speaking = false;
  },

  drawEntry(entry) {
    if (!entry || !entry.canvas || !entry.track || entry.wrap.classList.contains("hidden")) return;
    const c = entry.canvas;
    const dpr = window.devicePixelRatio || 1;
    const r = entry.track.getBoundingClientRect();
    const w = Math.max(1, Math.floor(r.width * dpr));
    const h = Math.max(1, Math.floor(r.height * dpr));
    if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    const ctx = c.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    const mid = h / 2;
    const dur = entry.buffer ? entry.buffer.duration : 0;
    const cur = (this.activeEntry === entry && this.playing) ? this.currentTime() : entry.offset;
    const prog = dur > 0 ? Math.max(0, Math.min(1, cur / dur)) : 0;
    entry.progress = prog;
    if (entry.timeEl) entry.timeEl.textContent = fmtTime(cur) + " / " + fmtTime(dur);

    const peaks = entry.peaks && entry.peaks.length ? entry.peaks : new Array(48).fill(0.08);
    const n = peaks.length;
    const gap = Math.max(1.5, w * 0.008);
    const bw = Math.max(1, (w - gap * (n - 1)) / n);
    const playX = prog * w;

    for (let i = 0; i < n; i++) {
      const x = i * (bw + gap);
      const amp = Math.max(0.08, peaks[i]);
      const bh = Math.max(2 * dpr, amp * h * 0.82);
      const y = mid - bh / 2;
      ctx.fillStyle = x <= playX ? "rgba(255,255,255,0.95)" : "rgba(255,255,255,0.24)";
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(x, y, bw, bh, Math.min(bw / 2, 2));
      else ctx.rect(x, y, bw, bh);
      ctx.fill();
    }

    const rad = Math.max(3, 4 * dpr);
    ctx.fillStyle = "#fff";
    ctx.beginPath();
    ctx.arc(Math.max(rad, Math.min(w - rad, playX)), mid, rad, 0, Math.PI * 2);
    ctx.fill();
  },

  tick() {
    if (this.activeEntry && this.playing && !this.activeEntry.dragging) {
      this.drawEntry(this.activeEntry);
    }
  },
};

function interruptAI() {
  Speaker.stopAll();
  STATE.thinking = false;
  wsOpen() && wsSend({ type: "interrupt" });
  markCut();
  refreshStatus();
}

function fitCanvas(c) {
  const dpr = window.devicePixelRatio || 1;
  const r = c.getBoundingClientRect();
  const w = Math.max(1, Math.floor(r.width * dpr));
  const h = Math.max(1, Math.floor(r.height * dpr));
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
}

function drawViz() {
  const mic = $("micCanvas");
  if (mic) {
    fitCanvas(mic);
    drawBars(mic, micLevels(), STATE.voiceMode);
  }
  Speaker.tick();
  requestAnimationFrame(drawViz);
}

function micLevels() {
  const n = 56;
  const out = new Array(n).fill(0);
  const src = VIZ.blocks;
  const off = Math.max(0, src.length - n);
  for (let i = 0; i < n; i++) out[i] = src[off + i] || 0;
  return out;
}

function drawBars(c, levels, active) {
  const ctx = c.getContext("2d");
  const w = c.width, h = c.height;
  ctx.clearRect(0, 0, w, h);
  const n = levels.length;
  const gap = Math.max(2, w * 0.004);
  const bw = (w - gap * (n - 1)) / n;
  const mid = h / 2;
  let live = 0;
  for (const v of levels) live += v;
  const idle = live === 0;
  for (let i = 0; i < n; i++) {
    const v = levels[i];
    const a = idle
      ? (active ? 0.22 + 0.1 * Math.sin(Date.now() / 600 + i * 0.45) : 0.08)
      : Math.min(1, 0.3 + v * 1.4);
    const bh = idle
      ? (active ? 3 : 2) * (window.devicePixelRatio || 1)
      : Math.max(2 * (window.devicePixelRatio || 1), v * h * 0.86);
    const x = i * (bw + gap);
    ctx.fillStyle = "rgba(255,255,255," + a + ")";
    const rr = Math.min(bw / 2, 3);
    ctx.beginPath();
    const y = mid - bh / 2;
    if (ctx.roundRect) ctx.roundRect(x, y, bw, bh, rr);
    else ctx.rect(x, y, bw, bh);
    ctx.fill();
  }
}
