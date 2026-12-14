// Two original instrumental loops. The very same PCM drives playback and the analyzer.
import { clamp, sampler } from './looks.js';

export const tracks = [
  { name: 'Violet Hour', bpm: 108, art: 'look2', root: 110 },
  { name: 'Night Ferry', bpm: 128, art: 'look3', root: 82.407 },
];
export const modes = {
  scroll: 'Beat Scroll',
  spectrum: 'Spectrum',
  ripples: 'Bass Ripples',
  vu: 'Bass VU',
  pulse: 'Album Pulse',
  look: 'My look',
};
export const musicDefaults = () => ({ mode: 'scroll', sensitivity: 100, smoothing: 35, offset: 0, album: true });
const tau = Math.PI * 2;
const wrap = (elapsed, duration) => ((elapsed % duration) + duration) % duration;

function compose(ctx, track) {
  const rate = 24000,
    beat = 60 / track.bpm,
    bars = 8;
  const buffer = ctx.createBuffer(1, Math.round(rate * bars * 4 * beat), rate);
  const pcm = buffer.getChannelData(0);
  let seed = 507;
  // Render notes across the wrap so their tails carry naturally into the next phrase.
  function voice(start, length, play) {
    const index = Math.round(start * beat * rate);
    for (let i = 0; i < length * rate; i++) {
      const t = i / rate;
      pcm[(index + i) % pcm.length] += play(t) * Math.min(1, t * 400, (length - t) * 80);
    }
  }
  const bright = track.bpm > 120;
  for (let bar = 0; bar < bars; bar++) {
    const key = (bright ? [0, 5, 3, -2] : [0, -4, 3, -2])[bar % 4];
    const hz = (n) => track.root * 2 ** ((key + n) / 12);
    const chord = key === 0 || key === -2 ? [0, 3, 7, 10] : [0, 4, 7, 11];
    for (const n of chord)
      voice(
        bar * 4,
        beat * 4.5,
        (t) => 0.032 * Math.sin(tau * hz(n + 12) * t) * Math.sin((Math.PI * t) / (beat * 4.5)),
      );
    for (let j = 0; j < 8; j++) {
      const when = bar * 4 + j / 2;
      if (j % 2 === 0 && (j !== 2 || bright)) {
        voice(
          when,
          0.38,
          (t) => 0.42 * Math.sin(tau * (48 * t + 1.9 * (1 - Math.exp(-50 * t)))) * Math.exp(-11 * t),
        );
        const root = hz(j === 6 && bar % 2 ? 7 : 0) / 2;
        voice(when + 0.12, beat * 0.83, (t) => 0.19 * Math.sin(tau * root * t) * Math.exp(-5 * t));
      }
      if (j % 2 || j === 2 || j === 6) {
        const snare = j % 2 === 0;
        let prev = 0;
        voice(when, 0.16, (t) => {
          seed = (seed * 16807) % 2147483647;
          const noise = seed / 1073741824 - 1;
          const value = (noise - prev) * (snare ? 0.095 : 0.045) * Math.exp(-(snare ? 30 : 62) * t);
          prev = noise;
          return value;
        });
      }
      if (j !== 2 && j !== 5) {
        const n = chord[(j + (bar % 2)) % 4] + (j === 6 ? 36 : 24);
        const f = hz(n);
        voice(
          when,
          0.95,
          (t) =>
            0.1 * Math.sin(tau * f * t + 0.7 * Math.sin(tau * 2 * f * t) * Math.exp(-13 * t)) * Math.exp(-6 * t),
        );
      }
    }
  }
  return buffer;
}

// Collapse the FFT into 16 bands and mirror the engine's fast attack and adjustable release.
export function bands(bytes, rate, previous, { sensitivity, smoothing }) {
  const edges = [32, 63, 95, 130, 180, 250, 355, 500, 710, 1000, 1410, 2000, 2830, 4000, 5650, 8000, 12000];
  const bins = previous.map((prev, i) => {
    const start = Math.round((edges[i] * 2 * bytes.length) / rate);
    const end = Math.min(bytes.length, Math.round((edges[i + 1] * 2 * bytes.length) / rate));
    let peak = 0;
    for (let bin = start; bin < end; bin++) peak = Math.max(peak, bytes[bin]);
    const next = clamp((((peak / 255) ** 2 * sensitivity) / 100) * (i >= 11 ? 1.65 : 1));
    const keep = (smoothing / 100) * (next >= prev ? 0.35 : 1);
    return prev * keep + next * (1 - keep);
  });
  const bass = Math.max(...bins.slice(0, 4)),
    mids = Math.max(...bins.slice(4, 11)),
    highs = Math.max(...bins.slice(11));
  return { bins, bass, mids, highs, level: 0.5 * bass + 0.32 * mids + 0.18 * highs };
}

