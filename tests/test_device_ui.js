'use strict';

const assert = require('node:assert/strict');
const { execFile, execFileSync } = require('node:child_process');
const { promisify } = require('node:util');
const execFileAsync = promisify(execFile);
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const chrome = process.env.CHROME_BIN || [
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
].find(file => fs.existsSync(file));

// The first Chrome process on a fresh Linux runner can take over 30 seconds
// to start. Keep the virtual time budget for each page independent of launch.
let coldStart = process.platform === 'linux';
function chromeTimeout() {
  const timeout = coldStart ? 60_000 : 20_000;
  coldStart = false;
  return timeout;
}

// Run the shipped DOM and scripts with deterministic WebSocket vs HTTP ordering.
function installTransport(failInfo) {
  window.asDisplay = d => ({ ...d, kind: 'device', id: 'device:' + d.id, local_id: d.id });
  window.WebSocket = class {
    constructor() { window.socket = this; }
    emit(msg) { this.onmessage({ data: JSON.stringify(msg) }); }
  };
  window.confirm = () => true;
  window.mapRequests = [];
  window.controlPaths = [];
  window.registrations = [];
  window.speechFailure = { available: false, error: 'Initial lookup failed' };
  window.fetch = async (url, options = {}) => {
    const reply = data => ({ ok: true, json: async () => data });
    if (url.endsWith('/map') || url.endsWith('/command')) controlPaths.push(decodeURIComponent(url));
    if (url.endsWith('/command')) window.lastCommand = JSON.parse(options.body);
    if (url.endsWith('/api/displays') && new URLSearchParams(location.search).has('display')) {
      const row = {id: 'mantle', name: 'Mantle', kind: 'cloud', outputs: ['left', 'right'],
        points: [[-1, 0, 0.5], [1, 0, 0.5]]};
      return reply({revision: 'one', preview_effects: ['3D: Spin'], preview_fps: 15,
        devices: [{...row, id: 'device:lamps', device_id: 'lamps', labels: ['Left', 'Right']}],
        displays: [row], items: [{...row, source: 'saved', primary: true}]});
    }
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
      socket.emit({ type: 'live_display_update', display: asDisplay(device) });
      return reply({ device, devices: [device] });
    }
    if (options.method === 'DELETE') {
      socket.emit({ type: 'live_displays_update', scope: 'device', live_displays: [] });
      return reply({ devices: [] });
    }
    if (url.endsWith('/map') && window.editMap) return reply(structuredClone(window.editMap));
    if (url.endsWith('/layout') && options.method === 'PUT') {
      const body = JSON.parse(options.body);
      window.layoutWrite = { url, ...body };
      if (window.layoutFailure) return reply({ error: 'Stale positions' });
      const points = body.points || [[0, 0, 0.5], [0, 0, 0.5]];
      window.editMap = { ...window.editMap, source: body.points ? 'engine' : 'driver',
        leds: points.map(([x, y, z], index) => ({ index, x, y, z })),
        placement: { ...window.editMap.placement, revision: body.revision + 'a' } };
      const saved = structuredClone(window.editMap);
      if (window.layoutDelay) await window.layoutDelay;
      return reply(saved);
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
    socket.emit({ type: 'snapshot', live_displays: [] });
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
    socket.emit({ type: 'snapshot', live_displays: [asDisplay(device)] });
    await tick();
    check(!strip.hidden && strip.width === 12 && mapRequests.at(-1) === 12, 'Preview after resize');
    check(byId('diagHw').textContent.includes('Virtual RGB') && !byId('diagHw').textContent.includes('Model / SKU'),
          'Redundant virtual model in diagnostics');
    window.device = { id: 'tree', name: 'Tree', ip: '192.0.2.1', mode: 'off' };
    socket.emit({ type: 'snapshot', live_displays: [asDisplay(device)] });
    check(!byId('devSelect').value && strip.hidden, 'A replacement inventory silently retargeted the controls');
    byId('devSelect').value = device.id;
    byId('devSelect').dispatchEvent(new Event('change'));
    check(strip.hidden && !tab('scenes').hidden && !byId('scannerCard').hidden &&
          !byId('whiteControls').hidden && byId('rngKelvin').max === '9000', 'Legacy H6870 controls');
    const mapped = {
      id: 'display:shelf', local_id: 'shelf', kind: 'assembly', name: 'Shelf',
      arrangement: 'mapped', led_count: 6, on: true, brightness: 64, mode: 'color',
      light_state: {}, member_ids: ['tree'], member_names: ['Tree'],
      capabilities: { pixel_count: 6, calibration_pixel_count: 0, onboard_scenes: false, kelvin_range: null },
    };
    socket.emit({ type: 'snapshot', live_displays: [asDisplay(device), mapped] });
    byId('devSelect').value = mapped.id;
    byId('devSelect').dispatchEvent(new Event('change'));
    check(byId('powerLabel').textContent === 'ON' && byId('lblBri').textContent === '64%',
          'Empty light_state overwrote assembly power or brightness');
    check(byId('diagHw').textContent.includes('Saved Output Map') && byId('pillMapText').textContent.includes('Output Map'),
          'Missing friendly label for mapped display arrangement');
    socket.emit({ type: 'live_display_update', display: { ...mapped, light_state: { on: false, brightness: 25 } } });
    check(byId('powerLabel').textContent === 'OFF' && byId('lblBri').textContent === '25%',
          'Populated light_state did not update assembly controls');
    socket.emit({ type: 'snapshot', live_displays: [asDisplay(device)] });
    byId('devSelect').value = device.id;
    byId('devSelect').dispatchEvent(new Event('change'));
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
    socket.emit({ type: 'snapshot', live_displays: [asDisplay(device)] });
    check(!byId('scannerCard').hidden && byId('btnScanReplay').hidden && !byId('btnLiveStart').getClientRects().length &&
          byId('btnLiveStart').closest('.scan-hero').hidden, 'Small strips support fixed scans only');
    check(byId('scannerCard').querySelector('.legacy-mapper').open, 'Missing tripod controls');
    delete device.capabilities;
    socket.emit({ type: 'snapshot', live_displays: [asDisplay(device)] });
    check(!byId('btnLiveStart').closest('.scan-hero').hidden &&
          byId('btnLiveStart').getClientRects().length > 0, 'Live scan restored');
    check(!byId('btnScanReplay').hidden, 'Missing scan download');
    await byId('btnScanReplay').onclick();
    check(byId('liveScanStats').textContent === 'No saved scan', 'Missing replay feedback');

    const appSocket = window.socket;
    let progress;
    const mapper = window.createLiveVideoMapper({
      video: { srcObject: {} }, liveCanvas: document.createElement('canvas'), relWsUrl: url => url,
      getTarget: () => ({ id: 'strip', display_id: 'device:strip', name: 'Strip', capabilities: { calibration_pixel_count: 13 } }),
      onProgress: state => { progress = state; },
    });
    mapper.start();
    let start;
    socket.send = data => { start = JSON.parse(data); };
    socket.onopen();
    check(start.display_id === 'device:strip' && !('group_id' in start) && !('device_id' in start),
          'Mapper did not use the live display ID');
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
    const panelSnapshot = { type: 'snapshot', live_displays: [], drivers: [panel] };
    socket.emit(panelSnapshot);
    document.querySelector('[data-tab="mapper"]').click();
    await tick();
    const picker = byId('addDriver');
    check(picker.options.length === 1 && picker.value === 'panel', 'Built-in exposed or stale HTTP catalog');
    check(picker.textContent === panel.label && !picker.querySelector('b'), 'Unsafe label');
    check(!byId('txtAddIp') && !byId('txtAddPixels'), 'Unexpected built-in fields');
    field('device_id').value = '_invalid';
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
    device.display_type = 'area';
    socket.emit({ type: 'live_display_update', display: asDisplay(device) });
    check(byId('pillMapText').textContent === 'Spatial area' && !document.querySelector('.sm-turns') &&
          !document.querySelector('.sm-topdown'), 'Room layout offered cone controls');
    device.capabilities.kelvin_range = [2435, 6375];
    device.capabilities.status_readback = true;
    device.reachable = false;
    socket.emit({ type: 'live_display_update', display: asDisplay(device) });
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
    socket.emit({ ...panelSnapshot, live_displays: [asDisplay(device)], drivers: [panel, { ...panel, name: 'strip' }, local] });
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
    socket.emit({ type: 'snapshot', live_displays: [] });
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
  socket.emit({ type: 'snapshot', live_displays: [], drivers: [] });
  document.body.dataset.result = text('ownerLabel').includes('No device drivers') ? 'pass' : 'Snapshot ignored';
}

async function exercisePlacement() {
  const el = name => document.getElementById('position' + name);
  const tick = () => new Promise(resolve => setTimeout(resolve, 10));
  const input = (name, value) => {
    el(name).value = value;
    el(name).dispatchEvent(new Event('input'));
  };
  function check(value, message) {
    if (!value) throw new Error(message);
  }
  try {
    window.device = { id: 'room', name: 'Music area', display_type: 'area', driver: 'hue_area',
      mode: 'off', on: false, layout_revision: 'a',
      capabilities: { pixel_count: 2, calibration_pixel_count: 0, onboard_scenes: false,
                      status_readback: false, kelvin_range: null } };
    window.editMap = { device_id: 'room', display_type: 'area', source: 'driver', led_count: 2,
      leds: [0, 1].map(index => ({ x: 0, y: 0, z: 0.5, index })),
      placement: { labels: ['Lamp <b>X</b>', 'Lamp 2'], revision: 'a', stale: false } };
    socket.emit({ type: 'snapshot', live_displays: [asDisplay(device)] });
    document.querySelector('[data-tab="mapper"]').click();
    await tick();
    check(!el('Editor').hidden && el('Light').options.length === 2, 'No light picker');
    check(!el('Light').querySelector('b') && el('Light').textContent.includes('<b>'), 'Unsafe name');
    check(el('Status').textContent.includes('shares') && el('Save').disabled, 'No overlap hint');
    el('Next').click();
    input('X', '');
    check(el('Next').disabled && el('Save').disabled, 'Empty X allowed');
    input('X', 1.2);
    check(el('Save').disabled, 'Invalid X allowed');
    input('X', -0.25);
    input('Height', 0.8);
    check(el('Z').value === '0.8' && !el('Save').disabled && !window.layoutWrite, 'Edits not staged');
    el('Undo').click();
    check(el('X').value === '0' && el('Save').disabled, 'Discard failed');
    const floor = el('Floor'), rect = floor.getBoundingClientRect();
    floor.setPointerCapture = () => {};
    floor.dispatchEvent(new PointerEvent('pointerdown', { pointerId: 42, isPrimary: true,
      clientX: rect.left + rect.width / 4, clientY: rect.top + rect.height / 4 }));
    check(el('X').value === '-0.5' && el('Y').value === '-0.5', 'Incorrect top view axes');
    input('Height', 0.8);
    el('Light').selectedIndex = 0;
    el('Light').dispatchEvent(new Event('change'));
    check(el('X').value === '0', 'Overlapping outputs moved together');
    socket.emit({ type: 'live_display_update', display: asDisplay(device) });
    document.querySelector('[data-tab="mapper"]').click();
    await tick();
    el('Next').click();
    check(el('X').value === '-0.5', 'Refresh dropped draft');
    window.layoutFailure = true;
    el('Save').click();
    await tick();
    check(el('Status').textContent.includes('Stale') && !el('Save').disabled, 'Error dropped draft');
    window.layoutFailure = false;
    el('Save').click();
    await tick();
    check(layoutWrite.url.endsWith('/api/devices/room/layout') && layoutWrite.revision === 'a' &&
          JSON.stringify(layoutWrite.points) === '[[0,0,0.5],[-0.5,-0.5,0.8]]', 'Wrong layout payload');
    check(document.getElementById('mapSourceBadge').textContent === 'Engine layout', 'Source not updated');
    el('Reset').click();
    await tick();
    check(layoutWrite.points === null && layoutWrite.revision === 'aa' && el('X').value === '0',
          'Reset did not restore positions');
    input('Y', 1);
    editMap.placement.revision = device.layout_revision = 'other';
    socket.emit({ type: 'live_display_update', display: asDisplay(device) });
    await tick();
    check(el('Status').textContent.includes('elsewhere') && el('Save').disabled, 'Overwrite allowed');
    el('Undo').click();
    await tick();
    check(el('Y').value === '0' && !el('Y').disabled, 'Reload did not replace stale draft');
    editMap.placement.stale = true;
    editMap.placement.revision = device.layout_revision = 'incompatible';
    socket.emit({ type: 'live_display_update', display: asDisplay(device) });
    await tick();
    check(el('X').disabled && !el('Reset').disabled, 'Incompatible layout can be overwritten');
    editMap.placement.stale = false;
    el('Reset').click();
    await tick();
    floor.querySelector('[data-index="0"]').dispatchEvent(new PointerEvent('pointerdown',
      { bubbles: true, pointerId: 43, isPrimary: true }));
    check(el('Light').selectedIndex === 0 && el('Save').disabled, 'Selecting a dot moved it');
    input('X', 0.5);
    let finish;
    window.layoutDelay = new Promise(resolve => { finish = resolve; });
    el('Save').click();
    check(el('Save').disabled && el('Y').disabled, 'Pending save can be edited');
    device.layout_revision = editMap.placement.revision;
    socket.emit({ type: 'live_display_update', display: asDisplay(device) });
    await tick();
    check(el('Y').disabled, 'Socket update unlocked a pending save');
    finish();
    await tick();
    check(el('X').value === '0.5' && !el('Y').disabled, 'Socket race lost saved layout');
    input('X', -0.6);
    window.layoutDelay = new Promise(resolve => { finish = resolve; });
    el('Save').click();
    socket.emit({ type: 'snapshot', live_displays: [] });
    finish();
    await tick();
    check(el('Editor').hidden, 'Late response reopened a removed device');
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

async function exerciseDisplays() {
  const el = name => document.getElementById('display' + name);
  const tick = () => new Promise(resolve => setTimeout(resolve, 10));
  const boxes = () => el('Outputs').querySelectorAll('input');
  function check(value, message) {
    if (!value) throw new Error(message);
  }
  function change(name, value, event = 'change') {
    el(name).value = value;
    el(name).dispatchEvent(new Event(event));
  }
  try {
    const fetch = window.fetch;
    const catalog = { revision: 'one', preview_effects: ['3D: Spin'], preview_fps: 15,
      devices: [
        { id: 'device:area', device_id: 'area', name: 'Area', kind: 'cloud', outputs: ['lamp', 'shelf'],
          labels: ['Desk <b>Lamp</b>', 'Shelf'], points: [[0, 0, 0.5], [0, 0, 0.5]] },
        { id: 'device:tree', device_id: 'tree', name: 'Tree', kind: 'cloud', outputs: ['led'],
          labels: ['LED 1'], points: [[1, 0, 0]] },
      ],
      displays: [{ id: 'display:all', assembly: {device_ids: ['area','tree']}, name: 'Joint scan', outputs: ['lamp', 'shelf', 'led'],
                 points: [[0, 0, 0], [0, 0, 0.5], [0, -1.08, 1]] }] };
    let written, writeUrl, writeMethod, preview, playbackRequest, reject = true, rejectStatus = 400, delay = null, failGet = false, gets = 0;
    window.fetch = async (url, options = {}) => {
      if (url.includes('/api/spaces') || url.includes('/api/playback') ||
          url.endsWith('/api/displays/display%3Asaved/preview')) {
        const reply = data => ({ ok: true, json: async () => data });
        if (url.endsWith('/playback')) {
          if (options.method === 'POST') playbackRequest = options.body;
          return reply({ state: 'idle' });
        }
        if (url.endsWith('/preview')) return reply({ points: [[1, 0, 0], [0, 0, 0]], members: [
          { id: 'display:saved', start: 0, count: 2, position: [0, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] },
        ] });
        return reply({ spaces: [], displays: [{ id: 'display:saved', name: 'Desk and tree', count: 2, conflicts: [] }],
          revision: 'fresh', display_revision: 'onex', preview_effects: ['Wave', '3D: Spin'] });
      }
      if (url.includes('/preview?')) {
        preview = url;
        return { ok: true, arrayBuffer: async () => new ArrayBuffer(360) };
      }
      if (!url.includes('/api/displays')) return fetch(url, options);
      if (options.body) {
        writeUrl = url;
        writeMethod = options.method;
        written = JSON.parse(options.body);
        if (delay) {
          const wait = delay;
          delay = null;
          await wait;
        }
        if (reject) return { ok: false, status: rejectStatus, json: async () => ({ error: 'Cannot save' }) };
        catalog.revision += 'x';
        catalog.display_id = 'display:saved';
        catalog.displays = catalog.displays.filter(d => d.assembly);
        if (options.method !== 'DELETE') catalog.displays.push({ ...written, id: 'display:saved', missing: [] });
      } else {
        gets++;
        if (failGet) return { ok: false, status: 500, json: async () => ({ error: 'Read failed' }) };
      }
      catalog.items = [...catalog.devices, ...catalog.displays].map(d => ({
        id: d.id, name: d.name, source: d.device_id ? 'device' : d.id === 'display:saved' ? 'saved' : 'assembly',
        primary: !d.device_id, count: d.points.length, missing: 0,
      }));
      return { ok: true, json: async () => structuredClone(catalog) };
    };
    socket.emit({ type: 'snapshot', live_displays: [] });
    document.querySelector('[data-tab="displays"]').click();
    await tick();
    check(!el('All').disabled && boxes().length === 2 && !el('Outputs').querySelector('b'), 'Unsafe or empty source');
    change('Name', 'Desk and tree', 'input');
    boxes()[1].click();
    change('Source', 'device:tree');
    el('All').click();
    change('Kind', 'point');
    check(el('Save').disabled && el('Sample').options.length === 2, 'Invalid point allowed');
    change('Kind', 'strip');
    el('Earlier').click();
    change('Y', '', 'input');
    check(el('Save').disabled, 'Incomplete coordinates');
    change('Y', '-1.08', 'input');
    el('Save').click();
    await tick();
    check(el('Status').textContent.includes('Cannot save') && !el('Save').disabled, 'Failed save dropped edits');
    check(written.outputs.join() === 'led,shelf' && written.points[0][1] === -1.08, 'Wrong order or points');
    reject = false;
    let finishSave;
    delay = new Promise(resolve => { finishSave = resolve; });
    const getsBeforeSave = gets;
    el('Save').click();
    socket.emit({ type: 'displays_update', revision: 'concurrent' });
    finishSave();
    await tick();
    check(gets === getsBeforeSave + 1, 'Update during busy save was dropped');
    check(el('Library').value === 'display:saved' && !el('Play').disabled, 'Missing saved preview');
    el('Play').click();
    await tick();
    check(preview.includes('/api/displays/display%3Asaved/preview?') && preview.includes('revision=onex') &&
          el('Play').textContent.includes('Stop'), 'Wrong preview target');
    check(!el('Playback').hidden, 'Saved display has no playback shortcut');
    el('Playback').click();
    await tick();
    check(document.querySelector('#tab-spaces.active') && document.getElementById('spaceTarget').value === 'display:saved' &&
          document.getElementById('spaceEffect').value === '3D: Spin' && !playbackRequest,
          'Opening playback lost the display or effect, or turned on lights');
    document.querySelector('[data-tab="displays"]').click();
    await tick();
    const getsBeforeDeviceUpdate = gets;
    socket.emit({ type: 'live_displays_update', scope: 'device', live_displays: [] });
    await tick();
    check(gets === getsBeforeDeviceUpdate + 1, 'Device inventory change did not refresh displays');
    change('Name', 'Conflict edit', 'input');
    reject = true;
    rejectStatus = 409;
    el('Save').click();
    await tick();
    check(writeMethod === 'PUT' && writeUrl.endsWith('/api/displays/display%3Asaved'),
          'PUT did not URL-encode display ID');
    check(el('Save').disabled && !el('Discard').disabled && el('Status').textContent.includes('Cannot save'),
          '409 response did not mark displays stale');
    failGet = true;
    change('Library', '');
    await tick();
    check(el('Library').value === 'display:saved' && el('Status').textContent.includes('Read failed'),
          'Failed GET while stale corrupted current selection');
    failGet = false;
    el('Discard').click();
    await tick();
    check(el('Library').value === 'display:saved' && el('Name').value === 'Desk and tree', 'Discard after 409 did not reload');
    reject = false;
    el('New').click();
    change('Source', 'display:all');
    check(boxes()[2].disabled && boxes()[1].disabled && !boxes()[0].disabled, 'Assigned lights available');
    el('All').click();
    check(el('Sample').options.length === 1 && el('Z').value === '0', 'Assembly coordinates ignored');
    socket.emit({ type: 'displays_update', revision: 'changed' });
    check(el('Status').textContent.includes('elsewhere') && el('Save').disabled, 'Concurrent edit ignored');
    el('Discard').click();
    await tick();
    change('Library', 'display:saved');
    el('Delete').click();
    await tick();
    check(writeMethod === 'DELETE' && writeUrl.endsWith('/api/displays/display%3Asaved'),
          'DELETE did not URL-encode display ID');
    check(written.revision === 'onex' && catalog.displays.length === 1 && !!catalog.displays[0].assembly && el('Delete').hidden, 'Delete failed');
    document.body.dataset.result = 'pass';
  } catch (err) {
    document.body.dataset.result = String(err);
  }
}

async function exerciseSpaces() {
  const el = key => document.getElementById('space' + key);
  const tick = () => new Promise(resolve => setTimeout(resolve, 12));
  const boxes = () => el('Members').querySelectorAll('input');
  const input = (key, value) => {
    el(key).value = value;
    el(key).dispatchEvent(new Event('input'));
  };
  function check(value, message) {
    if (!value) throw new Error(message);
  }
  try {
    const fetch = window.fetch;
    const catalog = { revision: 'one', display_revision: 'base', preview_effects: ['Wave'], wave_effect: 'Wave', preview_fps: 15,
      music_effects: ['Bass Pulse', '3D Spectrum', 'Album Pulse'], pulse_effect: 'Bass Pulse',
      stream_presets: [{id: 'preset:candy', name: 'Candy Cane Vortex'}],
      input_providers: [{id: 'sendspin', label: 'Sendspin', signal: 'audio', available: true},
                        {id: 'second', label: 'Desk audio', signal: 'audio', available: true}],
      spaces: [], displays: [
        { id: 'display:tree', name: 'Tree <b>outside</b>', primary: true, complete: false, count: 2, conflicts: ['device:a'] },
        { id: 'display:lamp', name: 'Yard lamp', primary: true, complete: true, count: 1, conflicts: [] },
        { id: 'device:a', source: 'device', device_ids: ['a'], primary: false, automatic: true,
          name: 'Strand', count: 2, conflicts: ['display:tree'] },
      ] };
    let written, played, unblock, delay, playbackFailure = null;
    let live = { state: 'idle' }, started, stopped;
    window.fetch = async (url, options = {}) => {
      const directMatch = url.match(/\/api\/displays\/([^/]+)\//);
      const direct = !!directMatch;
      const directId = direct && decodeURIComponent(directMatch[1]);
      if (!direct && !url.includes('/api/spaces') && !url.endsWith('/api/playback')) return fetch(url, options);
      const body = options.body && JSON.parse(options.body);
      const reply = data => ({ ok: true, json: async () => structuredClone(data) });
      if (direct) {
        check(catalog.displays.some(d => d.id === directId), 'Unknown display target ' + directId);
        check(body.revision === catalog.display_revision && !body.display_ids && !body.placements,
              'Display used space settings');
        if (url.endsWith('/preview') && !body.effect) return reply({ points: [[0, 0, 1]],
          outputs: [{ device_id: directId.slice('display:'.length), selected: 1, total: 1 }],
          members: [{ id: directId, start: 0, count: 1, position: [0, 0, 1], rotation: [0, 0, 0], scale: [1, 1, 1] }] });
      }
      if (url.endsWith('/playback')) {
        if (options.method === 'POST') {
          if (playbackFailure) {
            const failure = playbackFailure;
            playbackFailure = null;
            return {
              ok: false, status: failure.status,
              json: async () => {
                if (failure.nonJson) throw new SyntaxError("Unexpected token '<'");
                return { error: failure.error };
              },
            };
          }
          started = body;
          live = { ...body, display_ids: direct ? ['display:lamp'] : body.display_ids,
            session_id: 'session-1', state: body.inputs?.audio ? 'waiting' : 'playing',
            input_guard: 'guard', audio_requirement: body.inputs?.audio ? 'required' : 'none' };
        } else if (options.method === 'PATCH') {
          check(body.session_id === live.session_id && body.if_control === live.input_guard, 'Wrong input guard');
          live.inputs = body.inputs;
        } else if (options.method === 'DELETE') {
          stopped = body;
          live = { state: 'stopped' };
        }
        return reply(live);
      }
      if (url.endsWith('/preview')) {
        if (body.effect) {
          played = body;
          return { ok: true, arrayBuffer: async () => new ArrayBuffer(540) };
        }
        if (delay) await delay;
        return reply({ points: [[0, 0, 0], [0, 0, 1], [1, 0, 0]],
          outputs: [{ device_id: 'a', selected: body.display_ids.length + 1, total: 3 }],
          members: body.display_ids.map((id, i) => ({
            id, start: i * 2, count: 2 - i, position: [i, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1],
            ...body.placements[id],
          })) });
      }
      if (body) {
        written = body;
        catalog.revision += 'x';
        catalog.space_id = 'saved';
        catalog.spaces = options.method === 'DELETE' ? [] : [{ ...body, id: 'saved', issue: null }];
        socket.emit({ type: 'spaces_update', revision: catalog.revision });
      }
      return reply(catalog);
    };
    socket.emit({ type: 'snapshot', live_displays: [] });
    document.querySelector('[data-tab="spaces"]').click();
    await tick();
    check(el('Library').value === 'display:lamp' && el('Placement').hidden,
          'Expected a complete display without space editing');
    check(el('Library').querySelector('optgroup[label="More displays"] option').value === 'device:a' &&
          !el('Library').querySelector('b'), 'Unsafe or duplicate display list');
    check(!started && !written && !el('Start').disabled, 'Browsing started playback or failed to load');
    const treeSession = { session_id: 'tree-live', target_id: 'display:tree', display_ids: ['display:tree'],
      device_ids: ['a'], state: 'playing', effect: 'Wave' };
    const lampSession = { session_id: 'lamp-live', target_id: 'display:lamp', display_ids: ['display:lamp'],
      device_ids: ['lamp'], state: 'playing', effect: 'Wave' };
    live = { ...treeSession, sessions: [treeSession] };
    socket.emit({ type: 'space_playback_update' });
    await tick();
    check(!el('Start').hidden && !el('Start').disabled && el('Stop').hidden &&
      el('Sessions').textContent.includes('Tree <b>outside</b>') && !el('Sessions').querySelector('b'),
      'Unrelated session blocked the selected lamp or used unsafe markup');
    live = { ...treeSession, sessions: [lampSession, treeSession] };
    socket.emit({ type: 'space_playback_update' });
    await tick();
    check(el('Start').hidden && el('Stop').dataset.session === 'lamp-live' &&
      el('Sessions').children.length === 1, 'Wrong selected session');
    el('Sessions').querySelector('button').click();
    await tick();
    check(stopped.session_id === 'tree-live', 'Other session Stop used the selected display');
    stopped = undefined;
    el('Music').click();
    el('Start').click();
    await tick();
    check(started?.inputs?.audio === 'sendspin' && !started.display_ids && started.revision === 'base' &&
          !el('Stop').hidden, 'Direct display sync failed');
    check(!el('Input').disabled && el('Input').options.length === 2, 'Audio inputs missing');
    el('Input').value = 'second';
    el('Input').dispatchEvent(new Event('change'));
    await tick();
    check(live.inputs.audio === 'second' && el('Live').textContent.includes('Desk audio'),
      'Changing input must retain the session and update the provider label');
    el('Input').value = 'sendspin';
    el('Input').dispatchEvent(new Event('change'));
    await tick();
    el('Stop').click();
    await tick();
    check(stopped.session_id === 'session-1', 'Stop did not release direct display');
    started = stopped = undefined;
    el('Effects').click();
    el('Effect').value = 'preset:candy';
    el('Effect').dispatchEvent(new Event('change'));
    check(!el('InputRow').hidden && el('Input').value === '',
      'A preset must not inherit the audio feed of the previous music effect');
    el('Effect').value = 'Wave';
    el('Effect').dispatchEvent(new Event('change'));
    check(el('InputRow').hidden, 'Wave does not take an audio input');
    boxes()[0].click();
    await tick();
    check(!el('Placement').hidden && el('Library').value === '', 'Did not expand into a draft');
    el('Discard').click();
    await tick();
    check(el('Library').value === 'display:lamp' && el('Placement').hidden, 'Discard lost initial display');
    el('New').click();
    check(boxes().length === 3 && !el('Members').querySelector('b'), 'Unsafe or empty display list');
    boxes()[0].click();
    check(boxes()[2].disabled && el('Play').disabled, 'Overlapping or pending selection allowed');
    await tick();
    check(!el('Play').disabled && el('Start').disabled && !el('Partial').hidden, 'Single display coverage ignored');
    check(el('Warning').textContent.includes('1 other light on Strand'), 'Missing unselected light warning');
    el('Blackout').click();
    check(!el('Start').disabled, 'Explicit consent did not enable partial playback');
    delay = new Promise(resolve => { unblock = resolve; });
    boxes()[1].click();
    boxes()[1].click();
    unblock();
    delay = null;
    await tick();
    check(el('Target').options.length === 1 && el('Start').disabled && !el('Blackout').checked,
          'Stale preview or previous consent became active');
    boxes()[1].click();
    await tick();
    input('Speed', '0');
    check(el('Play').disabled && el('Start').disabled, 'Invalid speed allowed');
    input('Speed', '2.5');
    el('Music').click();
    check(!el('Source').hidden && el('Speed').value === '3' && el('Origin').value === 'display:tree', 'Wrong pulse defaults');
    el('Origin').value = 'display:lamp';
    el('Origin').dispatchEvent(new Event('change'));
    input('Speed', '4');
    el('Play').click();
    await tick();
    check(!started && !played.inputs && played.origin_id === 'display:lamp' && played.speed_mps === 4,
          'Test beat reserved audio or lost pulse configuration');
    el('Start').click();
    await tick();
    check(started.inputs?.audio === 'sendspin' && started.effect === 'Bass Pulse' && started.origin_id === 'display:lamp' &&
          started.speed_mps === 4 && !el('Stop').hidden && el('Live').textContent.includes('Waiting for Sendspin'),
          'Cannot arm and stop music while waiting');
    for (const state of ['playing', 'pausing', 'waiting']) {
      live.state = state;
      socket.emit({ type: 'space_playback_update' });
      await tick();
      check(!el('Stop').hidden && el('Start').hidden && el('Live').textContent.includes('Bass Pulse'),
            'Lost session across a music transition');
    }
    el('Stop').click();
    await tick();
    check(stopped.session_id === 'session-1', 'Stopped wrong music session');
    started = stopped = null;
    el('Effect').value = '3D Spectrum';
    el('Effect').dispatchEvent(new Event('change'));
    check(el('SpeedLabel').hidden && el('Source').hidden, 'Non-pulse music shows pulse controls');
    el('Play').click();
    await tick();
    check(!('speed_mps' in played) && !('origin_id' in played), 'Unexpected spectrum settings');
    el('Effects').click();
    check(el('Speed').value === '2.5', 'Pulse speed replaced wave speed');
    el('Play').click();
    await tick();
    check(!written && !started && played.effect === 'Wave' && played.speed_mps === 2.5 &&
          played.display_ids.join() === 'display:tree,display:lamp', 'Preview affected live lights or lost settings');
    check(el('Save').disabled && el('Play').textContent.includes('Stop'), 'Preview needs no saved name');
    el('Start').click();
    await tick();
    check(JSON.stringify(started) === JSON.stringify(played) && !el('Stop').hidden, 'Live settings differ from preview');
    check(el('Live').textContent.includes('Tree <b>outside</b>') && !el('Live').querySelector('b'), 'Unsafe live name');
    document.querySelector('[data-tab="control"]').click();
    live.session_id = 'replacement';
    document.querySelector('[data-tab="spaces"]').click();
    await tick();
    check(!stopped && !el('Stop').disabled && !el('Stop').hidden, 'Session lost on tab change');
    boxes()[1].click();
    await tick();
    el('Stop').click();
    await tick();
    check(stopped.session_id === 'replacement' && el('Stop').hidden, 'Stop targeted draft or old session');
    el('Blackout').click();
    el('Start').click();
    await tick();
    check(started.blackout_unselected && started.display_ids.length === 1, 'Partial output consent missing');
    live = { state: 'failed', error: 'Control changed on Strand' };
    socket.emit({ type: 'space_playback_update' });
    await tick();
    check(el('Live').textContent === live.error && el('Start').disabled, 'Missed takeover or retained consent');
    boxes()[1].click();
    await tick();
    playbackFailure = { status: 502, nonJson: true };
    el('Start').click();
    await tick();
    check(el('Live').textContent.includes('HTTP 502') && !el('Live').textContent.includes('SyntaxError'),
          'Non-JSON 502 error leaked SyntaxError or lost HTTP status');
    live = { state: 'playing', session_id: 'other-tab', effect: 'Wave', display_ids: ['display:tree', 'display:lamp'] };
    playbackFailure = { status: 409, error: 'Stop the current playback first' };
    el('Start').click();
    await tick();
    check(el('Live').textContent.includes('Stop the current playback first') && !el('Stop').hidden,
          '409 playback conflict banner missing');
    live = { state: 'stopped', session_id: 'other-tab' };
    socket.emit({ type: 'space_playback_update' });
    await tick();
    check(el('Live').hidden && !el('Live').textContent, 'Stale 409 conflict banner lingered after stop');
    el('Top').click();
    check(el('Top').getAttribute('aria-pressed') === 'true', 'No top view');
    input('Name', 'Front yard');
    input('SX', '0');
    check(el('Save').disabled && el('Play').disabled, 'Invalid scale accepted');
    input('SX', '0.75');
    input('X', '-2.5');
    input('RZ', '90');
    await new Promise(resolve => setTimeout(resolve, 170));
    el('Save').click();
    await tick();
    check(written.placements['display:tree'].position[0] === -2.5 && written.placements['display:tree'].rotation[2] === 90 &&
          written.placements['display:tree'].scale[0] === 0.75, 'Incorrect transform');
    check(el('Library').value === 'saved' && !el('Play').disabled, 'Save event invalidated own edit');
    // Saved mirror_depth survives transform edits and clears on Reset.
    catalog.spaces[0].placements['display:tree'].mirror_depth = true;
    el('Reload').click();
    await tick();
    input('X', '-1.5');
    await new Promise(resolve => setTimeout(resolve, 170));
    el('Save').click();
    await tick();
    check(written.placements['display:tree'].position[0] === -1.5 && written.placements['display:tree'].mirror_depth === true,
          'Transform edit dropped mirror_depth');
    el('Reset').click();
    await tick();
    check(el('X').value === '0', 'Position did not reset');
    input('X', '-2.5');
    await new Promise(resolve => setTimeout(resolve, 170));
    el('Save').click();
    await tick();
    check(written.placements['display:tree'].position[0] === -2.5 && !written.placements['display:tree'].mirror_depth,
          'Reset did not clear mirror_depth');
    el('Reset').click();
    await tick();
    check(el('X').value === '0', 'Position did not reset');
    socket.emit({ type: 'displays_update', revision: 'new' });
    check(el('Status').textContent.includes('elsewhere') && el('Save').disabled, 'Display edit did not invalidate draft');
    el('Discard').click();
    await tick();
    check(el('X').value === '-2.5', 'Discard lost saved position');
    el('Delete').click();
    await tick();
    check(catalog.spaces.length === 0 && written.revision === 'onexxx' && boxes().length === 3, 'Delete affected displays');
    catalog.input_providers = [];
    el('Reload').click();
    await tick();
    boxes()[0].click();
    boxes()[1].click();
    await tick();
    el('Music').click();
    check(el('Start').disabled && !el('Play').disabled && el('MusicNote').textContent.includes('Enable an audio input'),
          'A disabled bridge should only support the test beat');
    // Deleting an open direct display falls back cleanly on reload and tab switch.
    el('Library').value = 'display:lamp';
    el('Library').dispatchEvent(new Event('change'));
    await tick();
    check(el('Library').value === 'display:lamp' && !el('Play').disabled, 'Could not reopen direct display');
    catalog.displays = [
      ...catalog.displays.filter(d => d.id !== 'display:lamp'),
      { id: 'display:porch', name: 'Porch', primary: true, complete: true, count: 1, conflicts: [] },
    ];
    catalog.display_revision = 'after-lamp-delete';
    catalog.revision = 'after-lamp-delete';
    el('Reload').click();
    await tick();
    check(el('Library').value === 'display:porch' && !el('Status').classList.contains('problem') && !el('Play').disabled,
          'Deleted direct display stranded Playback after reload');
    catalog.displays = catalog.displays.filter(d => d.id !== 'display:porch');
    catalog.display_revision = 'after-porch-delete';
    catalog.revision = 'after-porch-delete';
    document.querySelector('[data-tab="control"]').click();
    document.querySelector('[data-tab="spaces"]').click();
    await tick();
    check(el('Library').value === '' && !el('Status').classList.contains('problem'),
          'Deleted direct display stranded Playback across tab switch');
    // Switching from a stale saved space to a deleted display falls back to the initial display.
    catalog.displays.push(
      { id: 'display:lamp', name: 'Yard lamp', primary: true, complete: true, count: 1, conflicts: [] },
      { id: 'display:porch', name: 'Porch', primary: true, complete: true, count: 1, conflicts: [] },
    );
    catalog.spaces = [{ id: 'saved', name: 'Front yard', display_ids: ['display:tree', 'display:lamp'], placements: {}, issue: null }];
    catalog.display_revision = 'stale-saved-setup';
    catalog.revision = 'stale-saved-setup';
    el('Reload').click();
    await tick();
    el('Library').value = 'saved';
    el('Library').dispatchEvent(new Event('change'));
    await tick();
    check(el('Library').value === 'saved' && !el('Placement').hidden, 'Could not open saved space');
    input('Name', 'Front yard edited');
    catalog.displays = catalog.displays.filter(d => d.id !== 'display:lamp');
    catalog.display_revision = 'after-stale-lamp-delete';
    catalog.revision = 'after-stale-lamp-delete';
    socket.emit({ type: 'displays_update', revision: 'after-stale-lamp-delete' });
    check(el('Status').textContent.includes('elsewhere') && el('Save').disabled, 'Saved space did not become stale');
    el('Library').value = 'display:lamp';
    el('Library').dispatchEvent(new Event('change'));
    await tick();
    check(el('Library').value === 'display:porch' && el('Placement').hidden &&
          !el('Status').classList.contains('problem') && !el('Play').disabled,
          'Switching from a stale saved space to a deleted display landed on an empty draft');
    document.body.dataset.result = 'pass';
  } catch (err) {
    document.body.dataset.result = String(err);
  }
}

function homeTransport(editDisplays = false) {
  const tree = { id: 'display:tree', primary: true, complete: true, name: 'Tree' };
  if (editDisplays) Object.assign(tree, {source: 'assembly', device_ids: ['b', 'a'], has_joint_camera_map: true,
    assembly: {device_ids: ['b', 'a'], arrangement: 'joint_camera_map', offsets: {b: [0.5, 0, 0]}}});
  const lamp = { id: 'device:lamp', primary: true, complete: true, name: 'Wall', source: 'device', device_ids: ['a'] };
  const half = { id: 'half', primary: false, complete: false, name: 'Half' };
  if (editDisplays) Object.assign(half, {id: 'mantle', name: 'Mantle', primary: true, source: 'saved'});
  const spaces = [{ id: 'test', display_ids: [tree.id, lamp.id], name: 'Test' }];
  const devices = [{ id: 'a', brightness: 70, on: true, layout_revision: 'layout1' }, { id: 'b', brightness: 90, on: false }];
  const music = { revision: 'music', display_revision: 'display', enabled: true, targets: [{
    id: 'space:test', enabled: true, effect: 'Bass Pulse', connected: true, playback: {}, devices: [],
    client_name: 'Test', speed_mps: 2, origin_id: lamp.id,
  }] };
  const sessions = window.liveSessions = [];
  window.treeControls = { on: true, mixed_power: true, brightness: 63, mixed_brightness: true };
  window.writes = [];
  window.fetch = async (url, options) => {
    const body = options.body && JSON.parse(options.body);
    const json = data => ({ ok: true, json: async () => data });
    if (url.endsWith('/devices')) return json({ devices, display_states: {
      'display:tree': window.treeControls,
    }});
    if (editDisplays && url.endsWith('/displays') && !body) return json({
      revision: 'v4', items: window.missingTree ? [lamp] : [tree, lamp], devices: [
        'a', 'b', 'c', 'd', 'e', ...Array.from({length: 20}, (_, i) => 'strip' + i),
      ].map(id => ({
        name: id === 'b' ? '<strong>Strand</strong>' : id, device_id: id,
        outputs: id === 'c' ? [] : ['d','e'].includes(id) ? [id] : [id + '0', id + '1'],
      })),
    });
    if (url.endsWith('/devices/a/map')) return json({
      leds: [0, 1].map(index => ({ x: 0, y: 0, z: 0.5, index })),
      placement: { labels: ['Left', 'Right'], revision: 'layout1', stale: false, fixture_scan: true },
    });
    if (url.endsWith('/spaces')) return json({
      displays: window.missingTree ? [lamp, half] : [lamp, half, tree], spaces, revision: 'spaces', display_revision: 'display',
      preview_effects: ['Wave', '3D: Spin', '3D: Rings', 'Stream: Rainbow', '3D: Double Helix', '3D: Snow',
        '3D: Collider', '3D: Starfall', '3D: Kaleidoscope'],
      music_effects: ['Bass Pulse', 'Album Pulse', '3D Candy Spin'],
      palettes: {Default: [], Aurora: [[12, 34, 56], [78, 90, 123]]}, max_custom_colors: 15,
      fixed_color_effects: ['3D: Snow'], stream_presets: [{id: 'preset:123', name: 'My effect'}],
      wave_effect: 'Wave', pulse_effect: 'Bass Pulse', preview_fps: 1,
    });
    if (url.endsWith('/preview')) {
      if (body.effect) return { ok: true, arrayBuffer: async () => new ArrayBuffer(body.space_id ? 120 : 12) };
      const layout = { points: [[0,0,0]], outputs: [{ device_id: url.includes('tree') ? 'b' : 'a', selected: 1, total: url.includes('half') ? 2 : 1 }] };
      if (url.includes('lamp') && !window.finishOldSelection) {
        return new Promise(resolve => { window.finishOldSelection = () => resolve(json(layout)); });
      }
      if (body.space_id === 'test' && body.revision === 'spaces') {
        layout.outputs.push({ device_id: 'b', selected: 1, total: 1 });
      }
      if (body.space_id || body.placements) {
        if (body.placements) {
          window.proposed = body;
          if (window.delaySurvey) await new Promise(resolve => { window.releasePreview = resolve; });
        }
        layout.points = Array.from({length: 10}, (_, i) => [i, 0, i]);
        if (window.coincident) layout.points.fill([1, 2, 0], 5);
        layout.members = [tree, lamp].map(({id}, index) => ({
          id, count: 5, start: index * 5, position: body.placements?.[id].position || [0, 0, 0],
        }));
      }
      return json(layout);
    }
    if (body) writes.push({ url, body, method: options.method });
    if (url.endsWith('/control/take')) return json({local: 'reclaimed', departure: 'unconfirmed'});
    if (editDisplays && url.includes('/displays')) {
      if (window.conflict) return {ok: false, status: 409, json: async () => ({error: 'Layout changed'})};
      if (window.missingTree) return {ok: false, status: 404, json: async () => ({error: 'Display not found'})};
      return json({display_id: tree.id, revision: 'saved'});
    }
    if (url.endsWith('/devices/a/layout')) return json({ placement: { revision: 'layout2' } });
    if (url.endsWith('/targets')) return json(music);
    if (url.endsWith('/playback')) {
      if (options.method === 'DELETE') {
        const index = sessions.findIndex(s => s.session_id === body.session_id);
        if (index < 0) throw Error('stale session');
        return json({ ...sessions.splice(index, 1)[0], state: 'stopped' });
      }
      if (options.method === 'PATCH') {
        const edited = Object.assign(sessions.find(s => s.session_id === body.session_id), body);
        return json(edited);
      }
      if (body) {
        const wall = url.includes('lamp');
        const id = wall ? lamp.id : tree.id;
        const row = { ...body, state: 'playing', target_id: id, display_ids: [id],
          session_id: wall ? 'wall-live' : 'started', device_ids: [wall ? 'a' : 'b'] };
        sessions.push(row);
        return json(row);
      }
      return json(sessions.length ? { ...sessions.at(-1), sessions: structuredClone(sessions) } : { state: 'idle' });
    }
    if (window.stale) return { ok: false, status: 409, json: async () => ({ error: 'Layout changed' }) };
    return json({});
  };
}

async function exerciseSharedControls() {
  const el = id => document.getElementById(id);
  const check = (ok, message) => { if (!ok) throw Error(message); };
  async function wait(condition) {
    for (let i = 0; i < 100; i++) {
      if (condition()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw Error('Timed out at ' + el('current').textContent + ' ' + el('feedback').textContent);
  }
  const refresh = () => document.dispatchEvent(new Event('visibilitychange'));
  try {
    await wait(() => !el('action').disabled);
    const key = 'display:tree';
    Object.assign(treeControls, {source: {kind: 'mixed', target_id: null}, mode: 'mixed',
      control: {owner_target_id: key, guard: 'run-1', actions: ['edit','stop'], effect: '3D: Rings',
        phase: 'playing', failed_members: ['lamp']},
      effect: '3D: Rings', speed: 74, palette: 'Aurora', custom_colors: []});
    refresh();
    await wait(() => !el('action').disabled && el('current').textContent === 'Rings');
    check(el('action').textContent === 'Apply' && !el('stop').hidden &&
      el('paletteName').textContent === 'Aurora' && el('speed').value === '74', 'Missing direct controls');
    check(el('feedback').textContent.includes('Failed on lamp'), 'Missing failed member');
    document.querySelector('.tile[value="3D: Spin"]').click();
    await wait(() => !el('action').disabled);
    el('action').click();
    await wait(() => !el('action').disabled);
    check(writes.at(-1).url === './api/displays/display%3Atree/live/command' &&
      writes.at(-1).body.if_control === 'run-1' && writes.at(-1).body.effect === '3D: Spin',
      'Apply must address the direct source');
    el('stop').click();
    await wait(() => !el('stop').disabled);
    check(writes.at(-1).body.stop_effect && writes.at(-1).body.if_control === 'run-1', 'Direct Stop');
    Object.assign(treeControls, {mode: 'music', control: {mode: 'external', owner_target_id: key,
      device_ids: ['upper', 'lower'],
      actions: ['take_control'], guard: 'guard', control_session_id: 'owner', effect: '3D: Rings'}});
    refresh();
    await wait(() => el('stop').textContent === 'Take control');
    check(el('action').disabled, 'No replacement while Music Assistant owns the display');
    check(el('feedback').textContent.includes('all 2 devices'), 'Count physical devices separately from pixels');
    el('stop').click();
    await wait(() => !el('stop').disabled);
    check(writes.at(-1).url === './api/control/take' && writes.at(-1).body.if_control === 'guard' &&
      writes.at(-1).body.control_session_id === 'owner' && writes.at(-1).body.target_id === key, 'Guarded reclaim');
    check(!el('notice').hidden && el('notice').textContent.includes('confirm departure'), 'Report the leave outcome');
    check(el('retry').hidden && el('notice').getAttribute('role') === 'status', 'Local success must not prompt a reload');
    treeControls.control.control_session_id = 'reselected';
    refresh();
    await wait(() => el('notice').hidden);
    check(el('stop').textContent === 'Take control', 'New music selection must replace a successful reclaim');
    treeControls.control.owner_target_id = 'space:test';
    refresh();
    await wait(() => el('stop').hidden);
    check(!el('managePlayback').hidden, 'A member must point to the whole owner');
    Object.assign(treeControls, {mode: 'color', effect: '', control: null});
    const session = {state: 'playing', session_id: 'from-another-tab', target_id: key, display_ids: [key],
      device_ids: ['b'], effect: '3D: Spin', style: {speed: 41, palette: 'Default', custom_colors: []}};
    liveSessions.push(session);
    refresh();
    await wait(() => el('stop').dataset.session === session.session_id && !el('action').disabled);
    check(el('speed').value === '41' && el('paletteName').textContent === 'Default', 'Resumed session');
    session.style.speed = 33;
    refresh();
    await wait(() => el('speed').value === '33' && !el('action').disabled);
    const priorWrites = writes.length;
    document.querySelector('.tile[value="3D: Rings"]').click();
    session.effect = 'Stream: Rainbow';
    refresh();
    await wait(() => el('detail').textContent.includes('Rainbow') && !el('action').disabled);
    check(el('current').textContent === 'Rings' && writes.length === priorWrites, 'A poll overwrote a preview');
    el('action').click();
    await wait(() => !el('stop').disabled);
    check(writes.at(-1).method === 'PATCH' && writes.at(-1).body.session_id === session.session_id,
      'The original session should keep its writers');
    el('stop').click();
    await wait(() => el('stop').hidden);
    check(writes.at(-1).method === 'DELETE' && writes.at(-1).body.session_id === session.session_id, 'Wrong stop');
    Object.assign(treeControls, {mode: 'color', rgb: [255, 0, 0], kelvin: 2700});
    document.querySelector('[data-mode=color]').click();
    refresh();
    await wait(() => el('picker').value === '#ff0000');
    check(!document.querySelector('.tile[value="#ff9848"].selected'), 'Stale candle selection');
    document.body.dataset.result = 'pass';
  } catch (err) {
    document.body.dataset.result = String(err);
  }
}

async function exerciseConcurrentHome() {
  const el = id => document.getElementById(id);
  const check = (ok, message) => { if (!ok) throw Error(message); };
  async function wait(condition) {
    for (let i = 0; i < 60; i++) {
      if (condition()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw Error('Waiting on ' + el('name').textContent + ' ' + el('feedback').textContent);
  }
  async function choose(key) {
    el('choose').click();
    el('targets').querySelector('[data-key="' + key + '"]').click();
    await wait(() => !el('power').disabled && !el('caption').textContent.includes('Rendering'));
  }
  try {
    window.finishOldSelection = true;
    await wait(() => !el('action').disabled);
    el('action').click();
    await wait(() => !el('stop').hidden && !el('stop').disabled);
    await choose('device:lamp');
    check(!el('action').hidden && el('action').textContent === 'Play on lights' && el('stop').hidden,
      'The tree blocked an unrelated lamp');
    el('action').click();
    await wait(() => el('stop').dataset.session === 'wall-live' && !el('stop').disabled);
    await choose('space:test');
    check(el('action').hidden && el('stop').hidden && !el('managePlayback').hidden &&
      el('feedback').textContent.includes('Tree') && el('feedback').textContent.includes('Wall'),
      'The overlapping space did not identify both active displays');
    await choose('display:tree');
    check(el('action').textContent === 'Apply' && el('stop').dataset.session === 'started',
      'Starting the lamp lost ownership of the tree');
    el('action').click();
    await wait(() => !el('stop').disabled);
    check(writes.at(-1).method === 'PATCH' && writes.at(-1).body.session_id === 'started', 'Wrong edit');
    el('stop').click();
    await wait(() => el('stop').hidden);
    await choose('device:lamp');
    check(el('stop').dataset.session === 'wall-live' && el('action').textContent === 'Apply',
      'Stopping the tree also released the lamp');
    document.body.dataset.result = 'pass';
  } catch (err) {
    document.body.dataset.result = String(err);
  }
}

async function exerciseHome() {
  const el = id => document.getElementById(id);
  const expect = (ok, message) => { if (!ok) throw Error(message); };
  const wait = async check => {
    for (let i = 0; i < 90; ++i) {
      if (check()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw Error('Timed out at ' + el('name').textContent + ' ' + el('notice').textContent);
  };
  const ready = () => wait(() => !el('action').disabled);
  const choose = key => {
    el('choose').click();
    const row = [...el('targets').querySelectorAll('button')].find(b => b.dataset.key === key);
    expect(row, 'missing picker item ' + key);
    row.click();
  };
  try {
    await ready();
    expect(el('name').textContent === 'Tree', 'primary selection');
    expect(el('power').getAttribute('aria-pressed') === 'mixed' && el('percent').textContent === '63%',
      'The display should use engine member state instead of inferring it from the layout');
    expect(new URL(el('designerLink').href).searchParams.get('target') === 'display:tree',
      'Advanced controls lost the display ID');
    const page = async name => {
      document.querySelector('nav a[href="#' + name + '"]').click();
      await wait(() => document.body.dataset.page === name);
    };
    expect(document.body.dataset.page === 'control' && !el('workspace').hidden, 'wrong landing screen');
    await page('setup');
    expect(!el('setupView').hidden && el('player').hidden && el('setupDisplays').children.length === 2 &&
      el('setupSpaces').children.length === 1, 'setup showed duplicate strands');
    el('setupDisplays').querySelector('button').click();
    await wait(() => !el('scanTools').hidden);
    expect(el('positionEditor').hidden && el('name').textContent === 'Tree', 'opening setup changed playback selection');
    el('positionClose').click();
    await page('control');
    await page('create');
    el('lookName').value = 'Twilight';
    el('saveLook').querySelector('button').click();
    await page('control');
    el('savedTab').click();
    expect(el('savedLooks').textContent.includes('Twilight') && !writes.length, 'saving local look sent commands');
    el('savedLooks').querySelector('button').click();
    await ready();
    expect(!el('tiles').hidden, 'saved look did not return to the controls');
    document.querySelectorAll('.tile')[1].click();
    await ready();
    expect(!writes.length, 'preview changed hardware');
    el('action').click();
    await wait(() => !el('stop').hidden && !el('stop').disabled);
    expect(writes[0].body.effect === '3D: Spin' && writes[0].body.revision === 'display', 'start effect');
    el('allEffects').click();
    expect(document.querySelectorAll('.effect-option').length === 10, 'complete library');
    const treeCovers = ['Collider', 'Starfall', 'Kaleidoscope'].map(name =>
      document.querySelector('.effect-option[value="3D: ' + name + '"] canvas').toDataURL());
    expect(new Set(treeCovers).size === 3, 'tree effects need distinct covers');
    el('findEffect').value = 'helix';
    el('findEffect').dispatchEvent(new Event('input'));
    expect(document.querySelectorAll('.effect-option').length === 1, 'effect search');
    document.querySelector('.effect-option').click();
    await ready();
    el('tune').click();
    expect(!el('tuning').hidden, 'hidden palette controls');
    el('palette').click();
    document.querySelector('#paletteList [value=Aurora]').click();
    await ready();
    el('palette').click();
    el('copyPalette').click();
    el('moveRight').click();
    el('useColors').click();
    await ready();
    el('speed').value = 89;
    el('speed').dispatchEvent(new Event('input'));
    await wait(() => !el('action').disabled);
    expect(writes.length === 1, 'effect edits changed the output without Apply');
    el('action').click();
    await ready();
    const patch = writes.pop();
    expect(patch.method === 'PATCH' && patch.body.session_id === 'started' &&
      patch.body.effect === '3D: Double Helix' && patch.body.style.speed === 89 &&
      patch.body.style.custom_colors[0][0] === 78, 'live effect and custom palette');
    el('browse').click();
    document.querySelector('.effect-option[value="3D: Snow"]').click();
    await ready();
    expect(el('palette').disabled, 'fixed effect palette');
    el('stop').click();
    await ready();
    expect(writes[1].method === 'DELETE' && writes[1].body.session_id === 'started', 'stop token');
    choose('device:lamp');
    expect(el('power').disabled && el('action').disabled, 'old controls while loading');
    choose('space:test');
    await ready();
    finishOldSelection();
    await new Promise(resolve => setTimeout(resolve, 5));
    expect(el('percent').textContent === '80%', 'stale reply changed coverage');
    el('level').value = 36;
    el('level').dispatchEvent(new Event('input'));
    expect(writes.length === 2, 'sent while dragging');
    el('level').dispatchEvent(new Event('change'));
    await ready();
    expect(writes[2].url === './api/spaces/test/command' && writes[2].body.revision === 'spaces' &&
      writes[2].body.brightness === 36, 'space brightness');
    await page('music');
    await ready();
    expect(new URL(el('manageMusic').href).searchParams.get('destination') === 'space:test',
      'Manage lost the selected space');
    el('action').click();
    await ready();
    expect(writes[3].method === 'PUT' && writes[3].body.revision === 'music' &&
      writes[3].body.origin_id === 'device:lamp' && writes[3].body.id === 'space:test', 'named destination');
    await page('control');
    await ready();
    expect(el('positionOpen').textContent === 'Scan space', 'space scan unavailable');
    choose('device:lamp');
    await ready();
    expect(!el('positionOpen').hidden, 'missing device layout');
    el('positionOpen').click();
    await wait(() => !el('scanTools').hidden);
    expect(!el('manual').hidden, 'missing manual option');
    el('manual').click();
    await wait(() => !el('positionEditor').hidden);
    expect(document.querySelector('.position-dot.active').dataset.count === '2', 'overlap count');
    const frames = [];
    let socket, stopped = 0;
    window.WebSocket = class {
      constructor() { this.readyState = 1; socket = this; }
      send(raw) { frames.push(JSON.parse(raw)); }
      close() { this.readyState = 3; }
      emit(data) { this.onmessage({data: JSON.stringify(data)}); }
    };
    const track = { stop() { stopped++; } };
    Object.defineProperty(navigator, 'mediaDevices', {value: {
      getUserMedia: async () => ({getTracks: () => [track], getVideoTracks: () => [track]}),
    }});
    Object.defineProperty(el('scanVideo'), 'srcObject', { value: null, writable: true });
    el('scanVideo').play = async () => {};
    el('scanOpen').click();
    await wait(() => !el('scanStart').disabled);
    expect(!socket && !frames.length, 'opening the camera started flashing');
    el('scanStart').click();
    socket.onopen();
    expect(frames[0].type === 'start_fixtures' && frames[0].revision === 'layout1', 'wrong scan profile');
    socket.emit({type: 'preview_3d', map: {stats: {measured: 1}}});
    el('scanFinish').click();
    expect(frames.at(-1).type === 'finish', 'no finish request');
    socket.emit({type: 'draft', map: {
      revision: 'layout1', stats: {measured: 1},
      channels: [{index: 0, point: null}, {index: 1, point: [.3, .2, .7], views: 4}],
    }});
    expect(stopped === 1 && writes.length === 4 && !el('positionSpace').hidden, 'review leaked camera or saved draft');
    expect(el('positionX').value === '0' && el('scanResult').textContent.includes('kept for 1'),
      'unresolved channel was overwritten');
    el('positionNext').click();
    expect(el('positionX').value === '0.3' && el('scanOpen').disabled, 'draft not available for editing');
    el('positionUndo').click();
    expect(el('positionX').value === '0' && !el('scanOpen').disabled, 'scan discard failed');
    el('scanOpen').click();
    await wait(() => !el('scanStart').disabled);
    el('scanCancel').click();
    expect(stopped === 2 && el('scanPanel').hidden, 'cancel left camera open');
    el('position3D').click();
    el('positionHeight').value = 0.8;
    el('positionHeight').dispatchEvent(new Event('input'));
    expect(writes.length === 4 && !el('positionSave').disabled, 'preview touched output');
    el('positionIdentify').click();
    await wait(() => !el('positionIdentify').disabled);
    const identify = writes.pop();
    expect(identify.url.endsWith('/devices/a/identify') && identify.body.revision === 'layout1' &&
      identify.body.index === 1 && identify.method === 'POST', 'identify wrong light');
    el('positionSave').click();
    await wait(() => !el('layoutDialog').open);
    await ready();
    const position = writes.pop();
    expect(position.method === 'PUT' && position.body.points[1][2] === 0.8 &&
      el('name').textContent === 'Wall', 'save lost revision or selection');
    window.coincident = true;
    choose('space:test');
    await ready();
    el('positionOpen').click();
    expect(el('surveyForm').hidden && el('surveyIntro').textContent.includes('Wall'), 'missing local layout warning');
    el('surveyFix').click();
    await wait(() => !el('scanTools').hidden);
    expect(el('name').textContent === 'Test', 'prerequisite changed current destination');
    el('manual').click();
    el('positionHeight').value = 0.6;
    el('positionHeight').dispatchEvent(new Event('input'));
    window.coincident = false;
    el('positionSave').click();
    await wait(() => !el('surveyPanel').hidden && !el('surveyForm').hidden);
    expect(writes.pop().url.endsWith('/devices/a/layout'), 'prerequisite did not save the display');
    el('positionClose').click();
    await ready();
    choose('space:test');
    await ready();
    const survey = async (delay = false) => {
      window.delaySurvey = delay;
      el('positionOpen').click();
      expect(!el('surveyForm').hidden && el('positionEditor').hidden, 'wrong survey editor');
      expect(!el('surveyHeight').checkValidity(), 'space accepted missing scale');
      el('surveyHeight').value = '2.1';
      el('surveyOpen').click();
      await wait(() => !el('scanStart').disabled);
      el('scanStart').click();
      socket.onopen();
      const start = frames.at(-1);
      expect(start.type === 'start_space_scan' && start.space_id === 'test' && start.revision === 'spaces' &&
        start.reference === 'display:tree' && start.height_m === 2.1, 'wrong space calibration');
      socket.emit({type: 'preview_3d', map: {stats: {measured: 10}}});
      el('scanFinish').click();
      socket.emit({type: 'draft', map: {
        revision: 'spaces', space_id: 'test', placements: {
          'display:tree': {position: [0, 0, 0], mirror_depth: true}, 'device:lamp': {position: [2.3, 0, 0]},
        }, quality: {
          'display:tree': {matched: 5, median_error_m: .01}, 'device:lamp': {matched: 5, median_error_m: .02},
        },
      }});
      if (delay) return;
      await wait(() => !el('surveyReview').hidden && !el('surveySave').disabled);
      expect(writes.length === 4 && proposed.placements['display:tree'].mirror_depth &&
        el('surveyMatches').textContent.includes('2.30 m'), 'space preview wrote to hardware or lost placement');
    };
    await survey();
    el('surveyDiscard').click();
    expect(!el('layoutDialog').open && stopped === 3 && writes.length === 4, 'discard leaked camera or saved');
    await survey(true);
    el('positionClose').click();
    el('positionOpen').click();
    releasePreview();
    await new Promise(resolve => setTimeout(resolve, 5));
    expect(el('surveyReview').hidden && el('surveySave').disabled, 'late preview became a new draft');
    el('positionClose').click();
    await survey();
    el('surveySave').click();
    await wait(() => !el('layoutDialog').open);
    await ready();
    const save = writes.pop();
    expect(save.method === 'PUT' && save.url === './api/spaces/test' && save.body.revision === 'spaces' &&
      save.body.name === 'Test' && save.body.display_ids.join() === 'display:tree,device:lamp' &&
      save.body.placements['display:tree'].mirror_depth && el('name').textContent === 'Test', 'space save');
    await survey();
    window.stale = true;
    el('surveySave').click();
    await wait(() => el('surveyStatus').textContent.includes('Layout changed'));
    expect(el('layoutDialog').open && el('surveySave').disabled, 'stale draft still writable');
    writes.pop();
    window.stale = false;
    el('surveyDiscard').click();
    choose('half');
    await wait(() => el('feedback').textContent.includes('Preview only'));
    expect(el('action').disabled && el('power').disabled && el('level').disabled, 'partial device');
    choose('display:tree');
    await ready();
    window.stale = true;
    document.querySelector('[data-mode=color]').click();
    el('action').click();
    await wait(() => !el('notice').hidden);
    expect(writes[4].body.rgb.length === 3 && el('power').disabled && el('action').disabled, 'stale controls');
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

async function exerciseTargetLink() {
  const byId = id => document.getElementById(id);
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const chipIds = ['streamChips', 'paletteChips', 'musicChips', 'syncSourceGroup'];
  try {
    // Let /info finish with no devices before the full inventory arrives.
    await new Promise(resolve => setTimeout(resolve, 10));
    window.device = { id: 'first', name: 'First strand', mode: 'off' };
    const tree = {
      id: 'display:tree', local_id: 'tree', kind: 'assembly', name: 'Tree', on: true, mode: 'stream',
      effect: '3D: Spin', palette: 'Aurora', sync_source: 'sendspin', music_visualizer: 'Bass Pulse',
      speech_active: true, speech_mood: 'santa', arrangement: 'joint_camera_map', has_joint_camera_map: true,
      led_count: 500, member_ids: ['first'],
    };
    socket.emit({
      type: 'snapshot', live_displays: [asDisplay(device), tree],
      stream_effects: ['3D: Spin'], palettes: ['Default', 'Aurora'], music_visualizers: ['Bass Pulse'],
    });
    const selector = byId('devSelect');
    socket.emit({ type: 'live_display_update', display: { ...tree, name: 'New Tree' } });
    // Malformed or unknown-kind WebSocket payloads must be ignored safely.
    socket.emit({ type: 'live_displays_update', scope: 'device', live_displays: null });
    socket.emit({ type: 'live_displays_update', scope: 'fixed', live_displays: [] });
    socket.emit({ type: 'live_display_update', display: null });
    socket.emit({ type: 'live_display_update', display: { id: 'fixed:1', kind: 'fixed', name: 'Fixed' } });
    byId('btnOn').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    const base = '/api/displays/display:tree/live/';
    check(selector.value === 'display:tree' && selector.options.length === 2 &&
      selector.selectedOptions[0].text.includes('New Tree') && !byId('legacyDisplays') &&
      byId('tab-scenes').classList.contains('active') &&
      controlPaths.some(url => url.endsWith(base + 'map')) && controlPaths.some(url => url.endsWith(base + 'command')),
      'wrong display selection or control request: ' + controlPaths.join());
    check(byId('talkStatusBadge').style.display !== 'none' &&
      byId('pillMapText').textContent.includes('Joint 3D') &&
      byId('pillMap').classList.contains('live') &&
      byId('desGeoTag').textContent.includes('Joint 3D') &&
      chipIds.every(id => byId(id).querySelector('.selected')),
      'active badges or chips missing before removal');
    check(byId('btnRecallSolid').hidden && byId('btnRetrySave').hidden, 'unexpected saved light controls');
    socket.emit({ type: 'live_display_update', display: { ...tree, name: 'New Tree',
      has_saved_solid: true, unsaved_preferences: 'prefs-1',
      control: { guard: 'run-1', owner_target_id: tree.id, actions: ['stop'] } } });
    check(!byId('btnRecallSolid').hidden && !byId('btnRetrySave').hidden, 'missing saved light controls');
    byId('btnRecallSolid').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    check(lastCommand.recall_saved_solid && lastCommand.if_control === 'run-1', 'wrong recall guard');
    byId('btnRetrySave').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    check(lastCommand.retry_save === 'prefs-1' && Object.keys(lastCommand).length === 1, 'save replayed a command');

    const previous = controlPaths.length;
    socket.emit({ type: 'live_displays_update', scope: 'assembly', live_displays: [] });
    byId('btnOn').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    check(!selector.value && previous === controlPaths.length, 'removed display kept selection or sent command');
    check(byId('talkStatusBadge').style.display === 'none' &&
      byId('pillMapText').textContent === 'No display' &&
      !byId('pillMap').classList.contains('live') &&
      !byId('pillMapDot').classList.contains('ok') &&
      byId('desGeoTag').textContent === 'No display' &&
      chipIds.every(id => !byId(id).querySelector('.selected')),
      'stale badges or active chip highlights lingered after removal');

    // Recreating a display with the same ID must not silently rebind live controls.
    socket.emit({ type: 'live_displays_update', scope: 'assembly', live_displays: [{ ...tree, name: 'Recreated Tree' }] });
    byId('btnOn').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    check(!selector.value && previous === controlPaths.length, 'recreated display silently rebound live controls');

    // Explicitly choosing the recreated display re-enables live control.
    selector.value = 'display:tree';
    selector.dispatchEvent(new Event('change'));
    byId('btnOn').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    check(selector.value === 'display:tree' && controlPaths.length > previous,
      'explicit re-selection of recreated display failed');

    // Emptying the entire live inventory after a target was selected must not silently retarget later.
    const afterReselect = controlPaths.length;
    socket.emit({ type: 'live_displays_update', scope: 'assembly', live_displays: [] });
    socket.emit({ type: 'live_displays_update', scope: 'device', live_displays: [] });
    socket.emit({ type: 'live_display_update', display: asDisplay({ id: 'unrelated', name: 'Unrelated', mode: 'off' }) });
    byId('btnOn').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    check(!selector.value && controlPaths.length === afterReselect,
      'emptying inventory allowed silent retargeting to unrelated hardware');
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

async function exerciseDeviceTargetLink() {
  const byId = id => document.getElementById(id);
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const chipIds = ['streamChips', 'paletteChips', 'musicChips', 'syncSourceGroup'];
  try {
    await new Promise(resolve => setTimeout(resolve, 10));
    const first = { id: 'first', name: 'First strand', mode: 'off' };
    const tree = {
      id: 'tree', name: 'Tree', on: true, mode: 'stream', effect: '3D: Spin', palette: 'Aurora',
      sync_source: 'sendspin', music_visualizer: 'Bass Pulse', speech_active: true, has_camera_map: true,
    };
    window.device = tree;
    const selector = byId('devSelect');
    const rawTarget = new URLSearchParams(location.search).get('target');
    if (rawTarget === 'group:missing') {
      socket.emit({ type: 'snapshot', live_displays: [] });
      socket.emit({ type: 'live_display_update', display: asDisplay(first) });
      byId('btnOn').click();
      await new Promise(resolve => setTimeout(resolve, 10));
      check(!selector.value && byId('ownerLabel').textContent.includes('Display unavailable') && controlPaths.length === 0,
        'missing deep link on empty inventory silently retargeted when a device arrived');
      document.body.dataset.result = 'pass';
      return;
    }
    socket.emit({
      type: 'snapshot', live_displays: [asDisplay(first), asDisplay(tree)],
      stream_effects: ['3D: Spin'], palettes: ['Default', 'Aurora'], music_visualizers: ['Bass Pulse'],
    });
    if (rawTarget === '' || rawTarget === 'device:') {
      byId('btnOn').click();
      await new Promise(resolve => setTimeout(resolve, 10));
      check(!selector.value && byId('ownerLabel').textContent.includes('Display unavailable') && controlPaths.length === 0,
        'malformed or empty target did not resolve as unavailable');
      document.body.dataset.result = 'pass';
      return;
    }
    byId('btnOn').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    const base = '/api/displays/device:tree/live/';
    check(selector.value === 'tree' && byId('tab-mapper').classList.contains('active') &&
      controlPaths.some(url => url.endsWith(base + 'map')) && controlPaths.some(url => url.endsWith(base + 'command')),
      'canonical device: target failed: ' + controlPaths.join());

    const previous = controlPaths.length;
    socket.emit({ type: 'live_displays_update', scope: 'device', live_displays: [asDisplay(first)] });
    check(!selector.value && byId('talkStatusBadge').style.display === 'none' &&
      byId('pillMapText').textContent === 'No display' &&
      byId('desGeoTag').textContent === 'No display' &&
      chipIds.every(id => !byId(id).querySelector('.selected')),
      'removing device left stale UI state');
    socket.emit({ type: 'live_display_update', display: asDisplay({ ...tree, name: 'Recreated Tree' }) });
    byId('btnOn').click();
    await new Promise(resolve => setTimeout(resolve, 10));
    check(!selector.value && previous === controlPaths.length,
      'recreating removed device silently rebound live controls');
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

function homeEdgeTransport() {
  const studioPath = new URL('./home', location.href).pathname;
  localStorage.setItem(studioPath + ':looks', JSON.stringify([
    { name: 'BadHex', effect: '3D: Spin', style: { palette: 'Default', speed: 50, custom_colors: ['#ff0000'] } },
    { name: 'BadSpeed', effect: '3D: Spin', style: { palette: 'Default', speed: 50.5, custom_colors: [] } },
    { name: 'BadRgb', effect: '3D: Spin', style: { palette: 'Default', speed: 50, custom_colors: [[256, 0, 0]] } },
    { name: 'NoPalette', effect: '3D: Spin', style: { speed: 50, custom_colors: [] } },
    { name: 'BadMps', effect: 'Wave', style: { palette: 'Default', speed: 50, custom_colors: [] }, speed_mps: 0 },
    { name: 'ValidLook', effect: '3D: Spin', style: { palette: 'Default', speed: 60, custom_colors: [[10, 20, 30]] } },
  ]));
  const tree = { id: 'display:tree', primary: true, complete: true, name: 'Tree' };
  const lamp = { id: 'device:lamp', primary: true, complete: true, name: 'Wall', source: 'device', device_ids: ['a'] };
  const spaces = [{ id: 'test', display_ids: [tree.id, lamp.id], name: 'Test' }];
  const devices = [{ id: 'a', brightness: 70, on: true, layout_revision: 'layout1' }, { id: 'b', brightness: 90, on: false }];
  window.musicTarget = {
    id: 'space:test', enabled: true, effect: 'Bass Pulse', connected: true, streaming: false, devices: [],
    client_name: 'Test', speed_mps: 2, origin_id: lamp.id,
  };
  const music = { revision: 'music', display_revision: 'display', enabled: true, targets: [window.musicTarget] };
  window.mapCalls = 0;
  window.fetch = async (url, options = {}) => {
    const body = options.body && JSON.parse(options.body);
    const json = data => ({ ok: true, json: async () => data });
    if (url.endsWith('/devices')) return json({ devices: window.hideDeviceA ? [devices[1]] : devices });
    if (url.endsWith('/devices/a/map')) {
      window.mapCalls++;
      if (window.failMap) return { ok: false, status: 404, json: async () => ({ error: 'Device not found' }) };
      return json({
        leds: [0, 1].map(index => ({ x: 0, y: 0, z: 0.5, index })),
        placement: { labels: ['Left', 'Right'], revision: 'layout1', stale: false, fixture_scan: true },
      });
    }
    if (url.endsWith('/spaces')) return json({
      displays: [lamp, tree], spaces, revision: 'spaces', display_revision: 'display',
      preview_effects: ['Wave', '3D: Spin', '3D: Rings'],
      music_effects: ['Bass Pulse', 'Album Pulse'],
      palettes: { Default: [], Aurora: [[12, 34, 56], [78, 90, 123]] }, max_custom_colors: 15,
      fixed_color_effects: [], stream_presets: [{ id: 'preset:123', name: 'My effect' }],
      wave_effect: 'Wave', pulse_effect: 'Bass Pulse', preview_fps: 1,
    });
    if (url.endsWith('/preview')) {
      if (body.effect) {
        if (window.failPreviewOnce) {
          window.failPreviewOnce = false;
          return { ok: false, status: 500, json: async () => ({ error: 'Transient render error' }) };
        }
        return { ok: true, arrayBuffer: async () => new ArrayBuffer(body.space_id ? 120 : 12) };
      }
      const layout = { points: [[0, 0, 0]], outputs: [{ device_id: 'a', selected: 1, total: 1 }] };
      if (body.space_id === 'test') {
        layout.outputs.push({ device_id: 'b', selected: 1, total: 1 });
        layout.points = Array.from({ length: 10 }, (_, i) => [i, 0, i]);
        layout.members = [tree, lamp].map(({ id }, index) => ({
          id, count: 5, start: index * 5, position: [0, 0, 0],
        }));
      }
      return json(layout);
    }
    if (url.endsWith('/targets')) return json(music);
    if (url.endsWith('/playback')) return json({ state: 'idle' });
    return json({});
  };
}

async function exerciseHomeEdgeCases() {
  const el = id => document.getElementById(id);
  const expect = (ok, message) => { if (!ok) throw Error(message); };
  const wait = async check => {
    for (let i = 0; i < 90; ++i) {
      if (check()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw Error('Timed out at ' + el('name').textContent + ' ' + el('notice').textContent);
  };
  const ready = () => wait(() => !el('action').disabled);
  const choose = key => {
    el('choose').click();
    const row = [...el('targets').querySelectorAll('button')].find(b => b.dataset.key === key);
    expect(row, 'missing picker item ' + key);
    row.click();
  };
  const page = async name => {
    document.querySelector('nav a[href="#' + name + '"]').click();
    await wait(() => document.body.dataset.page === name);
  };
  try {
    await ready();
    // 1. Corrupted localStorage looks are filtered out; valid custom-color look recalls cleanly.
    el('savedTab').click();
    const savedText = el('savedLooks').textContent;
    expect(savedText.includes('ValidLook'), 'valid persisted look missing');
    for (const bad of ['BadHex', 'BadSpeed', 'BadRgb', 'NoPalette', 'BadMps']) {
      expect(!savedText.includes(bad), 'corrupted saved look was not filtered: ' + bad);
    }
    el('savedLooks').querySelector('button').click();
    await ready();
    el('tune').click();
    expect(el('paletteName').textContent === 'Custom', 'valid look custom palette not restored');
    el('palette').click();
    expect(el('paletteDialog').open, 'palette dialog threw on recalled saved look');
    el('paletteDialog').querySelector('.close').click();

    // 2. Quota-exceeded localStorage.setItem shows notice without mutating saved looks.
    await page('create');
    const origSetItem = Storage.prototype.setItem;
    Storage.prototype.setItem = () => { throw new DOMException('QuotaExceededError'); };
    try {
      el('lookName').value = 'OverflowLook';
      el('saveLook').querySelector('button').click();
      expect(el('saveHint').textContent.includes('Browser storage unavailable'), 'missing storage quota notice');
    } finally {
      Storage.prototype.setItem = origSetItem;
    }
    await page('control');
    el('savedTab').click();
    expect(el('savedLooks').textContent.includes('ValidLook') && !el('savedLooks').textContent.includes('OverflowLook'),
      'failed save mutated saved looks');
    document.querySelector('[data-mode=effects]').click();

    // 3. Transient preview error banner clears after a later preview succeeds or on switching to color mode.
    window.failPreviewOnce = true;
    document.querySelectorAll('.tile')[2].click();
    await wait(() => !el('notice').hidden);
    expect(el('notice').textContent.includes('Transient render error'), 'missing transient preview error');
    document.querySelectorAll('.tile')[1].click();
    await ready();
    expect(el('notice').hidden, 'transient preview error banner lingered after successful preview');
    window.failPreviewOnce = true;
    document.querySelectorAll('.tile')[2].click();
    await wait(() => !el('notice').hidden);
    document.querySelector('[data-mode=color]').click();
    expect(el('notice').hidden && !el('action').disabled, 'transient preview error banner lingered in color mode');

    // 4. Omitted row.playback renders safely in Music mode (connected and streaming).
    choose('space:test');
    await ready();
    await page('music');
    await ready();
    expect(el('destination').textContent.includes('Test · Connected · Bass Pulse'), 'omitted playback failed when connected');
    window.musicTarget.streaming = true;
    document.dispatchEvent(new Event('visibilitychange'));
    await wait(() => el('destination').textContent.includes('Streaming'));
    expect(el('destination').textContent.includes('Test · Streaming · Bass Pulse'), 'omitted playback failed when streaming');

    // 5. Closing layoutDialog resets revision so opening a failing device does not loop /map polls on sync().
    await page('control');
    choose('device:lamp');
    await ready();
    el('positionOpen').click();
    await wait(() => !el('scanTools').hidden);
    expect(window.mapCalls === 1, 'expected initial /map call');
    el('positionClose').click();
    expect(!el('layoutDialog').open, 'layout dialog did not close');
    window.failMap = true;
    el('positionOpen').click();
    await wait(() => el('positionLoading').textContent.includes('Device not found'));
    expect(window.mapCalls === 2, 'expected second /map call');
    document.dispatchEvent(new Event('visibilitychange'));
    await new Promise(resolve => setTimeout(resolve, 25));
    expect(window.mapCalls === 2, 'sync() looped /map after failed load while device present');
    window.hideDeviceA = true;
    document.dispatchEvent(new Event('visibilitychange'));
    await new Promise(resolve => setTimeout(resolve, 25));
    expect(window.mapCalls === 2, 'sync() looped /map after failed load when device removed');
    el('positionClose').click();
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

async function exerciseHomeScanLifecycle() {
  const el = id => document.getElementById(id);
  const expect = (ok, message) => { if (!ok) throw Error(message); };
  const wait = async check => {
    for (let i = 0; i < 90; ++i) {
      if (check()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw Error('Timed out at ' + el('name').textContent + ' ' + el('notice').textContent);
  };
  const choose = key => {
    el('choose').click();
    const row = [...el('targets').querySelectorAll('button')].find(b => b.dataset.key === key);
    expect(row, 'missing picker item ' + key);
    row.click();
  };
  try {
    window.finishOldSelection = () => {};
    await wait(() => !el('action').disabled);
    choose('device:lamp');
    await wait(() => !el('action').disabled);
    el('positionOpen').click();
    await wait(() => !el('scanTools').hidden);

    let feedHiddenDuringPlay = null, stopped = 0, lastTrack = null, pendingStream = null;
    Object.defineProperty(el('scanVideo'), 'srcObject', { value: null, writable: true });
    el('scanVideo').play = async () => { feedHiddenDuringPlay = el('scanFeed').hidden; };
    Object.defineProperty(navigator, 'mediaDevices', { value: {
      getUserMedia: () => {
        if (pendingStream) return pendingStream;
        const track = { stop() { stopped++; } };
        lastTrack = track;
        return Promise.resolve({ getTracks: () => [track], getVideoTracks: () => [track] });
      },
    } });

    // #scanFeed is unhidden before video.play() is awaited.
    el('scanOpen').click();
    await wait(() => !el('scanStart').disabled);
    expect(feedHiddenDuringPlay === false && !el('scanFeed').hidden, '#scanFeed was hidden during video.play()');

    // track.onended stops tracks and cancels the scan.
    lastTrack.onended();
    expect(stopped === 1 && el('scanPanel').hidden && el('scanFeed').hidden &&
      el('scanResult').textContent.includes('Camera stopped'), 'track.onended did not clean up scan');

    // pagehide stops tracks and cancels the scan.
    el('scanOpen').click();
    await wait(() => !el('scanStart').disabled);
    window.dispatchEvent(new Event('pagehide'));
    expect(stopped === 2 && el('scanPanel').hidden && el('scanResult').textContent.includes('Scan stopped'),
      'pagehide did not clean up scan');

    // visibilitychange when hidden stops tracks and cancels the scan.
    el('scanOpen').click();
    await wait(() => !el('scanStart').disabled);
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    try {
      document.dispatchEvent(new Event('visibilitychange'));
    } finally {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    }
    expect(stopped === 3 && el('scanPanel').hidden && el('scanResult').textContent.includes('Scan stopped'),
      'visibilitychange did not clean up scan');

    // Post-cancel getUserMedia resolution stops tracks without reopening the camera feed.
    let resolveLate, lateStopped = 0;
    pendingStream = new Promise(resolve => { resolveLate = resolve; });
    el('scanOpen').click();
    expect(!el('scanPanel').hidden, 'scan panel did not open');
    el('scanCancel').click();
    expect(el('scanPanel').hidden, 'cancel did not hide scan panel');
    const lateTrack = { stop() { lateStopped++; } };
    resolveLate({ getTracks: () => [lateTrack], getVideoTracks: () => [lateTrack] });
    await new Promise(resolve => setTimeout(resolve, 15));
    expect(lateStopped === 1 && el('scanPanel').hidden && el('scanFeed').hidden,
      'post-cancel getUserMedia leaked camera track or reopened feed');

    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

async function exerciseAddAndHomeLinks() {
  const byId = id => document.getElementById(id);
  const back = document.querySelector('.home-link').getAttribute('href');
  const hash = location.hash;
  let ok = false;
  if (hash === '#add') {
    const form = byId('driverSetup');
    ok = byId('tab-mapper').classList.contains('active') &&
      byId('driverDivider').hidden &&
      form.classList.contains('card') &&
      form.nextElementSibling === byId('mapGrid') &&
      back === './home#setup';
  } else if (hash === '#designer') {
    ok = byId('tab-designer').classList.contains('active') && back === './home#create';
  } else if (hash === '#destinations') {
    ok = byId('tab-spaces').classList.contains('active') &&
      byId('musicDestinations').open &&
      back === (new URLSearchParams(location.search).has('destination') ? './home#music' : './home#setup');
  } else if (hash === '#mapper') {
    ok = byId('tab-mapper').classList.contains('active') && back === './home#setup';
  } else if (hash === '#displays') {
    ok = byId('tab-displays').classList.contains('active') && back === './home#setup';
    if (new URLSearchParams(location.search).has('display')) {
      await new Promise(resolve => setTimeout(resolve, 10));
      ok = ok && byId('displayLibrary').value === 'mantle' && byId('displayName').value === 'Mantle' &&
        byId('displaySample').options.length === 2;
    }
  } else if (hash === '#spaces') {
    ok = byId('tab-spaces').classList.contains('active') && back === './home#setup';
  }
  document.body.dataset.result = ok ? 'pass' : 'failed for ' + location.search + hash + ' -> ' + back;
}

const browser = { skip: !chrome && 'Set CHROME_BIN to run the headless browser check' };
test('direct display playback, space drafts, transforms, stale replies and revision conflicts',
     browser, t => runBrowser(t, exerciseSpaces));
test('display selection across devices, order, scan geometry, stale edits and local preview',
     browser, t => runBrowser(t, exerciseDisplays));
test('placement drafts, coincident fixtures, save, reset and concurrent edits',
     browser, t => runBrowser(t, exercisePlacement));
test('registration, deletion, reconnect, legacy controls and speech refresh in the Web UI',
     browser, t => runBrowser(t, exerciseControls));
test('driver catalog, typed registration fields, validation and legacy fallback',
     browser, t => runBrowser(t, exerciseDrivers));
test('failed boot waits for the WebSocket driver catalog',
     browser, t => runBrowser(t, exerciseFailedBoot, true));

test('a display link and live controls survive an early HTTP response and an inventory rename',
  browser, t => runBrowser(t, exerciseTargetLink, false, 'index.html', installTransport, '?target=display%3Atree#scenes'));

test('canonical device: deep links resolve, reject malformed empty IDs, and do not silently rebind after removal', browser, t => {
  runBrowser(t, exerciseDeviceTargetLink, false, 'index.html', installTransport, '?target=device%3Atree#mapper');
  runBrowser(t, exerciseDeviceTargetLink, false, 'index.html', installTransport, '?target=device%3A#mapper');
  runBrowser(t, exerciseDeviceTargetLink, false, 'index.html', installTransport, '?target=#mapper');
  runBrowser(t, exerciseDeviceTargetLink, false, 'index.html', installTransport, '?target=group%3Amissing#mapper');
});

test('Home follows HA effects and remote session changes without discarding a local preview',
  browser, t => runBrowser(t, exerciseSharedControls, false, 'home.html', homeTransport));

test('Home runs independent displays and explains why a space using both is busy',
  browser, t => runBrowser(t, exerciseConcurrentHome, false, 'home.html', homeTransport));

test('Home previews, session ownership, selection races, space controls, music and stale layouts',
  browser, t => runBrowser(t, exerciseHome, false, 'home.html', homeTransport));

test('Home filters corrupted saved looks, handles quota errors, clears transient preview errors, guards playback and resets layout revision',
  browser, t => runBrowser(t, exerciseHomeEdgeCases, false, 'home.html', homeEdgeTransport));

test('Home camera scan unhides feed before play and cleans up tracks on lifecycle events and late getUserMedia',
  browser, t => runBrowser(t, exerciseHomeScanLifecycle, false, 'home.html', homeTransport));

test('Advanced UI #add relocates driver form and .home-link targets the right Home tab', browser, t => {
  for (const suffix of ['#add', '#designer', '?destination=space%3Atest#destinations', '#destinations',
                        '?display=mantle#displays']) {
    runBrowser(t, exerciseAddAndHomeLinks, false, 'index.html', installTransport, suffix);
  }
});

async function runBrowserPages(t, pages, urls, prefix = '', size) {
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  const mime = { '.html': 'text/html; charset=utf-8', '.js': 'application/javascript', '.css': 'text/css' };
  const server = http.createServer((req, res) => {
    const pathname = new URL(req.url, 'http://127.0.0.1').pathname;
    if (!pathname.startsWith(prefix + '/')) return res.writeHead(404).end();
    const route = pathname.slice(prefix.length);
    if (Object.hasOwn(pages, route)) {
      res.writeHead(200, { 'Content-Type': mime['.html'] });
      return res.end(pages[route]);
    }
    if (route.startsWith('/static/')) {
      const file = path.join(assets, path.basename(route));
      if (fs.existsSync(file) && fs.statSync(file).isFile()) {
        res.writeHead(200, { 'Content-Type': mime[path.extname(file)] || 'application/octet-stream' });
        return res.end(fs.readFileSync(file));
      }
    }
    res.writeHead(404).end();
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  for (const route of urls) {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'h6870-ui-'));
    t.after(() => fs.rmSync(dir, { recursive: true, force: true, maxRetries: 3 }));
    const { stdout: dom } = await execFileAsync(chrome, [
      '--headless', '--disable-background-networking', '--no-first-run', '--disable-gpu',
      '--user-data-dir=' + path.join(dir, 'profile'), '--virtual-time-budget=2000',
      ...(size ? ['--window-size=' + size] : []),
      '--dump-dom', 'http://127.0.0.1:' + server.address().port + prefix + route,
    ], { encoding: 'utf8', timeout: chromeTimeout() });
    assert.equal(dom.match(/<body[^>]*data-result="([^"]+)"/)?.[1], 'pass', route);
  }
}

test('Home fragment forwarder redirects legacy bookmarks to ./advanced with return-tab targeting', browser, async t => {
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  const advancedHtml = fs.readFileSync(path.join(assets, 'index.html'), 'utf8')
    .replace('<body>', '<body><script>(' + installTransport + ')(false)</script>')
    .replace('</body>', '<script>(' + exerciseAddAndHomeLinks + ')()</script></body>');
  const homeHtml = fs.readFileSync(path.join(assets, 'home.html'), 'utf8');
  await runBrowserPages(t, {'/home': homeHtml, '/advanced': advancedHtml},
    ['/home?target=a#mapper', '/home#displays', '/home#spaces']);
});

// Run the shipped page under an ingress prefix, without a real engine or any
// ability to dispatch commands. Test selection against live inventory updates.
function exerciseCurrent(initial, empty) {
  const calls = [];
  let socket;
  window.WebSocket = class {
    constructor(url) { socket = this; calls.push(new URL(url).pathname); }
    send() { calls.push('write'); }
    emit(event) { this.onmessage({data: JSON.stringify(event)}); }
  };
  window.fetch = async (path, options) => {
    calls.push((options.method || 'GET') + ' ' + path);
    return {ok: true, json: async () => ({devices: [], displays: []})};
  };
  addEventListener('load', async () => {
    const get = id => document.getElementById(id);
    const check = ok => { if (!ok) throw new Error('failed'); };
    try {
      socket.emit(initial);
      check(get('choose').textContent === 'MEGATREE');
      check(get('effect').textContent === 'Bass Pulse');
      check(get('owners').textContent.includes('lamp'));
      get('owners').querySelector('button').click();
      check(get('choose').textContent === 'Holiday lights');
      check(get('members').children.length === 3);
      document.body.dataset.result = 'waiting for Back';
      const back = new Promise(resolve => addEventListener('popstate', resolve, {once: true}));
      get('back').click();
      await back;
      check(get('choose').textContent === 'MEGATREE');
      socket.emit(empty);
      check(get('empty').textContent.includes('unavailable') && get('inspector').hidden);
      check(location.search.includes('tree'));
      get('choose').click();
      get('choices').querySelector('button').click();
      check(get('choose').textContent === 'lamp');
      socket.emit(initial);
      check(get('choose').textContent === 'lamp');
      await new Promise(resolve => setTimeout(resolve, 150));
      check(calls.filter(v => v === '/ingress/key/ws').length === 1);
      check(calls.every(v => v === '/ingress/key/ws' || /^GET \.\/api\/(displays|spaces|playback)$/.test(v)));
      document.body.dataset.result = 'pass';
    } catch (error) {
      document.body.dataset.result = error.stack;
    }
  });
}

test('Control follows the owner and returns to the same display without writes', browser, async t => {
  const {snapshot, music} = require('./current_fixture');
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  const initial = snapshot(null, music);
  const empty = {type: 'snapshot', light_targets: {primary: ['device:lamp'], spaces: []},
    live_displays: [snapshot().live_displays[2]]};
  const script = '(' + exerciseCurrent + ')(' + JSON.stringify(initial) + ',' + JSON.stringify(empty) + ')';
  const html = fs.readFileSync(path.join(assets, 'current.html'), 'utf8')
    .replace('<head>', '<head><script>' + script + '</script>');
  await runBrowserPages(t, {'/next': html}, ['/next?target=display%3Atree'], '/ingress/key');
});

function exerciseControlEdits(initial, replacement, catalog) {
  let socket, info = initial;
  const writes = [];
  window.WebSocket = class {
    constructor() { socket = this; }
    emit(event) { this.onmessage({data: JSON.stringify(event)}); }
  };
  window.fetch = async (url, options = {}) => {
    if (!url.startsWith('./api/')) throw new Error('Non-relative API URL');
    const path = url.slice(6);
    const body = options.body && JSON.parse(options.body);
    if (path.endsWith('/preview')) {
      if (path !== 'displays/display%3Atree/preview') throw new Error('Wrong preview target');
      return {ok: true, json: async () => ({points: [[0, 0, 0]]}), arrayBuffer: async () => new ArrayBuffer(12)};
    }
    if (body) {
      writes.push({path, body});
      for (const row of info.live_displays) if (row.id !== 'device:lamp') row.brightness = body.brightness;
    }
    const data = {info, spaces: catalog, displays: {devices: [], displays: []}, playback: {sessions: []}};
    return {ok: true, json: async () => structuredClone(data[path] || {})};
  };
  addEventListener('load', async () => {
    const get = id => document.getElementById(id);
    const wait = () => new Promise(resolve => setTimeout(resolve, 160));
    const check = (test, message) => { if (!test) throw new Error(message); };
    try {
      socket.emit(initial);
      await wait();
      const input = get('brightness');
      const update = () => {
        input.value = 46;
        input.dispatchEvent(new Event('input'));
        input.dispatchEvent(new Event('change'));
      };
      check(!input.matches(':disabled'), 'control locked');
      get('editCopy').click();
      await wait();
      check(!get('studio').hidden && !get('previewState').textContent, 'private stage unavailable');
      get('browse').click();
      get('findEffect').value = 'sync';
      get('findEffect').dispatchEvent(new Event('input'));
      get('collections').querySelector('[value="Stream: Sync Beat"]').click();
      await wait();
      check(!get('syncBeatNote').hidden && get('rate').hidden && get('palette').hidden &&
        !writes.length, 'private timing test changed lights or exposed unrelated controls');
      get('effects').querySelector('[value="3D: Rings"]').click();
      await wait();
      check(get('syncBeatNote').hidden && !get('rate').hidden, 'timing test controls leaked to Rings');
      check(!get('useLook').disabled, 'compatible effect unavailable');
      get('lookName').value = 'My copy';
      get('saveLook').requestSubmit();
      check(get('savedLooks').textContent.includes('My copy'), 'copy missing');
      document.querySelector('.workspace-nav [data-page="control"]').click();
      check(writes.length === 0 && get('effect').textContent === 'Wave', 'private copy sent a command');
      update();
      await wait();
      check(writes.length === 1 && writes[0].path === 'displays/display%3Atree/live/command', 'wrong destination');
      check(writes[0].body.if_control === 'original' && writes[0].body.brightness === 46, 'missing guard');
      get('undo').click();
      await wait();
      check(writes.length === 2 && writes[1].body.brightness === 75, 'missing inverse');
      input.dispatchEvent(new PointerEvent('pointerdown'));
      info = replacement;
      socket.emit(info);
      await wait();
      update();
      await wait();
      check(writes.length === 2, 'sent a stale drag to a new owner');
      check(input.matches(':disabled') && get('undo').disabled, 'old controls still usable');
      document.body.dataset.result = 'pass';
    } catch (error) {
      document.body.dataset.result = error.stack;
    }
  });
}

test('Control sends a guarded brightness edit and Undo, dropping a drag interrupted by music', browser, async t => {
  const {snapshot, tree, strands, wave, music} = require('./current_fixture');
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  const initial = snapshot(wave);
  for (const row of initial.live_displays) row.brightness = 75;
  const catalog = {display_revision: 'd1', revision: 'v1', preview_effects: [wave.effect, '3D: Rings', 'Stream: Sync Beat'],
    preview_fps: 1, wave_effect: wave.effect, displays: [{id: tree, device_ids: strands, complete: true}],
    spaces: [], palettes: {Default: []}};
  const data = [initial, snapshot(null, music), catalog].map(v => JSON.stringify(v)).join(',');
  const script = '(' + exerciseControlEdits + ')(' + data + ')';
  const html = fs.readFileSync(path.join(assets, 'current.html'), 'utf8')
    .replace('<head>', '<head><script>' + script + '</script>');
  await runBrowserPages(t, {'/next': html}, ['/next?target=display%3Atree'], '/ingress/key');
});

function runBrowser(t, exercise, failInfo = false, pageName = 'index.html', transport = installTransport, suffix = '') {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'h6870-ui-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true, maxRetries: 3 }));
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  fs.cpSync(assets, path.join(dir, 'static'), { recursive: true });
  const html = fs.readFileSync(path.join(assets, pageName), 'utf8')
    .replace('<body>', '<body><script>(' + transport + ')(' + failInfo + ')</script>')
    .replace('</body>', pageName === 'home.html'
      ? '<script>window.addEventListener("load", ' + exercise + ')</script></body>'
      : '<script>(' + exercise + ')()</script></body>');
  const page = path.join(dir, 'test.html');
  fs.writeFileSync(page, html);
  // The space editor alone schedules 1,014 ms of timers before reporting
  // its result. Give Chrome time to finish the assertions before dumping.
  const dom = execFileSync(chrome, [
    '--headless', '--disable-background-networking', '--no-first-run', '--disable-gpu',
    '--user-data-dir=' + path.join(dir, 'profile'), '--virtual-time-budget=2000',
    '--dump-dom', pathToFileURL(page).href + suffix,
  ], { encoding: 'utf8', timeout: chromeTimeout(), stdio: ['ignore', 'pipe', 'pipe'] });
  assert.equal(dom.match(/<body[^>]*data-result="([^"]+)"/)?.[1], 'pass');
}

function designerTransport() {
  const Engine = window.WebSocket;
  window.framesSent = [];
  window.WebSocket = class {
    constructor(url) {
      if (!url.endsWith('/ws/designer')) return new Engine();
      window.designer = this;
      this.readyState = 1;
      setTimeout(() => this.onopen(), 0);
    }
    send(data) { framesSent.push(JSON.parse(data)); }
    close() { this.readyState = 3; }
  };
}

async function exerciseDesignerSwitch() {
  const el = id => document.getElementById(id);
  try {
    window.device = {id: 'first', name: 'Tree', on: true, mode: 'color'};
    socket.emit({type: 'snapshot', live_displays: [asDisplay(device),
      asDisplay({...device, id: 'second', name: 'Lamp'})]});
    await new Promise(resolve => setTimeout(resolve, 80));
    el('btnDesTree').click();
    if (!framesSent.at(-1)?.send_to_tree) throw Error('Live output did not start');
    el('devSelect').value = 'second';
    el('devSelect').dispatchEvent(new Event('change'));
    designer.onmessage({data: JSON.stringify({type: 'tree_output', enabled: true})});
    el('rngDesSpeed').dispatchEvent(new Event('input'));
    const next = framesSent.filter(frame => frame.display_id === 'device:second');
    if (!next.length || next.some(frame => frame.send_to_tree)) throw Error('Retargeted live output');
    const back = document.querySelector('.workspace-nav [data-page="control"]');
    if (new URL(back.href).searchParams.get('target') !== 'device:first') throw Error('Lost Control target');
    if (!el('desTreeText').textContent.includes('Lamp')) throw Error('Missing Designer target');
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

test('Designer keeps live output on the intended target even with a late acknowledgement', browser, async t => {
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8')
    .replace('<body>', '<body><script>(' + installTransport + ')(false);(' + designerTransport + ')()</script>')
    .replace('</body>', '<script>(' + exerciseDesignerSwitch + ')()</script></body>');
  await runBrowserPages(t, {'/next': html}, ['/next?tool=designer&target=device%3Afirst'], '/ingress/key');
});

function lightSetupTransport() {
  const candidates = Array.from({length: 8}, (_, i) => ({device_id: 'id' + i, name: 'Lamp ' + i}));
  candidates[4].name = '<em>Left</em>';
  const devices = [{id: 'id0'}];
  window.adds = [];
  let failOnce = true;
  window.fetch = async (path, options) => {
    const json = value => ({ok: true, json: async () => value});
    const body = options.body && JSON.parse(options.body);
    if (path.endsWith('/drivers')) return json({drivers: [{name: 'hue_light', label: 'Philips Hue', selectable: true}]});
    if (path.endsWith('/drivers/hue_light/candidates')) return json({candidates});
    if (path.endsWith('/devices')) {
      if (body) {
        if (failOnce && body.device_id === 'id2') {
          failOnce = false;
          return {ok: false, status: 500, json: async () => ({error: 'Transient error'})};
        }
        window.adds.push(body);
        devices.push({id: body.device_id});
      }
      return json({devices});
    }
    if (path.endsWith('/displays')) {
      if (body) window.combined = body;
      return json({revision: 'v2', devices: devices.map(d => ({device_id:d.id, outputs:['output-' + d.id]}))});
    }
    if (path.endsWith('/spaces')) return json({displays:[], spaces:[], display_revision:'v1'});
    if (path.endsWith('/targets')) return json({targets:[],display_revision:'v1'});
    return json({state: 'idle'});
  };
}

async function exerciseLightSetup() {
  const el = id => document.getElementById(id);
  const expect = (ok, why) => { if (!ok) throw Error(why); };
  async function wait(check) {
    for (let i = 0; i < 80; i++) {
      if (check()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw Error('Timed out ' + el('lightMessage').textContent);
  }
  try {
    await wait(() => el('addLights').onclick && !el('setupStart').hidden);
    el('setupStart').click();
    const rows = el('lightChoices').children;
    await wait(() => rows.length === 8);
    expect(el('lightPicker').open && !window.adds.length, 'discovery must be read-only');
    expect(rows[7].querySelector('input').disabled, 'registered light offered for duplicate add');
    expect(!el('lightChoices').querySelector('em'), 'name treated as HTML');
    const choose = name => [...rows].find(row => row.textContent === name).querySelector('input').click();
    choose('Lamp 5');
    el('lightFilter').value = 'added';
    el('lightFilter').dispatchEvent(new Event('input'));
    expect([...rows].filter(row => !row.hidden).length === 0, 'search matched Added badge');
    el('lightFilter').value = 'lamp 2';
    el('lightFilter').dispatchEvent(new Event('input'));
    expect([...rows].filter(row => !row.hidden).length === 1, 'search');
    choose('Lamp 2');
    el('asDisplay').click();
    expect(el('addChosen').disabled && !el('lightDisplayName').hidden, 'display must have a name');
    el('lightDisplayName').value = 'Fireplace';
    el('lightDisplayName').dispatchEvent(new Event('input'));
    el('addChosen').click();
    await wait(() => el('lightMessage').textContent.includes('Transient error'));
    expect(window.adds.length === 1 && !window.combined, 'incomplete selection saved');
    el('addChosen').click();
    await wait(() => !el('lightPicker').open);
    expect(window.adds.map(d => d.device_id).join() === 'id5,id2', 'retry added a light twice');
    expect(window.adds.every(d => d.driver === 'hue_light'), 'wrong driver');
    expect(window.combined?.outputs.join() === 'output-id5,output-id2' &&
      window.combined.revision === 'v2' && window.combined.name === 'Fireplace', 'display identity or order');
    document.body.dataset.result = 'pass';
  } catch (error) { document.body.dataset.result = String(error); }
}

test('Setup lists lights on demand, keeps selections across search and retries partial adds safely',
  browser, t => runBrowser(t, exerciseLightSetup, false, 'home.html', lightSetupTransport));

async function exerciseDisplaySetup() {
  const el = id => document.getElementById(id);
  const check = (ok, message) => { if (!ok) throw Error(message); };
  async function wait(condition) {
    for (let i = 0; i < 60; i++) {
      if (condition()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw Error('Waiting for Setup. ' + el('displayMessage').textContent + el('assemblyHint').textContent);
  }
  const tree = () => el('setupDisplays').querySelector('[data-key="display:tree"]');
  const light = id => el('assemblyLights').querySelector('[data-id="' + id + '"]');
  const ready = () => el('displayEditor').open && !el('displayFields').hidden && !el('displayFields').disabled;
  const setName = name => {
    el('assemblyName').value = name;
    el('assemblyName').dispatchEvent(new Event('input'));
  };
  const save = el('saveAssembly'), order = el('assemblyOrder');
  try {
    await wait(() => tree() && !el('choose').disabled);
    check(el('setupDisplays').querySelector('[data-key="mantle"]').getAttribute('href') ===
      './advanced?display=mantle#displays', 'Saved display link lost its selection');
    tree().click();
    await wait(ready);
    check(el('assemblyName').value === 'Tree' && order.value === 'joint_camera_map' &&
      light('b').querySelector('b').textContent === '1' && !light('b').querySelector('strong') &&
      !el('mapAssembly').hidden && el('mapAssembly').getAttribute('href') === './advanced?target=display%3Atree#mapper',
      'Lost tree or map');
    light('b').click();
    light('b').click();
    check(save.disabled && el('mapAssembly').hidden && el('assemblyHint').textContent.includes('original'),
      'Reused scan with reversed wiring');
    light('a').click();
    light('a').click();
    setName('New tree');
    save.click();
    await wait(() => !el('displayEditor').open);
    const edit = writes[0];
    check(edit.method === 'PUT' && edit.url === './api/displays/display%3Atree' &&
      edit.body.revision === 'v4' && edit.body.name === 'New tree' &&
      edit.body.assembly.device_ids.join() === 'b,a' && edit.body.assembly.arrangement === 'joint_camera_map' &&
      edit.body.assembly.offsets.b[0] === 0.5, 'Lost scan, order or offsets on rename');

    el('combineLights').click();
    await wait(ready);
    setName('Porch');
    light('a').click();
    light('b').click();
    check(save.disabled && el('assemblyHint').textContent.includes('Tree'), 'Offered a second copy of the tree');
    light('b').click();
    light('c').click();
    order.value = 'interleaved';
    order.dispatchEvent(new Event('change'));
    window.conflict = true;
    save.click();
    await wait(() => !el('reloadDisplay').hidden);
    check(el('displayFields').disabled && !el('displayPixels').hidden && !el('displayPixels').inert &&
      !el('displayEditor').classList.contains('saving') && writes[1].method === 'POST' &&
      writes[1].body.assembly.device_ids.join() === 'a,c' && writes[1].body.assembly.arrangement === 'interleaved',
      'Stale assembly not blocked');
    window.conflict = false;
    el('reloadDisplay').click();
    await wait(ready);
    setName('Reading nook');
    light('e').click();
    light('d').click();
    check(el('arrangementField').hidden, 'Strand controls shown for bulbs');
    save.click();
    await wait(() => !el('displayEditor').open);
    const row = writes[2].body;
    check(row.kind === 'cloud' && row.outputs.join() === 'e,d' && row.points[0][0] === -1 &&
      row.points[1][0] === 1, 'Point display lost tap order');
    await new Promise(resolve => setTimeout(resolve, 5));
    tree().click();
    await wait(ready);
    window.confirm = () => false;
    el('deleteAssembly').click();
    check(ready() && writes.length === 3, 'Delete ignored cancellation');
    window.confirm = () => true;
    el('deleteAssembly').click();
    await wait(() => !el('displayEditor').open);
    check(writes.length === 4 && writes[3].method === 'DELETE' && writes[3].url === edit.url &&
      writes[3].body.revision === 'v4' && writes.every(w => w.url.startsWith('./api/displays')),
      'Expected only display writes');

    // Opening a display removed elsewhere hides Reload and refreshes Setup.
    window.missingTree = true;
    tree().click();
    await wait(() => !tree() && el('displayMessage').textContent.includes('no longer available'));
    check(el('displayEditor').open && el('reloadDisplay').hidden && el('displayFields').hidden,
      'Missing display offered a dead-end reload');
    el('closeDisplay').click();
    window.missingTree = false;

    // Automatic spacing can exceed the bounds for a manually entered offset.
    el('combineLights').click();
    await wait(ready);
    setName('Outdoor lights');
    for (let i = 0; i < 20; i++) light('strip' + i).click();
    const secondX = () => el('assemblyOffsets').querySelectorAll('input')[3];
    const automatic = secondX().value;
    secondX().value = -15;
    secondX().dispatchEvent(new Event('input'));
    el('resetAssemblyOffsets').click();
    check(secondX().value === automatic && el('resetAssemblyOffsets').hidden, 'Could not restore spacing');
    const field = secondX();
    field.value = 21;
    field.dispatchEvent(new Event('input'));
    save.click();
    check(ready() && el('assemblyOffsets').open && writes.length === 4, 'Invalid manual offset accepted');
    field.value = -17;
    field.dispatchEvent(new Event('input'));
    save.click();
    await wait(() => !el('displayEditor').open);
    const wide = writes[4].body.assembly;
    check(wide.device_ids.length === 20 && Object.keys(wide.offsets).join() === 'strip1' &&
      wide.offsets.strip1[0] === -17, 'Automatic offsets became manual overrides');

    // Flipping back from joint_camera_map on invalid custom offset refreshes automatic X values.
    await wait(() => tree());
    tree().click();
    await wait(ready);
    order.value = 'side_by_side';
    order.dispatchEvent(new Event('change'));
    const customX = el('assemblyOffsets').querySelectorAll('input')[0];
    customX.value = 21;
    customX.dispatchEvent(new Event('input'));
    order.value = 'joint_camera_map';
    order.dispatchEvent(new Event('change'));
    check(el('assemblyOffsets').querySelectorAll('input')[3].value === '0', 'Expected zeroed automatic X under scan');
    save.click();
    check(ready() && order.value === 'side_by_side' && !el('assemblyOffsets').hidden && el('assemblyOffsets').open &&
      el('assemblyOffsets').querySelectorAll('input')[3].value === '1.1' && writes.length === 5,
      'Validation flip from scan did not refresh automatic X coordinates');

    // A 404 on save hides Reload and removes the deleted display from Setup.
    const fixedX = el('assemblyOffsets').querySelectorAll('input')[0];
    fixedX.value = 0.5;
    fixedX.dispatchEvent(new Event('input'));
    window.missingTree = true;
    save.click();
    await wait(() => !tree() && el('displayMessage').textContent.includes('Display not found'));
    check(el('displayEditor').open && el('displayFields').disabled && el('reloadDisplay').hidden &&
      el('mapAssembly').hidden && !el('displayEditor').classList.contains('saving'),
      '404 on save left dead-end reload or stale link');
    el('closeDisplay').click();
    document.body.dataset.result = 'pass';
  } catch (error) {
    document.body.dataset.result = String(error);
  }
}

test('Setup edits a scanned display in place and creates ordered strand and point displays',
  browser, t => runBrowser(t, exerciseDisplaySetup, true, 'home.html', homeTransport, '#setup'));

function exerciseEffectTabs(playing, incoming, catalog, music) {
  let socket, info = playing, delay, fail = false;
  const writes = [];
  window.WebSocket = class {
    constructor() { socket = this; }
    publish(value) {
      info = value;
      this.onmessage({data: JSON.stringify(value)});
    }
  };
  window.fetch = async (url, options = {}) => {
    const path = url.slice('./api/'.length);
    const sessions = info.active_runs.map(run => ({session_id: run.playback_id, state: run.phase,
      target_id: run.owner_target_id, device_ids: run.device_ids, effect: run.effect, speed_mps: 1}));
    const data = {info, playback: {sessions}, spaces: catalog,
      displays: {devices: [], displays: []}, 'sendspin/targets': music};
    if (options.body) {
      const body = JSON.parse(options.body);
      writes.push({path, method: options.method, body});
      if (path === 'sendspin/targets') {
        Object.assign(music.targets.find(row => row.id === body.id), body);
        music.revision += '1';
      }
    } else if (path === 'sendspin/targets') {
      if (delay) await delay;
      if (fail) return {ok: false};
    }
    return {ok: true, json: async () => structuredClone(data[path] || {})};
  };
  addEventListener('load', async () => {
    const get = id => document.getElementById(id);
    const wait = (ms = 150) => new Promise(resolve => setTimeout(resolve, ms));
    const check = (ok, note) => { if (!ok) throw new Error(note); };
    const selected = id => get(id).getAttribute('aria-selected') === 'true' && get(id).tabIndex === 0;
    const pick = value => get('effects').querySelector('[value="' + value + '"]');
    try {
      socket.publish(playing);
      await wait();
      check(selected('regular') && pick('Stream: Sync Beat') && !pick('Bass Pulse'), 'initial catalog');
      const grid = get('effects');
      const order = () => Array.from(grid.children, b => b.value).join('|');
      const regular = order();
      check(regular.startsWith(catalog.wave_effect + '|') && regular.endsWith('|Stream: Comet') &&
        pick('Stream: Comet').getAttribute('aria-pressed') === 'true', 'promoted the playing effect');
      const scroll = innerWidth >= 1260 ? grid : document.scrollingElement;
      check(scroll.scrollTop === 0, 'scrolled to the playing effect');
      const regularTop = innerWidth >= 1260 ? 97 : 245;
      scroll.scrollTop = regularTop;
      check(scroll.scrollTop === regularTop, 'regular grid should scroll');
      const stripTop = () => get('effectTabs').getBoundingClientRect().top;
      const beforeLoad = stripTop();
      let release;
      delay = new Promise(resolve => { release = resolve; });
      get('music').click();
      check(selected('music') && get('controls').hidden, 'exposed regular effects while loading music');
      check(Math.abs(stripTop() - beforeLoad) <= 1, 'tabs shifted while waiting for music');
      get('regular').click();
      release();
      delay = null;
      await wait(10);
      check(selected('regular') && !pick('Bass Pulse'), 'late target response replaced the tab');
      check(scroll.scrollTop === regularTop && order() === regular, 'lost place when cancelling music load');
      fail = true;
      get('music').click();
      await wait(10);
      check(!get('retryMusic').hidden && get('controls').hidden, 'failed request exposed stale tiles');
      fail = false;
      get('retryMusic').click();
      await wait(10);
      check(selected('music') && pick('Bass Pulse') && !pick('Stream: Sync Beat'), 'wrong music catalog');
      check(get('effect').textContent === 'Comet' && !get('stop').hidden && !writes.length, 'lost live header');
      const reactive = ['', ...catalog.music_effects].join('|');
      check(order() === reactive, 'promoted the saved visualizer');
      const first = get('effects').querySelector('button');
      check(first.classList.contains('ignoreMusic') && pick('Bass Pulse').getAttribute('aria-pressed') === 'true' &&
        !pick('3D: Rings') && !get('effects').querySelector('p'), 'non-reactive choice in music');
      get('browse').click();
      check(!get('collections').querySelector('[value="3D: Rings"]') &&
        get('collections').querySelector('[value="3D Spectrum"]'), 'wrong music search catalog');
      get('libraryDialog').close();
      pick('3D Spectrum').click();
      await wait(20);
      check(get('effects').querySelector('button') === first && order() === reactive, 'catalog moved after an edit');
      check(writes.length === 1 && writes[0].path === 'sendspin/targets' && writes[0].method === 'PUT' &&
        writes[0].body.id === 'display:tree' && writes[0].body.enabled && writes[0].body.revision === 'm1' &&
        writes[0].body.effect === '3D Spectrum' && get('effect').textContent === 'Comet', 'changed playback');
      scroll.scrollTop = 42;
      check(scroll.scrollTop === 42, 'music grid should scroll');
      get('music').dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft'}));
      check(selected('regular') && document.activeElement === get('regular'), 'tab keyboard navigation');
      check(order() === regular && scroll.scrollTop === regularTop, 'regular position changed on return');
      get('music').click();
      await wait(20);
      check(order() === reactive && scroll.scrollTop === 42, 'music position changed on return');
      get('regular').click();
      socket.publish(incoming);
      await wait();
      check(selected('regular') && get('controls').disabled && get('take').hidden, 'unexpected member controls');
      get('owners').querySelector('button').click();
      await wait(10);
      check(selected('music') && get('choice').textContent === 'Bass Pulse' &&
        get('effectHint').textContent.includes('this song'), 'Space did not default to live music');
      get('take').click();
      check(get('review').open, 'takeover should require review');
      get('cancel').click();
      pick('3D Spectrum').click();
      await wait(20);
      check(writes.length === 2 && writes[1].path === 'sendspin/targets' &&
        writes[1].body.id === 'space:holiday' && writes[1].body.revision === 'm11', 'wrong live destination');
      const ignore = get('effects').querySelector('.ignoreMusic');
      ignore.click();
      await wait(20);
      check(writes.length === 3 && writes[2].path === 'sendspin/targets' && writes[2].body.ignore_music &&
        writes[2].body.enabled && writes[2].body.id === 'space:holiday' && writes[2].body.effect === '3D Spectrum' &&
        get('choice').textContent === 'Ignore music' && get('adjust').hidden &&
        ignore.getAttribute('aria-pressed') === 'true' && !get('effects').querySelector('button[value="3D: Rings"]'),
        'ignore music changed visibility, scope or saved effect');
      ignore.click();
      check(writes.length === 3, 'ignore acted as a toggle');
      socket.publish(playing);
      await wait();
      check(selected('music') && !get('effectHint').textContent.includes('this song'), 'departure stole the tab');
      get('browse').click();
      get('collections').querySelector('[value="3D Spectrum"]').click();
      await wait(20);
      check(writes.length === 4 && writes[3].body.ignore_music === false && writes[3].body.effect === '3D Spectrum' &&
        get('choice').textContent === '3D Spectrum', 'reselecting saved music effect failed');
      socket.publish(incoming);
      await wait();
      get('sidebar').querySelector('[data-target="display:tree"]').click();
      await wait(10);
      check(selected('regular') && get('controls').disabled && writes.length === 4, 'member claimed Space music');
      document.body.dataset.result = 'pass';
    } catch (error) {
      document.body.dataset.result = error.stack;
    }
  });
}

test('Control tabs separate current playback from music preferences and follow exact ownership on entry', browser, async t => {
  const {snapshot, tree, strands, wave, music, group} = require('./current_fixture');
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  const catalog = {display_revision: 'd1', revision: 'v1', preview_effects: [wave.effect, '3D: Rings', 'Stream: Sync Beat'],
    wave_effect: wave.effect, pulse_effect: 'Bass Pulse', displays: [{id: tree, device_ids: strands, complete: true}],
    spaces: [{id: 'holiday'}], palettes: {Default: []}};
  catalog.preview_effects.push('3D: Aurora', '3D: Spin', 'Stream: Twinkle', 'Stream: Fire', '3D: Matrix',
    '3D: Snow', '3D: Collider', '3D: Starfall', '3D: Kaleidoscope', 'Stream: Comet');
  const destination = (id, members, display_ids) => ({id, name: id, enabled: true, ignore_music: false, display_ids,
    devices: members.map(id => ({id, sync_source: 'sendspin'})), effect: 'Bass Pulse',
    style: {speed: 50, palette: 'Default', custom_colors: []}});
  const preferences = {revision: 'm1', display_revision: 'd1', enabled: true,
    effects: ['3D Spectrum', '3D Singing Tree', 'Album Pulse', 'Center Burst', 'Beat Scroll', '3D Bass VU',
      '3D Bass Ripples', '3D Candy Spin', '3D Rotating Radar', 'Beat Strobe & Glow', '3D Sparkle Twinkle',
      'Bass Pulse', '3D: Rings'], targets: [destination(tree, strands, [tree]),
      destination(group.id, group.member_ids, [tree, 'device:lamp'])]};
  catalog.music_effects = preferences.effects.slice(0, -1);
  const playing = snapshot({...wave, effect: 'Stream: Comet'});
  const data = [playing, snapshot(null, music), catalog, preferences].map(v => JSON.stringify(v)).join(',');
  const script = '(' + exerciseEffectTabs + ')(' + data + ')';
  const html = fs.readFileSync(path.join(assets, 'current.html'), 'utf8')
    .replace('<head>', '<head><script>' + script + '</script>');
  for (const size of ['390,800', '1366,768']) {
    await runBrowserPages(t, {'/next': html}, ['/next?target=display%3Atree'], '/ingress/key', size);
  }
});
