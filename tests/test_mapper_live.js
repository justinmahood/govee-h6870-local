'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const script = require.resolve('../apps/server/src/server/static/mapper_live.js');
const { buildDecoder, decodeScores, describeMapFit, detectBlobs, frameSize } = require(script);

// First eight words from RedBlueCodebook(486).
const codebook = {
  scheme: 'rb_green_sync', slots: 15, total_frames: 16,
  codewords: [
    '100000000011001', '010000000010101', '001000000001101', '101000000010100',
    '011000000011000', '000100000011100', '100100000000101', '010100000001001',
  ],
};

test('final fit distinguishes multi-view observations, unavailable fits and legacy maps', () => {
  assert.equal(describeMapFit({}), '');
  assert.match(describeMapFit({ reproj_err_pct: 0.2 }), /Solver median error 0.2%/);
  const stats = { final_reproj_samples: 45, final_reproj_median_pct: 0, final_reproj_p95_pct: 1.2 };
  assert.match(describeMapFit(stats), /2\+ views.*median 0%.*p95 1.2% of frame height/);
  assert.match(describeMapFit({ ...stats, arc_retry: 'selected' }), /Camera fit improved on second pass/);
  for (const arc_retry of ['failed', 'rejected']) {
    assert.equal(describeMapFit({ ...stats, arc_retry }), describeMapFit(stats));
  }
  assert.match(describeMapFit({ ...stats, pose_rejected_views: [2], outlier_repairs_blocked: 4,
    max_camera_step_deg: 19 }), /Largest camera step 19°.*Skipped views 1.*Positions protected 4/);
  assert.match(describeMapFit({ ...stats, unconfirmed_corrections: 21, narrow_baseline_repairs: 3 }),
    /Unconfirmed readings skipped 21.*Depth repairs 3/);
  assert.equal(describeMapFit({ ...stats, unconfirmed_corrections: 0, narrow_baseline_repairs: 0 }),
    describeMapFit(stats));
  assert.match(describeMapFit({ final_reproj_samples: 0, final_reproj_behind_camera: 3 }),
    /unavailable.*3 projections behind camera/);
});

test('binary decoder recovers only unique completions and keeps one-bit correction separate', () => {
  const decoder = buildDecoder(codebook);
  for (const [index, word] of codebook.codewords.entries()) {
    const bits = Array.from(word, Number);
    assert.deepEqual(decoder.decode(bits), { index, conf: 1 });
    assert.deepEqual(decoder.decode([1 - bits[0], ...bits.slice(1)]), { index, conf: 0.8 });
    assert.equal(decoder.decode([null, null, 1 - bits[2], ...bits.slice(3)]), null);
    assert.equal(decoder.decode([2, ...bits.slice(1)]), null);
    for (const [gaps, conf] of [[1, 0.9], [2, 0.7], [3, 0.55], [4, null]]) {
      const partial = [...Array(gaps).fill(null), ...bits.slice(gaps)];
      assert.deepEqual(decoder.decode(partial), conf ? { index, conf } : null);
    }
  }
  const ambiguous = buildDecoder({ scheme: 'rb_green_sync', slots: 3, codewords: ['100', '101'] });
  assert.equal(ambiguous.decode([1, 0, null]), null);
  const ternary = buildDecoder({ slots: 3, codewords: ['012'] });
  assert.deepEqual(ternary.decode([0, null, 2]), { index: 0, conf: 0.9 });
  assert.equal(ternary.decode([0, null, null]), null);
});

test('multiple missing slots need clear colors, three also need a matching prior track', () => {
  const decoder = buildDecoder(codebook);
  const scores = Array.from(codebook.codewords[0], b => b === '1' ? -2 : 2);
  assert.equal(decodeScores(decoder, Array(15).fill(1), null), null);
  scores[0] = scores[10] = null;
  assert.deepEqual(decodeScores(decoder, scores, null), { index: 0, conf: 0.7 });
  assert.equal(decodeScores(decoder, scores, 1), null);
  scores[11] = -0.1;
  assert.equal(decodeScores(decoder, scores, 0), null);
  scores[11] = null;
  assert.equal(decodeScores(decoder, scores, null), null);
  assert.equal(decodeScores(decoder, scores, 1), null);
  assert.deepEqual(decodeScores(decoder, scores, 0), { index: 0, conf: 0.55 });
});

function spot(data, w, x, y, channel, intensity = 230, sigma = 1.1) {
  for (let py = Math.round(y) - 10; py <= y + 10; py++) {
    for (let px = Math.round(x) - 10; px <= x + 10; px++) {
      const d2 = (px - x) ** 2 + (py - y) ** 2;
      const p = 4 * (py * w + px) + channel;
      data[p] = Math.max(data[p], intensity * Math.exp(-d2 / (2 * sigma * sigma)));
    }
  }
}

