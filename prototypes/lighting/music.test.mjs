import test from 'node:test';
import assert from 'node:assert/strict';
import { bands, musicDefaults, PreviewPlayer, musicSampler, modes } from './music.js';
import { looks } from './looks.js';

test('frequency bands distinguish a midrange note and decay with smoothing', () => {
  const fft = new Uint8Array(1024);
  const settings = musicDefaults();
  fft[Math.round((440 * 2048) / 48000)] = 255;
  const tone = bands(fft, 48000, Array(16).fill(0), settings);
  assert.equal(tone.bins.indexOf(tone.mids), 6);
  assert.equal(tone.bass, 0);
  assert.equal(tone.highs, 0);
  assert.ok(tone.mids > 0.8);
  const soft = bands(fft, 48000, Array(16).fill(0), { ...settings, sensitivity: 10 });
  assert.ok(soft.mids < tone.mids / 2);
  fft.fill(0);
  const decay = bands(fft, 48000, tone.bins, settings);
  assert.ok(decay.mids > 0 && decay.mids < tone.mids);
  assert.equal(bands(fft, 48000, tone.bins, { ...settings, smoothing: 0 }).mids, 0);
});

test('each visualizer responds to energy without exceeding display brightness', () => {
  const energy = (v) => ({
    bass: v,
    mids: v,
    highs: v,
    level: v,
    bins: Array(16).fill(v),
    history: Array(48).fill(v),
    ripple: v ? 0.5 : Infinity,
  });
  for (const mode of Object.keys(modes)) {
    const sample = (v) => musicSampler(mode, looks[0], 0, 0.6, energy(v))(0, 0, 1.4, 0);
    assert.ok(sample(0).gain < sample(1).gain, mode);
    assert.ok(sample(1).gain <= 0.6, mode);
  }
  const note = { ...energy(0), highs: 1 };
  const adjusted = (response) => musicSampler('look', { ...looks[0], response }, 0, 0.6, note)(0, 0, 1, 0);
  assert.ok(adjusted('highs').gain > adjusted('bass').gain);
});

test('Sendspin clock offset shifts only the analysis playhead and wraps at loop boundaries', async () => {
  const player = new PreviewPlayer();
  const voices = [];
  player.prepare = async () => {};
  player.ctx = {
    currentTime: 0,
    createBufferSource: () => {
      const voice = {
        connect() {},
        stop() {
          this.stopped = true;
        },
        disconnect() {},
        start(now, pos) {
          this.pos = pos;
        },
      };
      voices.push(voice);
      return voice;
    },
  };
  player.buffer = { duration: 4 };
  player.align(250);
  await player.play();
  assert.equal(voices[0].pos, 0);
  assert.equal(voices[1].pos, 3.75);
  player.ctx.currentTime = 1;
  player.align(-500);
  assert.equal(voices[2].pos, 1.5);
  assert.equal(voices[1].stopped, true);
  assert.ok(!voices[0].stopped);
  player.pause();
  assert.equal(player.time, 1);
  assert.ok(voices.every((v) => v.stopped));
  player.select('wled');
  player.buffer = { duration: 4 };
  await player.play();
  assert.equal(voices.at(-1).pos, 0);
});
