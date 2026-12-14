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
function installTransport(failInfo) {
  window.WebSocket = class {
    constructor() { window.socket = this; }
    emit(msg) { this.onmessage({ data: JSON.stringify(msg) }); }
  };
  window.confirm = () => true;
  window.mapRequests = [];
  window.registrations = [];
  window.speechFailure = { available: false, error: 'Initial lookup failed' };
  window.fetch = async (url, options = {}) => {
    const reply = data => ({ ok: true, json: async () => data });
    if (failInfo && url.endsWith('/api/info')) {
      return { ok: false, status: 503, json: async () => ({ error: 'The engine is not running' }) };
    }
    if (url.endsWith('/api/discover')) {
      window.scanRequest = JSON.parse(options.body);
      return reply(window.scanError ? { error: 'Scan failed' } : { devices: [window.device] });
    }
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
      registrations.push(body);
      if (window.rejectRegistration) return reply({ error: 'Device ID already registered' });
      const device = {
        id: body.device_id || 'desk', name: body.name || 'Desk', driver: body.driver, mode: 'off', on: false,
        capabilities: { pixel_count: body.pixel_count || 7, onboard_scenes: false,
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
    if (url.endsWith('/map/replay')) return reply({ error: 'No saved scan' });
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
    device.sku = 'Virtual RGB';
    device.capabilities.pixel_count = 12;
    socket.emit({ type: 'snapshot', devices: [device] });
    await tick();
    check(!strip.hidden && strip.width === 12 && mapRequests.at(-1) === 12, 'Preview after resize');
    check(byId('diagHw').textContent.includes('Virtual RGB') && !byId('diagHw').textContent.includes('Model / SKU'),
          'Redundant virtual model in diagnostics');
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
    check(!byId('scannerCard').hidden && byId('btnScanReplay').hidden && !byId('btnLiveStart').getClientRects().length &&
          byId('btnLiveStart').closest('.scan-hero').hidden, 'Small strips support fixed scans only');
    check(byId('scannerCard').querySelector('.legacy-mapper').open, 'Missing tripod controls');
    delete device.capabilities;
    socket.emit({ type: 'snapshot', devices: [device] });
    check(!byId('btnLiveStart').closest('.scan-hero').hidden &&
          byId('btnLiveStart').getClientRects().length > 0, 'Live scan restored');
    check(!byId('btnScanReplay').hidden, 'Missing scan download');
    await byId('btnScanReplay').onclick();
    check(byId('liveScanStats').textContent === 'No saved scan', 'Missing replay feedback');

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
    check(progress.pct === 77 && progress.label.includes('10/13'), 'Coverage should count actual addresses');
    socket.emit({ type: 'preview_status', reason: 'camera_path', message: 'Jump' });
    check(!progress.ready && progress.phase === 'warning', 'Missing camera warning');
    ack(12);
    check(!progress.ready && progress.label.includes('overlap'), 'Coverage masked camera warning');
    socket.emit({ type: 'preview_3d', map: { stats: { multi_view_leds: 12 } } });
    ack(12);
    check(progress.ready, 'Camera warning persisted after successful preview');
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

async function exerciseDrivers() {
  const byId = id => document.getElementById(id);
  const field = name => byId('driverSetup').elements.namedItem(name);
  const tick = () => new Promise(resolve => setTimeout(resolve, 10));
  function check(value, message) {
    if (!value) throw new Error(message);
  }
  try {
    const panel = {
      name: 'panel', label: 'RGB <b>panel</b>', discoverable: true,
      fields: [{ name: 'device_id', label: 'Device ID', kind: 'string', required: true }],
      options: [
        { name: 'width', label: 'Width', kind: 'integer', minimum: 2, maximum: 8, required: true },
        { name: 'flip', label: 'Flip', kind: 'boolean', required: true },
        { name: 'address', label: 'Address', kind: 'string', required: false },
      ],
    };
    const panelSnapshot = { type: 'snapshot', devices: [], drivers: [panel] };
    socket.emit(panelSnapshot);
    document.querySelector('[data-tab="mapper"]').click();
    await tick();
    const picker = byId('addDriver');
    check(picker.options.length === 1 && picker.value === 'panel', 'Built-in exposed or stale HTTP catalog');
    check(picker.textContent === panel.label && !picker.querySelector('b'), 'Unsafe label');
    check(!byId('txtAddIp') && !byId('txtAddPixels'), 'Unexpected built-in fields');
    field('device_id').value = 'group_reserved';
    field('options.width').value = 9;
    check(!field('device_id').checkValidity() && !field('options.width').checkValidity(), 'Invalid inputs allowed');
    byId('btnAddDevice').click();
    check(!registrations.length, 'Invalid registration sent');
    field('device_id').value = 'wall';
    field('options.width').value = 7;
    field('options.flip').value = 'false';
    byId('txtAddName').value = 'Office';
    socket.emit(panelSnapshot);
    check(field('options.width').value === '7', 'Snapshot discarded pending edits');
    window.rejectRegistration = true;
    byId('btnAddDevice').click();
    await tick();
    check(byId('addDevStatus').textContent.includes('already') && field('device_id').value === 'wall',
          'Failed registration lost inputs');
    window.rejectRegistration = false;
    byId('btnAddDevice').click();
    await tick();
    const request = registrations.at(-1);
    check(request.device_id === 'wall' && request.name === 'Office' && request.driver === 'panel' &&
          request.options.width === 7 && request.options.flip === false && !('address' in request.options),
          'Incorrectly typed driver options');
    check(byId('devSelect').value === 'wall' && !field('device_id').value, 'Device selection after submission');
    check(byId('devSelect').textContent.includes(panel.label) && byId('solidDescription').textContent.includes('7 pixels'),
          'Custom driver label or size missing');
    check(byId('diagHw').textContent.includes(panel.label) && !byId('diagHw').querySelector('b') &&
          !byId('diagHw').textContent.includes('H6870') && byId('diagHw').textContent.includes('Status source'),
          'Custom driver diagnostics');
    check(byId('whiteControls').hidden && byId('scannerCard').hidden && byId('virtualStrip').hidden,
          'Write-only RGB panel offered unsupported controls');
    device.capabilities.kelvin_range = [2435, 6375];
    device.capabilities.status_readback = true;
    device.reachable = false;
    socket.emit({ type: 'device_update', device });
    check(!byId('whiteControls').hidden && byId('rngKelvin').min === '2435' && byId('rngKelvin').max === '6375' &&
          byId('rngKelvin').step === '1' && document.querySelector('[data-k="6500"]').disabled &&
          byId('diagHw').textContent.includes('Unavailable'), 'Device capability change ignored');
    check(!byId('btnDiscover').hidden && byId('btnScanDriver').hidden, 'Single-provider discovery');
    const local = {
      ...panel, name: 'local', label: 'Local', discoverable: false,
      options: [
        { name: 'offset', label: 'Offset', kind: 'integer', required: true, minimum: 0 },
        { name: 'invert', label: 'Invert', kind: 'boolean', required: false },
        { name: 'address', label: 'Address', kind: 'string', required: true },
      ],
    };
    socket.emit({ ...panelSnapshot, devices: [device], drivers: [panel, { ...panel, name: 'strip' }, local] });
    check(!byId('btnScanDriver').hidden, 'Scoped discovery hidden');
    window.scanError = true;
    byId('btnScanDriver').click();
    await tick();
    check(scanRequest.driver === 'panel' && !byId('discoveryError').hidden && byId('devSelect').value === 'wall',
          'Scoped discovery failure changed inventory');
    window.scanError = false;
    byId('btnDiscover').click();
    await tick();
    check(!Object.keys(scanRequest).length && byId('discoveryError').hidden, 'Global discovery retry');
    field('options.width').value = 7;
    picker.value = 'local';
    picker.dispatchEvent(new Event('change'));
    check(byId('btnScanDriver').hidden && !field('options.width'), 'Driver switch kept scan or stale fields');
    field('device_id').value = 'lamp';
    field('options.offset').value = 0;
    field('options.address').value = ' ';
    check(!field('options.address').checkValidity() && field('options.address').title, 'Missing string validation');
    field('options.address').value = 'left';
    byId('btnAddDevice').click();
    await tick();
    const lamp = registrations.at(-1);
    check(lamp.driver === 'local' && lamp.options.offset === 0 && !('invert' in lamp.options) &&
          !('width' in lamp.options), 'Lost zero, sent blank boolean or retained previous driver settings');
    picker.value = 'panel';
    picker.dispatchEvent(new Event('change'));
    check(!byId('btnScanDriver').hidden && !field('options.width').value, 'Switch back to discoverable driver');
    socket.emit({ ...panelSnapshot, drivers: [{ ...panel, name: 'strip', options: null }] });
    field('device_id').value = 'desk';
    field('options').value = '{"pins":';
    byId('btnAddDevice').click();
    check(registrations.length === 3 && byId('addDevStatus').textContent, 'Malformed JSON accepted');
    field('options').value = '[]';
    byId('btnAddDevice').click();
    check(registrations.length === 3 && byId('addDevStatus').textContent.includes('object'), 'JSON array accepted');
    field('options').value = '{"pins":[4]}';
    byId('btnAddDevice').click();
    await tick();
    check(registrations.at(-1).options.pins[0] === 4, 'Nested JSON options lost');
    socket.emit({ ...panelSnapshot, drivers: [] });
    check(!picker.options.length && byId('btnAddDevice').matches(':disabled'), 'Empty catalog had fallback drivers');
    check(!byId('btnDiscover').getClientRects().length && byId('ownerLabel').textContent.includes('No device drivers'),
          'Discovery offered for empty catalog');
    socket.emit({ type: 'snapshot', devices: [] });
    byId('txtAddIp').value = '192.0.2.1';
    byId('btnAddDevice').click();
    await tick();
    check(JSON.stringify(registrations.at(-1)) === '{"ip":"192.0.2.1"}', 'Legacy LAN registration changed');
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

async function exerciseFailedBoot() {
  const text = id => document.getElementById(id).textContent;
  await new Promise(resolve => setTimeout(resolve, 10));
  if (!text('addDevStatus').includes('Loading') ||
      ['ownerLabel', 'strandMgmtList'].some(id => text(id).includes('No device drivers'))) {
    document.body.dataset.result = 'Failed HTTP boot reported an empty catalog';
    return;
  }
  socket.emit({ type: 'snapshot', devices: [], drivers: [] });
  document.body.dataset.result = text('ownerLabel').includes('No device drivers') ? 'pass' : 'Snapshot ignored';
}

const browser = { skip: !chrome && 'Set CHROME_BIN to run the headless browser check' };
test('registration, deletion, reconnect, legacy controls and speech refresh in the Web UI',
     browser, t => runBrowser(t, exerciseControls));
test('driver catalog, typed registration fields, validation and legacy fallback',
     browser, t => runBrowser(t, exerciseDrivers));
test('failed boot waits for the WebSocket driver catalog',
     browser, t => runBrowser(t, exerciseFailedBoot, true));

function runBrowser(t, exercise, failInfo = false) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'h6870-ui-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true, maxRetries: 3 }));
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  fs.cpSync(assets, path.join(dir, 'static'), { recursive: true });
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8')
    .replace('<body>', '<body><script>(' + installTransport + ')(' + failInfo + ')</script>')
    .replace('</body>', '<script>(' + exercise + ')()</script></body>');
  const page = path.join(dir, 'test.html');
  fs.writeFileSync(page, html);
  const dom = execFileSync(chrome, [
    '--headless', '--disable-background-networking', '--no-first-run', '--disable-gpu',
    '--user-data-dir=' + path.join(dir, 'profile'), '--virtual-time-budget=1000',
    '--dump-dom', pathToFileURL(page).href,
  ], { encoding: 'utf8', timeout: 20000, stdio: ['ignore', 'pipe', 'pipe'] });
  assert.equal(dom.match(/<body[^>]*data-result="([^"]+)"/)?.[1], 'pass');
}