test('native peaks retain separate centers and colors for close neighbors in either orientation', () => {
  for (const [w, h] of [[1280, 720], [1080, 1920], [640, 480]]) {
    const data = new Uint8ClampedArray(w * h * 4);
    spot(data, w, 64.3, 86.2, 0);
    spot(data, w, 70.8, 86.2, 2);
    spot(data, w, 125, 80, 1, 110); // dim spill
    const blobs = detectBlobs(data, w, h, 0).sort((a, b) => a.x - b.x);
    assert.equal(blobs.length, 2);
    assert.ok(Math.abs(blobs[0].x - 64.3) < 0.15 && Math.abs(blobs[1].x - 70.8) < 0.15);
    assert.ok(Math.abs(blobs[0].y - 86.2) < 0.15);
    assert.ok(blobs[0].dR > 5 * blobs[0].dB && blobs[1].dB > 5 * blobs[1].dR);
  }
});

test('a broad halo with two peaks and no separating valley yields one point', () => {
  const data = new Uint8ClampedArray(1280 * 720 * 4);
  spot(data, 1280, 70, 80, 2, 230, 5);
  spot(data, 1280, 76, 80, 2, 220, 5);
  assert.equal(detectBlobs(data, 1280, 720, 0).length, 1);
  assert.equal(detectBlobs(data, 1280, 720, 200).length, 0);
});

test('a clipped core is centered on the light', () => {
  const data = new Uint8ClampedArray(1920 * 1080 * 4);
  spot(data, 1920, 160, 80, 0, 540, 4);
  const blobs = detectBlobs(data, 1920, 1080, 0);
  assert.equal(blobs.length, 1);
  assert.ok(Math.hypot(blobs[0].x - 160, blobs[0].y - 80) < 0.2);
});

test('camera readback is bounded, keeps aspect and does not upscale small cameras', () => {
  assert.deepEqual(frameSize(3840, 2160, 1920), { w: 1920, h: 1080 });
  assert.deepEqual(frameSize(2160, 3840, 640), { w: 360, h: 640 });
  assert.deepEqual(frameSize(320, 240, 1920), { w: 320, h: 240 });
  assert.deepEqual(frameSize(1920, 1920, 1920), { w: 1440, h: 1440 });
});

test('a full burst stays in camera coordinates across a resolution change and two missed slots', () => {
  for (const slow of [false, true]) {
    let now = 0, tick, socket, slot;
    const sent = [], widths = [];
    const grab = {
      drawImage() {},
      getImageData(x, y, w, h) {
        widths.push(w);
        if (slow) now += 27;
        const data = new Uint8ClampedArray(w * h * 4);
        for (const [i, word] of codebook.codewords.entries()) {
          const channel = slot === 0 ? 1 : (word[slot - 1] === '1' ? 2 : 0);
          spot(data, w, (i + 1) * w / 10 - 0.5, h / 4 - 0.5, channel);
        }
        return { data };
      },
    };
    const overlay = { clearRect() {}, beginPath() {}, arc() {}, stroke() {} };
    const window = {};
    vm.runInNewContext(fs.readFileSync(script, 'utf8'), {
      window, performance: { now: () => now },
      document: { createElement: () => ({ getContext: () => grab }) },
      requestAnimationFrame(fn) { tick = fn; return 1; },
      cancelAnimationFrame() {},
      WebSocket: class {
        constructor() { socket = this; this.readyState = 1; }
        send(data) { sent.push(JSON.parse(data)); }
        close() {}
      },
    });
    const mapper = window.createLiveVideoMapper({
      video: { srcObject: {}, videoWidth: 1280, videoHeight: 720 },
      liveCanvas: { getContext: () => overlay },
      getTarget: () => ({ id: 'test' }),
      relWsUrl: path => path,
    });
    mapper.start();
    const emit = data => socket.onmessage({ data: JSON.stringify(data) });
    emit({ type: 'started', codebook, razer_count: 8 });
    for (let i = 0; i <= 18; i++) {
      now = 1000 + 185 * i;
      emit({ type: 'slot', burst: Math.floor(i / 16), slot: i % 16 });
      if (i === 0 || i === 18) continue;
      slot = (i - 1) % 16;
      if (slot === 3 || slot === 12) continue;
      now += 40; // A single sample per slot, including camera latency.
      tick();
    }
    mapper.cancel();
    assert.equal(widths[0], 1280);
    assert.equal(widths.at(-1), slow ? 640 : 1280);
    const frame = sent.find(msg => msg.type === 'keyframe');
    assert.equal(frame.aspect, 16 / 9);
    assert.equal(frame.points.length, 8);
    for (const p of frame.points) {
      assert.equal(p.conf, 0.7);
      assert.ok(Math.abs(p.u - ((p.index + 1) / 5 - 1)) < 0.001);
      assert.ok(Math.abs(p.v - 0.75) < 0.001);
    }
  }
});
