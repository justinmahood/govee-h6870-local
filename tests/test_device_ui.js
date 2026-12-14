'use strict';

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const chrome = process.env.CHROME_BIN || [
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
].find(file => fs.existsSync(file));

// Run the shipped DOM and scripts with deterministic WebSocket vs HTTP ordering.
function installTransport() {
  window.WebSocket = class {
    constructor() { window.socket = this; }
    emit(msg) { this.onmessage({ data: JSON.stringify(msg) }); }
  };
  window.confirm = () => true;
  window.mapRequests = [];
  window.speechFailure = { available: false, error: 'Initial lookup failed' };
  window.fetch = async (url, options = {}) => {
    const reply = data => ({ ok: true, json: async () => data });
    if (url.endsWith('/api/speech/options')) {
      if (window.pendingSpeech) return reply(await window.pendingSpeech);
      return reply(window.speechFailure || {
        available: true,
        media_players: [{ entity_id: 'media_player.a', name: 'A' }, { entity_id: 'media_player.b', name: 'B' }],
        tts_entities: [{ entity_id: 'tts.a', name: 'A' }, { entity_id: 'tts.b', name: 'B' }],
        moods: ['cheerful', 'sleepy', 'santa'],
        prefs: { media_player_entity_id: 'media_player.a', tts_entity_id: 'tts.a',
                 mood: 'santa', use_pre_announce: true },
      });
    }
    if (url.endsWith('/api/devices') && options.method === 'POST') {
      const body = JSON.parse(options.body);
      const device = {
        id: 'desk', name: 'Desk', driver: body.driver, mode: 'off', on: false,
        capabilities: { pixel_count: body.pixel_count, onboard_scenes: false,
                        calibration_pixel_count: 0, kelvin_range: null, status_readback: false },
      };
      window.device = device;
      socket.emit({ type: 'device_update', device });
      return reply({ device, devices: [device] });
    }
    if (options.method === 'DELETE') {
      socket.emit({ type: 'devices_update', devices: [] });
      return reply({ devices: [] });
    }
    if (url.endsWith('/map')) {
      const count = device.capabilities?.pixel_count ?? 250;
      mapRequests.push(count);
      const leds = Array.from({ length: count }, (_, index) => ({ index, x: 0, y: 0, z: index / count }));
      return reply({ led_count: count, leds });
    }
    if (url.endsWith('/frame')) {
      return reply({ id: device.id, pixels: Array(device.capabilities.pixel_count).fill([10, 20, 30]) });
    }
    return reply({});
  };
}

