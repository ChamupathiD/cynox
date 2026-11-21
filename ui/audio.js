// FRIDAY browser audio + socket layer. ES module, no dependencies.
// Mic: getUserMedia -> 16 kHz AudioContext (browser resampler) -> AudioWorklet -> PCM16 chunks (~40 ms).
// Playback: gapless queue of 24 kHz PCM16 chunks.

const IN_RATE = 16000;
const OUT_RATE = 24000;
const CHUNK_MS = 40;

// Mic worklet. When the context already runs at the target rate (ratio 1) it only packs PCM16 chunks.
// Otherwise it low-passes with a Blackman-windowed sinc FIR (cutoff ~7.2 kHz, 48 taps) while resampling,
// so frequencies above the new Nyquist (8 kHz) do not alias into the speech band.
const WORKLET_SRC = `
class MicProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const o = options.processorOptions;
    this.ratio = sampleRate / o.targetRate;
    this.chunk = Math.round(o.targetRate * o.chunkMs / 1000);
    this.buf = new Float32Array(this.chunk);
    this.n = 0;
    this.half = 24;                         // 48 taps
    this.fc = Math.min(0.5, o.cutoffHz / sampleRate);  // cycles per input sample
    this.tail = new Float32Array(this.half);
    this.c = this.half;                     // next output centre, in tail+block coordinates
  }
  emit(v) {
    this.buf[this.n++] = v;
    if (this.n === this.chunk) {
      const out = new Int16Array(this.chunk);
      for (let k = 0; k < this.chunk; k++) {
        const s = Math.max(-1, Math.min(1, this.buf[k]));
        out[k] = s < 0 ? s * 32768 : s * 32767;
      }
      this.port.postMessage(out.buffer, [out.buffer]);
      this.n = 0;
    }
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    if (this.ratio === 1) {
      for (let i = 0; i < ch.length; i++) this.emit(ch[i]);
      return true;
    }
    const half = this.half, fc = this.fc, x = new Float32Array(this.tail.length + ch.length);
    x.set(this.tail); x.set(ch, this.tail.length);
    while (this.c + half < x.length) {
      const c0 = Math.floor(this.c);
      let acc = 0, wsum = 0;
      for (let k = c0 - half + 1; k <= c0 + half; k++) {
        const d = k - this.c;
        const u = 2 * fc * d;
        const sinc = Math.abs(u) < 1e-9 ? 1 : Math.sin(Math.PI * u) / (Math.PI * u);
        const t = Math.PI * d / half;
        const w = 0.42 + 0.5 * Math.cos(t) + 0.08 * Math.cos(2 * t);   // Blackman, centred
        const h = sinc * w;
        acc += h * x[k];
        wsum += h;
      }
      this.emit(acc / wsum);
      this.c += this.ratio;
    }
    const drop = Math.max(0, Math.floor(this.c) - half);
    this.tail = x.slice(drop);
    this.c -= drop;
    return true;
  }
}
registerProcessor('friday-mic', MicProcessor);
`;

async function addMicWorklet(ctx) {
  const blob = new Blob([WORKLET_SRC], { type: 'application/javascript' });
  const url = URL.createObjectURL(blob);
  try {
    await ctx.audioWorklet.addModule(url);
  } finally {
    URL.revokeObjectURL(url);
  }
}

function chunkRms(int16) {
  let sum = 0;
  for (let i = 0; i < int16.length; i++) { const v = int16[i] / 32768; sum += v * v; }
  return Math.sqrt(sum / (int16.length || 1));
}

export class FridayAudio {
  /**
   * bargeIn: while FRIDAY is speaking, forward mic audio only if it is clearly louder than her own
   * output (or the talk button was just pressed). false = drop all mic audio while she speaks.
   */
  constructor({ onChunk = null, bargeIn = true } = {}) {
    this.onChunk = onChunk;
    this.bargeIn = bargeIn;
    this.micCtx = null;
    this.outEl = null;
    this._talkAt = 0;
    this.ctx = null;
    this.stream = null;
    this.micNode = null;
    this.inputAnalyser = null;
    this.outputAnalyser = null;
    this.outGain = null;
    this.nextTime = 0;
    this.sources = new Set();
    this._inLevel = 0;
    this._outLevel = 0;
    this._inBuf = null;
    this._outBuf = null;
    this._raf = null;
    this.micOn = false;
  }

