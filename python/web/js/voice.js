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
  below: 0,
  barge: 0,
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
    if (this.speech) { this.speech = false; this.flushRaw(); wsSend({ type: "vad", on: false }); }
    try { this.worklet && this.worklet.disconnect(); } catch (e) {}
    try { this.stream && this.stream.getTracks().forEach((t) => t.stop()); } catch (e) {}
    try { this.ctx && this.ctx.close(); } catch (e) {}
    this.ctx = null;
    this.stream = null;
    VIZ.blocks.length = 0;
  },

  reset() {
    this.speech = false;
    this.above = 0;
    this.below = 0;
    this.barge = 0;
    this.silMs = 0;
    this.totalMs = 0;
    this.pre = [];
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
    for (let i = 0; i < buf.length; i += 4) s += buf[i] * buf[i];
    s /= Math.ceil(buf.length / 4);
    return Math.sqrt(s);
  },

  to16k(buf) {
    if (this.rate === 16000) return buf;
    const outLen = Math.round(buf.length * 16000 / this.rate);
    const out = new Float32Array(outLen);
    const step = buf.length / outLen;
    for (let i = 0; i < outLen; i++) {
      const p = i * step;
      const i0 = Math.floor(p);
      const i1 = Math.min(i0 + 1, buf.length - 1);
      out[i] = buf[i0] + (buf[i1] - buf[i0]) * (p - i0);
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
    const level = this.rms(block);
    VIZ.blocks.push(level);
    if (VIZ.blocks.length > VIZ.max) VIZ.blocks.shift();
    const ms = Math.round(0.064 * 1000);
    const pcm = this.i16(this.to16k(block));

    if (STATE.speaking) {
      if (level > 0.022) this.barge += ms; else this.barge = 0;
      if (this.barge >= 190) {
        this.barge = 0;
        interruptAI();
        toast("interrupted");
      }
    }

    const OPEN = 0.016, CLOSE = 0.008;
    if (!this.speech) {
      if (level > OPEN) {
        this.above += ms;
        if (this.above >= 130) {
          this.speech = true;
          this.below = 0;
          this.silMs = 0;
          this.totalMs = 0;
          this.flushRaw();
          wsSend({ type: "vad", on: true });
          const held = this.pre;
          this.pre = [];
          for (const p of held) wsSendBytes(p);
          this.raw(pcm);
          this.totalMs = ms;
        }
      } else {
        this.above = 0;
        this.pre.push(pcm);
        if (this.pre.length > 8) this.pre.shift();
      }
    } else {
      this.raw(pcm);
      this.totalMs += ms;
      if (level < CLOSE) {
        this.silMs += ms;
        if (this.silMs >= 900 || this.totalMs >= 22000) this.finish();
      } else {
        this.silMs = 0;
      }
    }
  },

  raw(pcm) {
    if (!this.pendingSend) this.pendingSend = [];
    this.pendingSend.push(pcm);
    const size = this.pendingSend.reduce((a, b) => a + b.length, 0);
    if (size >= 8192) {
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
  },
};

const Speaker = {
  ctx: null,
  analyser: null,
  data: null,
  queue: [],
  node: null,
  playing: false,

  ensure() {
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      this.ctx = new AC();
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 128;
      this.data = new Uint8Array(this.analyser.frequencyBinCount);
      this.analyser.connect(this.ctx.destination);
    }
    if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
    return this.ctx;
  },

  async push(b64) {
    if (STATE.muted) return;
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const ctx = this.ensure();
    let buf;
    try { buf = await ctx.decodeAudioData(bytes.buffer.slice(0)); }
    catch (e) { console.warn("audio decode failed", e); return; }
    this.queue.push(buf);
    if (!this.playing) this.next();
  },

  next() {
    if (STATE.muted) { this.queue = []; }
    const buf = this.queue.shift();
    if (!buf) {
      this.playing = false;
      STATE.speaking = false;
      refreshStatus();
      return;
    }
    const ctx = this.ensure();
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.analyser);
    src.onended = () => {
      this.node = null;
      this.next();
    };
    this.node = src;
    this.playing = true;
    STATE.speaking = true;
    STATE.thinking = false;
    refreshStatus();
    src.start();
  },

  stopAll() {
    this.queue = [];
    if (this.node) {
      try { this.node.stop(); } catch (e) {}
      try { this.node.disconnect(); } catch (e) {}
      this.node = null;
    }
    this.playing = false;
    STATE.speaking = false;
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
  const mic = $("micCanvas"), ai = $("aiCanvas");
  if (mic && ai) {
    fitCanvas(mic);
    fitCanvas(ai);
    drawBars(mic, micLevels(), 0.22);
    drawBars(ai, aiLevels(), 0.0);
  }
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

function aiLevels() {
  const n = 40;
  const out = new Array(n).fill(0);
  if (!Speaker.playing) return out;
  const d = Speaker.data;
  Speaker.analyser.getByteFrequencyData(d);
  for (let i = 0; i < n; i++) out[i] = d[Math.floor(i / n * d.length * 0.75)] / 255;
  return out;
}

function drawBars(c, levels, idleFloor) {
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
    const a = idle ? 0.05 + 0.03 * Math.sin(Date.now() / 700 + i * 0.55)
                   : Math.min(1, 0.25 + v * 1.6);
    const bh = idle ? 2 * (window.devicePixelRatio || 1)
                    : Math.max(2 * (window.devicePixelRatio || 1), v * h * 0.86);
    const x = i * (bw + gap);
    ctx.fillStyle = "rgba(255,255,255," + (idle ? a * 0.5 : a) + ")";
    const rr = Math.min(bw / 2, 3);
    ctx.beginPath();
    const y = mid - bh / 2;
    if (ctx.roundRect) ctx.roundRect(x, y, bw, bh, rr);
    else ctx.rect(x, y, bw, bh);
    ctx.fill();
  }
}