async function exerciseControls() {
  const byId = id => document.getElementById(id);
  const tab = name => document.querySelector('[data-tab="' + name + '"]');
  const tick = () => new Promise(resolve => setTimeout(resolve, 10));
  function check(value, message) {
    if (!value) throw new Error(message);
  }
  try {
    socket.emit({ type: 'snapshot', devices: [] });
    tab('mapper').click();
    byId('addDriver').value = 'virtual';
    byId('addDriver').dispatchEvent(new Event('change'));
    for (const count of [250, 37]) {
      byId('txtAddPixels').value = count;
      byId('btnAddDevice').click();
      await tick();
      check(byId('mapMetaBox').textContent.includes(count + ' LEDs'), 'Missing map for ' + count);
      check(tab('scenes').hidden && byId('scannerCard').hidden && byId('whiteControls').hidden, 'RGB controls');
      if (count === 250) {
        document.querySelector('.sm-del').click();
        await tick();
        check(byId('mapGrid').hidden && !byId('mapMetaBox').textContent, 'Stale deleted map');
      }
    }
    check(mapRequests.join() === '250,37', 'Unexpected map requests ' + mapRequests);
    tab('control').click();
    await tick();
    const strip = byId('virtualStrip');
    check(!strip.hidden && strip.width === 37, 'Initial preview');
    device.capabilities.pixel_count = 12;
    socket.emit({ type: 'snapshot', devices: [device] });
    await tick();
    check(!strip.hidden && strip.width === 12 && mapRequests.at(-1) === 12, 'Preview after resize');
    window.device = { id: 'tree', name: 'Tree', ip: '192.0.2.1', mode: 'off' };
    socket.emit({ type: 'snapshot', devices: [device] });
    check(strip.hidden && !tab('scenes').hidden && !byId('scannerCard').hidden &&
          !byId('whiteControls').hidden && byId('rngKelvin').max === '9000', 'Legacy H6870 controls');
    const mixed = window.calibrationSpans({ strand_count: 3, calibration_counts: [7, 243, 4] }, 254);
    check(mixed.map(s => s.start).join() === '0,7,250' &&
          mixed.map(s => s.end).join() === '7,250,254', 'Mixed calibration boundaries');
    const legacy = window.calibrationSpans({ strand_count: 2 }, 486);
    check(legacy[0].end === 243 && legacy[1].start === 243, 'Legacy scan boundaries');
    const empty = window.calibrationSpans({ strand_count: 2, calibration_counts: [] }, 486);
    check(empty.length === 2 && empty[1].start === 243, 'Missing per-strand counts');
    tab('mapper').click();
    await tick();
    device.capabilities = { pixel_count: 5, calibration_pixel_count: 5 };
    socket.emit({ type: 'snapshot', devices: [device] });
    check(!byId('scannerCard').hidden && !byId('btnLiveStart').getClientRects().length &&
          byId('btnLiveStart').closest('.scan-hero').hidden, 'Small strips support fixed scans only');
    check(byId('scannerCard').querySelector('.legacy-mapper').open, 'Missing tripod controls');
    delete device.capabilities;
    socket.emit({ type: 'snapshot', devices: [device] });
    check(!byId('btnLiveStart').closest('.scan-hero').hidden &&
          byId('btnLiveStart').getClientRects().length > 0, 'Live scan restored');

    const appSocket = window.socket;
    let progress;
    const mapper = window.createLiveVideoMapper({
      video: { srcObject: {} }, liveCanvas: document.createElement('canvas'), relWsUrl: url => url,
      getTarget: () => ({ id: 'strip', name: 'Strip', capabilities: { calibration_pixel_count: 13 } }),
      onProgress: state => { progress = state; },
    });
    mapper.start();
    socket.emit({ type: 'slot', burst: 0, slot: 0 });
    const ack = n => socket.emit({
      type: 'keyframe_ack', keyframes: 3,
      led_views: Object.fromEntries(Array.from({ length: n }, (_, i) => [i, 2])),
    });
    ack(9);
    check(!progress.ready && progress.locked === 9, 'Early ready cue on small strip');
    ack(10);
    check(progress.ready && progress.phase === 'ready', 'Missing ready cue at ten locked LEDs');
    mapper.cancel();
    window.socket = appSocket;
    tab('control').click();
    const speaker = byId('selTalkSpeaker');
    const voice = byId('selTalkTts');
    const refresh = byId('btnTalkRefresh');
    const chime = byId('chkTalkNoChime');
    const mood = () => document.querySelector('#talkMoodChips .selected')?.dataset.mood;
    check(speaker.textContent.includes('unavailable') && voice.textContent.includes('unavailable')
          && byId('btnTalkSpeak').disabled, 'Initial lookup left loading placeholders');
    window.speechFailure = null;
    await refresh.onclick();
    check(!chime.checked && mood() === 'santa', 'Saved speech settings did not load');
    chime.click();
    document.querySelector('#talkMoodChips [data-mood="sleepy"]').click();
    speaker.value = 'media_player.b';
    voice.value = 'tts.b';
    await refresh.onclick();
    check(speaker.value === 'media_player.b' && voice.value === 'tts.b', 'Refresh lost speech selection');
    check(chime.checked && mood() === 'sleepy', 'Refresh lost unsaved mood or chime');
    window.speechFailure = { available: false, error: 'Lookup failed (HTTP 403)' };
    await refresh.onclick();
    check(byId('talkHint').textContent.includes('403') && byId('btnTalkSpeak').disabled, 'Missing lookup error');
    window.speechFailure = null;
    await refresh.onclick();
    check(speaker.value === 'media_player.b' && voice.value === 'tts.b' && !byId('btnTalkSpeak').disabled,
          'Speech selection did not recover');
    check(chime.checked && mood() === 'sleepy', 'Recovery lost speech edits');
    for (const reject of [false, true]) {
      let finish;
      window.pendingSpeech = new Promise((resolve, fail) => {
        finish = () => reject ? fail(new Error('Stale lookup')) : resolve({ available: false });
      });
      const stale = refresh.onclick();
      window.pendingSpeech = null;
      await refresh.onclick();
      finish();
      await stale;
      check(!byId('btnTalkSpeak').disabled && speaker.value === 'media_player.b' && voice.value === 'tts.b',
            'Stale lookup replaced a newer success');
    }
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

test('registration, deletion, reconnect, legacy controls and speech refresh in the Web UI', {
  skip: !chrome && 'Set CHROME_BIN to run the headless browser check',
}, t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'h6870-ui-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true, maxRetries: 3 }));
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  fs.cpSync(assets, path.join(dir, 'static'), { recursive: true });
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8')
    .replace('<body>', '<body><script>(' + installTransport + ')()</script>')
    .replace('</body>', '<script>(' + exerciseControls + ')()</script></body>');
  const page = path.join(dir, 'test.html');
  fs.writeFileSync(page, html);
  const dom = execFileSync(chrome, [
    '--headless', '--disable-background-networking', '--no-first-run', '--disable-gpu',
    '--user-data-dir=' + path.join(dir, 'profile'), '--virtual-time-budget=1000',
    '--dump-dom', pathToFileURL(page).href,
  ], { encoding: 'utf8', timeout: 20000, stdio: ['ignore', 'pipe', 'pipe'] });
  assert.equal(dom.match(/<body[^>]*data-result="([^"]+)"/)?.[1], 'pass');
});