  async _ensureContext() {
    if (this.ctx) {
      if (this.ctx.state === 'suspended') await this.ctx.resume();
      return;
    }
    this.ctx = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: 'interactive' });
    this.inputAnalyser = this.ctx.createAnalyser();
    this.inputAnalyser.fftSize = 1024;
    this.inputAnalyser.smoothingTimeConstant = 0.6;
    this.outputAnalyser = this.ctx.createAnalyser();
    this.outputAnalyser.fftSize = 1024;
    this.outputAnalyser.smoothingTimeConstant = 0.6;
    this.outGain = this.ctx.createGain();
    this.outGain.connect(this.outputAnalyser);
    this._routeOutput();
    this._inBuf = new Float32Array(this.inputAnalyser.fftSize);
    this._outBuf = new Float32Array(this.outputAnalyser.fftSize);
    await addMicWorklet(this.ctx);
    const tick = () => {
      this._inLevel = this._smooth(this._inLevel, this.inputAnalyser, this._inBuf);
      this._outLevel = this._smooth(this._outLevel, this.outputAnalyser, this._outBuf);
      this._raf = requestAnimationFrame(tick);
    };
    tick();
  }

  // Chrome's echo canceller reliably references audio played through a media element, not raw Web Audio
  // output, so send playback through a MediaStream into a hidden <audio>. Falls back to ctx.destination.
  _routeOutput() {
    try {
      const dest = this.ctx.createMediaStreamDestination();
      const el = document.createElement('audio');
      el.autoplay = true;
      el.playsInline = true;
      el.hidden = true;
      el.srcObject = dest.stream;
      document.body.appendChild(el);
      this.outputAnalyser.connect(dest);
      this.outEl = el;
      this._kickOutEl();
    } catch {
      this.outEl = null;
      this.outputAnalyser.connect(this.ctx.destination);
    }
  }

  _kickOutEl() {
    if (!this.outEl || !this.outEl.paused) return;
    try {
      const p = this.outEl.play();
      if (p && p.catch) p.catch(() => {});   // NotAllowedError before the first gesture; retried on play()/startMic()
    } catch {}
  }

  _smooth(prev, analyser, buf) {
    analyser.getFloatTimeDomainData(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
    const rms = Math.sqrt(sum / buf.length);
    const target = Math.min(1, rms * 4);
    // fast attack, slower release
    return target > prev ? prev + (target - prev) * 0.5 : prev + (target - prev) * 0.12;
  }

  get inputLevel() { return this._inLevel; }
  get outputLevel() { return this._outLevel; }

  /** Start the microphone. Resolves once audio is flowing. */
  async startMic() {
    if (this.micOn) return;
    await this._ensureContext();
    this._kickOutEl();
    this._talkAt = performance.now();
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    // Preferred: a 16 kHz context, so the browser's own (low-passing) resampler does 48k -> 16k.
    let ctx = null, src = null;
    try {
      ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: IN_RATE, latencyHint: 'interactive' });
      if (ctx.sampleRate !== IN_RATE) throw new Error('rate not honoured');
      src = ctx.createMediaStreamSource(this.stream);
      await addMicWorklet(ctx);
      this.micCtx = ctx;
    } catch {
      if (ctx) { try { await ctx.close(); } catch {} }
      ctx = null; src = null; this.micCtx = null;
    }
    if (!ctx) {  // fallback: shared context + FIR low-pass inside the worklet
      ctx = this.ctx;
      src = ctx.createMediaStreamSource(this.stream);
    } else if (ctx.state === 'suspended') {
      await ctx.resume();
    }
    this.inputAnalyser = ctx.createAnalyser();
    this.inputAnalyser.fftSize = 1024;
    this.inputAnalyser.smoothingTimeConstant = 0.6;
    this._inBuf = new Float32Array(this.inputAnalyser.fftSize);
    this.micNode = new AudioWorkletNode(ctx, 'friday-mic', {
      numberOfInputs: 1,
      numberOfOutputs: 0,
      processorOptions: { targetRate: IN_RATE, chunkMs: CHUNK_MS, cutoffHz: 7200 },
    });
    this.micNode.port.onmessage = (e) => this._onMicChunk(e.data);
    src.connect(this.inputAnalyser);
    src.connect(this.micNode);
    this._micSrc = src;
    this.micOn = true;
  }

  /** Mark an explicit talk-button press: lets the next 1.5 s of mic audio through even while FRIDAY speaks. */
  noteTalk() { this._talkAt = performance.now(); }

  _onMicChunk(buf) {
    if (!this.onChunk) return;
    if (this.playing) {
      if (!this.bargeIn) return;
      if (performance.now() - this._talkAt > 1500) {
        const inRms = chunkRms(new Int16Array(buf));
        const outRms = this._outLevel / 4;   // _outLevel is rms * 4, clamped to 1
        if (inRms <= Math.max(0.02, outRms * 0.6)) return;
      }
    }
    this.onChunk(buf);
  }

  stopMic() {
    if (!this.micOn) return;
    try { this._micSrc.disconnect(); } catch {}
    try { this.micNode.disconnect(); this.micNode.port.onmessage = null; } catch {}
    if (this.stream) this.stream.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.micNode = null;
    this._micSrc = null;
    if (this.micCtx) { try { this.micCtx.close(); } catch {} this.micCtx = null; }
    this.micOn = false;
    if (this.ctx) {  // keep the level meter on the main context
      this.inputAnalyser = this.ctx.createAnalyser();
      this.inputAnalyser.fftSize = 1024;
      this.inputAnalyser.smoothingTimeConstant = 0.6;
      this._inBuf = new Float32Array(this.inputAnalyser.fftSize);
    }
  }

  /** Queue a chunk of 24 kHz PCM16 LE mono audio for gapless playback. */
  async play(arrayBuffer) {
    await this._ensureContext();
    this._kickOutEl();
    const pcm = new Int16Array(arrayBuffer, 0, arrayBuffer.byteLength >> 1);
    if (!pcm.length) return;
    const buf = this.ctx.createBuffer(1, pcm.length, OUT_RATE);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
    const src = this.ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.outGain);
    const now = this.ctx.currentTime;
    if (this.nextTime < now + 0.02) this.nextTime = now + 0.06; // small jitter cushion
    src.start(this.nextTime);
    this.nextTime += buf.duration;
    this.sources.add(src);
    src.onended = () => this.sources.delete(src);
  }

  /** Flush queued playback (call on interrupt). */
  stop() {
    for (const s of this.sources) {
      try { s.onended = null; s.stop(); } catch {}
    }
    this.sources.clear();
    if (this.ctx) this.nextTime = this.ctx.currentTime;
  }

  /** True while queued audio is still scheduled to play. */
  get playing() {
    return !!this.ctx && this.nextTime > this.ctx.currentTime;
  }

  async close() {
    this.stopMic();
    this.stop();
    if (this._raf) cancelAnimationFrame(this._raf);
    if (this.outEl) { try { this.outEl.pause(); this.outEl.srcObject = null; this.outEl.remove(); } catch {} this.outEl = null; }
    if (this.ctx) await this.ctx.close();
    this.ctx = null;
  }
}