export class PreviewPlayer {
  constructor() {
    this.index = 0;
    this.source = 'sendspin';
    this.position = 0;
    this.nodes = [];
    this.resetMeter();
    this.muted = false;
    this.request = 0;
  }
  get track() {
    return this.source === 'file' ? this.local : tracks[this.index];
  }
  get duration() {
    return this.buffer?.duration ?? (32 * 60) / this.track.bpm;
  }
  get playing() {
    return this.nodes.length > 0;
  }
  get time() {
    return this.playing ? wrap(this.ctx.currentTime - this.started, this.duration) : this.position;
  }
  resetMeter() {
    this.bins = Array(16).fill(0);
    this.history = Array(48).fill(0);
    this.lastHit = -Infinity;
  }
  prepare() {
    if (!this.ctx) {
      const Context = window.AudioContext || window.webkitAudioContext;
      this.ctx = new Context();
      this.output = this.ctx.createGain();
      this.output.connect(this.ctx.destination);
      this.analyzer = this.ctx.createAnalyser();
      this.analyzer.fftSize = 2048;
      this.analyzer.minDecibels = -80;
      this.analyzer.maxDecibels = -21;
      this.analyzer.smoothingTimeConstant = 0;
      this.bytes = new Uint8Array(this.analyzer.frequencyBinCount);
      this.output.gain.value = this.muted ? 0 : 0.55;
    }
    return this.ctx.resume();
  }
  volume(muted) {
    this.muted = muted;
    if (this.output) this.output.gain.setTargetAtTime(muted ? 0 : 0.55, this.ctx.currentTime, 0.012);
  }
  async play() {
    const request = ++this.request;
    await this.prepare();
    if (request !== this.request || this.playing) return;
    this.buffer ??= compose(this.ctx, this.track);
    const now = this.ctx.currentTime;
    this.started = now - this.position;
    // A second, inaudible playhead can lead or follow the output, including at loop boundaries.
    const offset = this.source === 'sendspin' ? this.offset || 0 : 0;
    for (const [node, delay] of [
      [this.output, 0],
      [this.analyzer, offset],
    ]) {
      this.nodes.push(this.startVoice(node, now, this.position - delay / 1000));
    }
  }
  startVoice(node, now, position) {
    const voice = this.ctx.createBufferSource();
    voice.buffer = this.buffer;
    voice.loop = true;
    voice.connect(node);
    voice.start(now, wrap(position, this.duration));
    return voice;
  }
  align(offset) {
    this.offset = offset;
    if (!this.playing || this.source !== 'sendspin') return;
    this.nodes[1].stop();
    this.nodes[1].disconnect();
    this.nodes[1] = this.startVoice(this.analyzer, this.ctx.currentTime, this.time - offset / 1000);
  }
  pause() {
    this.request++;
    this.position = this.time;
    for (const voice of this.nodes) {
      voice.stop();
      voice.disconnect();
    }
    this.nodes = [];
    this.resetMeter();
  }
  async seek(time) {
    const resume = this.playing;
    this.pause();
    this.position = wrap(time, this.duration);
    if (resume) await this.play();
  }
  select(source, index = 0) {
    this.pause();
    this.position = 0;
    this.index = index;
    this.source = source;
    this.local = null;
    this.buffer = null;
  }
  async open(file) {
    this.pause();
    const request = this.request;
    await this.prepare();
    const decoded = await this.ctx.decodeAudioData(await file.arrayBuffer());
    if (this.request !== request) return;
    this.select('file');
    this.local = { name: file.name, art: 'look7' };
    this.buffer = decoded;
  }
  read(settings) {
    this.analyzer.getByteFrequencyData(this.bytes);
    const data = bands(this.bytes, this.ctx.sampleRate, this.bins, settings);
    this.bins = data.bins;
    this.history.unshift(data.level);
    this.history.pop();
    const now = this.ctx.currentTime;
    if (data.bass > 0.46 && now - this.lastHit > 0.32) this.lastHit = now;
    return { ...data, history: this.history, ripple: (now - this.lastHit) * 1.25 };
  }
}

