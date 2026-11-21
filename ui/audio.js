// FRIDAY browser audio + socket layer. ES module, no dependencies.
// Mic: getUserMedia -> AudioWorklet -> 16 kHz PCM16 chunks (~40 ms).
// Playback: gapless queue of 24 kHz PCM16 chunks.

const IN_RATE = 16000;
const OUT_RATE = 24000;
const CHUNK_MS = 40;

const WORKLET_SRC = `
class MicProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const o = options.processorOptions;
    this.ratio = sampleRate / o.targetRate;
    this.chunk = Math.round(o.targetRate * o.chunkMs / 1000);
    this.buf = new Float32Array(this.chunk);
    this.n = 0;
    this.pos = 0;      // fractional read position into current input block (carry-over)
    this.last = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    // linear-interpolation resample with simple box averaging when downsampling
    while (this.pos < ch.length) {
      const i = Math.floor(this.pos);
      const f = this.pos - i;
      const a = i === 0 && f === 0 ? ch[0] : ch[i];
      const b = i + 1 < ch.length ? ch[i + 1] : ch[i];
      this.buf[this.n++] = a + (b - a) * f;
      this.pos += this.ratio;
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
    this.pos -= ch.length;
    return true;
  }
}
registerProcessor('friday-mic', MicProcessor);
`;

export class FridayAudio {
  constructor({ onChunk = null } = {}) {
    this.onChunk = onChunk;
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
    this.outputAnalyser.connect(this.ctx.destination);
    this._inBuf = new Float32Array(this.inputAnalyser.fftSize);
    this._outBuf = new Float32Array(this.outputAnalyser.fftSize);
    const blob = new Blob([WORKLET_SRC], { type: 'application/javascript' });
    const url = URL.createObjectURL(blob);
    try {
      await this.ctx.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    const tick = () => {
      this._inLevel = this._smooth(this._inLevel, this.inputAnalyser, this._inBuf);
      this._outLevel = this._smooth(this._outLevel, this.outputAnalyser, this._outBuf);
      this._raf = requestAnimationFrame(tick);
    };
    tick();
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
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    const src = this.ctx.createMediaStreamSource(this.stream);
    this.micNode = new AudioWorkletNode(this.ctx, 'friday-mic', {
      numberOfInputs: 1,
      numberOfOutputs: 0,
      processorOptions: { targetRate: IN_RATE, chunkMs: CHUNK_MS },
    });
    this.micNode.port.onmessage = (e) => {
      if (this.onChunk) this.onChunk(e.data);
    };
    src.connect(this.inputAnalyser);
    src.connect(this.micNode);
    this._micSrc = src;
    this.micOn = true;
  }

  stopMic() {
    if (!this.micOn) return;
    try { this._micSrc.disconnect(); } catch {}
    try { this.micNode.disconnect(); this.micNode.port.onmessage = null; } catch {}
    if (this.stream) this.stream.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.micNode = null;
    this._micSrc = null;
    this.micOn = false;
  }

  /** Queue a chunk of 24 kHz PCM16 LE mono audio for gapless playback. */
  async play(arrayBuffer) {
    await this._ensureContext();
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