export class FridaySocket {
  constructor(url = null) {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    this.url = url || `${proto}://${location.host}/ws`;
    this.ws = null;
    this.handlers = new Map();
    this.audioHandler = null;
    this.wantOpen = false;
    this.attempt = 0;
    this._timer = null;
  }

  on(type, fn) {
    if (!this.handlers.has(type)) this.handlers.set(type, new Set());
    this.handlers.get(type).add(fn);
    return () => this.handlers.get(type).delete(fn);
  }

  onAudio(fn) { this.audioHandler = fn; }

  _emit(type, data) {
    const set = this.handlers.get(type);
    if (set) for (const fn of set) fn(data);
    const any = this.handlers.get('*');
    if (any) for (const fn of any) fn(data);
  }

  connect() {
    this.wantOpen = true;
    this._open();
  }

  _open() {
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) return;
    const ws = new WebSocket(this.url);
    ws.binaryType = 'arraybuffer';
    this.ws = ws;
    ws.onopen = () => {
      this.attempt = 0;
      this._emit('open', { type: 'open' });
    };
    ws.onmessage = (e) => {
      if (typeof e.data === 'string') {
        let msg;
        try { msg = JSON.parse(e.data); } catch { return; }
        this._emit(msg.type, msg);
      } else if (this.audioHandler) {
        this.audioHandler(e.data);
      }
    };
    ws.onclose = () => {
      this._emit('close', { type: 'close' });
      if (this.ws === ws) this.ws = null;
      if (this.wantOpen) {
        const delay = Math.min(10000, 400 * 2 ** this.attempt++) * (0.75 + Math.random() * 0.5);
        this._timer = setTimeout(() => this._open(), delay);
      }
    };
    ws.onerror = () => { try { ws.close(); } catch {} };
  }

  close() {
    this.wantOpen = false;
    clearTimeout(this._timer);
    if (this.ws) this.ws.close();
  }

  get connected() { return !!this.ws && this.ws.readyState === WebSocket.OPEN; }

  _sendJSON(obj) {
    if (this.connected) this.ws.send(JSON.stringify(obj));
  }

  sendAudio(arrayBuffer) { if (this.connected) this.ws.send(arrayBuffer); }
  sendText(text) { this._sendJSON({ type: 'text', text }); }
  interrupt() { this._sendJSON({ type: 'interrupt' }); }
  setMic(on) { this._sendJSON({ type: 'mic', on: !!on }); }
}