export function musicSampler(mode, look, time, brightness, audio) {
  const { bass, mids, highs, level, bins, history, ripple } = audio;
  const base = sampler(look, time, brightness);
  return (x, y, z, i) => {
    const height = clamp(z / 2.8);
    let intensity,
      shift = 0;
    switch (mode) {
      case 'scroll':
        intensity = history[Math.floor(height * (history.length - 1))] * 1.45;
        shift = intensity;
        break;
      case 'spectrum':
        intensity = bins[Math.floor(clamp(0.5 + x / 7 + y * 0.06, 0, 0.999) * 16)] * 1.35;
        shift = intensity * 0.9;
        break;
      case 'ripples':
        intensity = 0.24 * bass + 0.15 * highs + Math.exp(-65 * (height - ripple) ** 2);
        shift = height;
        break;
      case 'vu':
        intensity = clamp(0.5 + (bass * 0.65 + level * 0.55 - height) * 11);
        break;
      case 'pulse':
        intensity = 0.72 * level + 0.54 * (height < 0.33 ? bass : height < 0.67 ? mids : highs);
        shift = level * 1.6;
        break;
      case 'look':
        intensity = audio[look.response] ?? level;
        break;
    }
    const color = base(x, y, z + shift, i);
    color.gain *= 0.17 + 0.83 * clamp(intensity);
    color.light = color.c.map((v) => Math.round(v * color.gain));
    return color;
  };
}

// Draw a miniature of each spatial response instead of reusing a scene thumbnail.
export function visualizerArt(canvas, mode) {
  canvas.width = 320;
  canvas.height = 224;
  const c = canvas.getContext('2d');
  const rgb =
    mode === 'spectrum'
      ? ['#067af2', '#43fbed', '#51ff9a']
      : mode === 'vu'
        ? ['#ee126c', '#ff8326', '#ffda64']
        : mode === 'ripples'
          ? ['#6e56ff', '#df65f9', '#ffaafa']
          : ['#385af9', '#bc66ff', '#51e4ff'];
  c.fillStyle = '#0c0b24';
  c.fillRect(0, 0, 320, 224);
  const grad = c.createLinearGradient(20, 150, 290, 0);
  rgb.forEach((v, i) => grad.addColorStop(i / 2, v));
  c.strokeStyle = grad;
  c.fillStyle = grad;
  c.lineCap = 'round';
  c.shadowBlur = 16;
  c.shadowColor = rgb[1];
  if (mode === 'spectrum') {
    for (let i = 0; i < 23; i++) {
      const h =
        5 + 47 * Math.cos(0.32 * i) ** 2 * (0.52 + 0.48 * Math.sin(i * 4.2)) + 12 * Math.sin(0.21 * i) ** 2;
      c.beginPath();
      c.lineWidth = 7;
      c.moveTo(17 + i * 13, 101 - h);
      c.lineTo(17 + i * 13, 101 + h);
      c.stroke();
    }
  } else if (mode === 'vu') {
    for (let i = 0; i < 10; i++)
      for (let j = 0; j < 10; j++) {
        c.globalAlpha = j <= 4 + 2.8 * Math.sin(i * 1.67) + 2 * Math.sin(i * 0.32) ? 1 : 0.14;
        c.fillRect(21 + i * 28, 158 - j * 15, 22, 9);
      }
  } else if (mode === 'ripples') {
    for (let i = 0; i < 8; i++) {
      c.beginPath();
      c.lineWidth = 4;
      c.globalAlpha = 1 - i * 0.093;
      c.ellipse(160, 97, 12 + 20 * i, 5 + 10 * i, -0.24, 0, tau);
      c.stroke();
    }
  } else {
    for (let i = 0; i < 11; i++) {
      c.beginPath();
      c.lineWidth = i === 5 ? 5 : 2;
      c.globalAlpha = 1 - 0.14 * Math.abs(i - 5);
      for (let x = 0; x <= 320; x += 3)
        c.lineTo(x, 65 + i * 7 + 33 * Math.sin(x * 0.021 + i * 0.24) + 12 * Math.sin(x * 0.04));
      c.stroke();
    }
  }
}
