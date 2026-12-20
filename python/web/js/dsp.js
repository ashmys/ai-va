"use strict";

function makeBiquadHPF(sampleRate, cutoffHz) {
  const sr = sampleRate || 16000;
  const fc = Math.max(20, Math.min(sr * 0.4, cutoffHz || 85));
  const w0 = (2 * Math.PI * fc) / sr;
  const cos = Math.cos(w0);
  const sin = Math.sin(w0);
  const alpha = sin / Math.SQRT2;
  const a0 = 1 + alpha;
  return {
    b0: ((1 + cos) / 2) / a0,
    b1: (-(1 + cos)) / a0,
    b2: ((1 + cos) / 2) / a0,
    a1: (-2 * cos) / a0,
    a2: (1 - alpha) / a0,
    x1: 0,
    x2: 0,
    y1: 0,
    y2: 0,
    process(input) {
      const out = new Float32Array(input.length);
      for (let i = 0; i < input.length; i++) {
        const x = input[i];
        const y = this.b0 * x + this.b1 * this.x1 + this.b2 * this.x2 - this.a1 * this.y1 - this.a2 * this.y2;
        this.x2 = this.x1;
        this.x1 = x;
        this.y2 = this.y1;
        this.y1 = y;
        out[i] = y;
      }
      return out;
    },
    reset() {
      this.x1 = 0;
      this.x2 = 0;
      this.y1 = 0;
      this.y2 = 0;
    },
  };
}

function fftInPlace(re, im, inverse) {
  const n = re.length;
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    while (j & bit) {
      j ^= bit;
      bit >>= 1;
    }
    j ^= bit;
    if (i < j) {
      const tr = re[i];
      re[i] = re[j];
      re[j] = tr;
      const ti = im[i];
      im[i] = im[j];
      im[j] = ti;
    }
  }
  const dir = inverse ? 1 : -1;
  for (let len = 2; len <= n; len <<= 1) {
    const ang = (dir * 2 * Math.PI) / len;
    const wlr = Math.cos(ang);
    const wli = Math.sin(ang);
    const half = len >> 1;
    for (let i = 0; i < n; i += len) {
      let wr = 1;
      let wi = 0;
      for (let j = 0; j < half; j++) {
        const a = i + j;
        const b = a + half;
        const ur = re[a];
        const ui = im[a];
        const vr = re[b] * wr - im[b] * wi;
        const vi = re[b] * wi + im[b] * wr;
        re[a] = ur + vr;
        im[a] = ui + vi;
        re[b] = ur - vr;
        im[b] = ui - vi;
        const nr = wr * wlr - wi * wli;
        wi = wr * wli + wi * wlr;
        wr = nr;
      }
    }
  }
  if (inverse) {
    for (let i = 0; i < n; i++) {
      re[i] /= n;
      im[i] /= n;
    }
  }
}

function makeSpectralSubtractor(size) {
  const n = size || 256;
  const win = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    win[i] = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (n - 1)));
  }
  const noiseMag = new Float32Array(n);
  const re = new Float32Array(n);
  const im = new Float32Array(n);
  return {
    n,
    win,
    noiseMag,
    re,
    im,
    initialized: false,
    overSub: 1.6,
    floor: 0.08,
    alpha: 0.08,
    reset() {
      this.noiseMag.fill(0);
      this.initialized = false;
    },
    process(input, learnNoise) {
      const out = new Float32Array(input.length);
      const step = this.n >> 1;
      const norm = new Float32Array(input.length);
      for (let pos = 0; pos < input.length; pos += step) {
        for (let i = 0; i < this.n; i++) {
          const idx = pos + i;
          this.re[i] = idx < input.length ? input[idx] * this.win[i] : 0;
          this.im[i] = 0;
        }
        fftInPlace(this.re, this.im, false);
        for (let i = 0; i < this.n; i++) {
          const mag = Math.hypot(this.re[i], this.im[i]);
          if (learnNoise) {
            if (!this.initialized) this.noiseMag[i] = mag;
            else this.noiseMag[i] = this.noiseMag[i] * (1 - this.alpha) + mag * this.alpha;
          }
          const sub = mag - this.overSub * this.noiseMag[i];
          const clean = Math.max(mag * this.floor, sub);
          const scale = mag > 1e-8 ? clean / mag : 0;
          this.re[i] *= scale;
          this.im[i] *= scale;
        }
        if (learnNoise && !this.initialized) this.initialized = true;
        fftInPlace(this.re, this.im, true);
        for (let i = 0; i < this.n; i++) {
          const idx = pos + i;
          if (idx >= input.length) break;
          out[idx] += this.re[i] * this.win[i];
          norm[idx] += this.win[i] * this.win[i];
        }
      }
      for (let i = 0; i < input.length; i++) {
        out[i] = norm[i] > 1e-6 ? out[i] / norm[i] : input[i];
      }
      return out;
    },
  };
}

function makeAdaptiveGate(sampleRate) {
  const sr = sampleRate || 16000;
  return {
    env: 0,
    gain: 0,
    attackCoeff: Math.exp(-1 / (sr * 0.006)),
    releaseCoeff: Math.exp(-1 / (sr * 0.085)),
    reset() {
      this.env = 0;
      this.gain = 0;
    },
    process(input, openThresh, closeThresh) {
      const out = new Float32Array(input.length);
      let open = this.gain > 0.5;
      for (let i = 0; i < input.length; i++) {
        const x = input[i];
        const a = Math.abs(x);
        this.env = a > this.env ? a : this.env * 0.996 + a * 0.004;
        if (this.env >= openThresh) open = true;
        else if (this.env <= closeThresh) open = false;
        const target = open ? 1 : 0.04;
        const c = target > this.gain ? this.attackCoeff : this.releaseCoeff;
        this.gain = c * this.gain + (1 - c) * target;
        out[i] = x * this.gain;
      }
      return out;
    },
  };
}

const DSP = {
  hpf: null,
  spec: null,
  gate: null,
  rate: 16000,
  configure(sampleRate) {
    this.rate = sampleRate || 16000;
    this.hpf = makeBiquadHPF(this.rate, 85);
    this.spec = makeSpectralSubtractor(256);
    this.gate = makeAdaptiveGate(this.rate);
  },
  reset() {
    if (this.hpf) this.hpf.reset();
    if (this.spec) this.spec.reset();
    if (this.gate) this.gate.reset();
  },
  process(block, openThresh, closeThresh, learnNoise, opts) {
    if (!opts || opts.enabled !== true) return block;
    if (!this.hpf) this.configure(this.rate);
    let sig = block;
    if (opts.hpf !== false) sig = this.hpf.process(sig);
    if (opts.spectral !== false) sig = this.spec.process(sig, learnNoise);
    if (opts.gate !== false) sig = this.gate.process(sig, openThresh, closeThresh);
    return sig;
  },
};
