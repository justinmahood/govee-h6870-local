'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const browser = vm.createContext({});
for (const file of ['control', 'current_state']) {
  vm.runInContext(fs.readFileSync(require.resolve('../apps/server/src/server/static/' + file + '.js'), 'utf8'), browser);
}

const tree = 'display:tree', space = 'space:holiday', upper = 'device:upper';
const strands = ['upper', 'lower'];
const group = {id: space, name: 'Holiday lights', member_ids: [...strands, 'lamp']};
const targets = {primary: [tree, 'device:lamp'], spaces: [group], revision: 'v1'};
const idle = {mode: 'idle', actions: []};
const wave = {mode: 'direct', owner_target_id: tree, playback_id: 'original', phase: 'playing',
  effect: 'Wave · 1 m/s', actions: ['stop', 'edit'], device_ids: strands, guard: 'original'};
const music = {mode: 'external', controller: 'sendspin', effect: 'Bass Pulse', owner_target_id: space,
  control_session_id: 'audio', actions: ['take_control'], guard: 'group', device_ids: group.member_ids};
const ddp = {...music, controller: 'ddp', owner_target_id: upper, control_session_id: 'frames',
  device_ids: ['upper'], effect: null};

function snapshot(run, visitor) {
  const live_displays = group.member_ids.map(local_id => {
    const id = 'device:' + local_id;
    const playing = run?.device_ids.includes(local_id);
    const direct = playing ? {...run, actions: [], guard: null} : idle;
    const external = visitor?.device_ids.includes(local_id);
    const source = external ? {kind: visitor.controller, target_id: visitor.owner_target_id,
      session_id: visitor.control_session_id, effect_id: visitor.effect} :
      playing ? {kind: 'playback', target_id: run.owner_target_id, session_id: run.playback_id,
        effect_id: run.effect} : {kind: 'direct', target_id: id};
    return {id, local_id, kind: 'device', name: local_id, mode: external ? 'music' : playing ? 'effect' : 'off',
      source, control: external ? visitor : direct};
  });
  live_displays.push({kind: 'assembly', id: tree, name: 'MEGATREE', member_ids: strands,
    control: visitor ? {...visitor, actions: [], guard: null} : run || idle});
  return {type: 'snapshot', live_displays, light_targets: targets, active_runs: run ? [run] : [],
    external_controls: visitor ? [visitor] : []};
}

test('one selection through playback, a partial interruption, music on a Space and restoration', () => {
  const state = browser.createCurrentState();
  const view = () => state.describe(tree);
  state.receive(snapshot());
  assert.equal(view().title, 'Off');
  state.receive(snapshot(wave));
  assert.equal(view().title, 'Wave');
  assert.ok(view().actions.includes('edit'));

  const partial = snapshot({...wave, phase: 'partial', suspended_device_ids: ['upper'], actions: []}, ddp);
  // The engine reports external control on Lower too. Its frames still come from Wave.
  partial.live_displays[1].control = {mode: 'external', actions: []};
  state.receive(partial);
  assert.equal(view().mixed, true);
  assert.equal(view().members[0].title, 'External frames');
  assert.equal(view().members[1].title, 'Wave');
  assert.equal(view().actions.length, 0);
  assert.equal(state.describe(upper).actions.join(), 'take_control');
  assert.equal(state.describe('device:lower').actions.length, 0);
  state.receive(snapshot(wave));
  assert.equal(view().session, 'original');

  const held = {...wave, phase: 'suspended', suspended_device_ids: strands, actions: [], guard: null};
  state.receive(snapshot(held, music));
  assert.equal(view().owner, space);
  assert.equal(view().title, 'Bass Pulse');
  assert.equal(view().interrupted[0].playback_id, 'original');
  assert.equal(view().actions.length, 0);
  assert.equal(state.describe(space).members.length, 3);
  assert.equal(state.describe(space).actions.join(), 'take_control');
  state.receive(snapshot(held, {...music, effect: '3D: Rings'}));
  assert.equal(view().title, 'Rings');
  assert.equal(view().session, 'audio');
  state.receive(snapshot(wave));
  assert.equal(view().session, 'original');
  assert.equal(view().interrupted.length, 0);
  assert.equal(state.describe('device:lamp').title, 'Off');
});

test('a Space with separate plays and a display with shared playback both report the actual owner', () => {
  const state = browser.createCurrentState();
  state.receive(snapshot(wave));
  assert.ok(state.describe(space).mixed);
  assert.equal(state.describe(space).actions.length, 0);
  state.receive(snapshot({...wave, owner_target_id: space, device_ids: group.member_ids, actions: []}));
  assert.equal(state.describe(tree).owner, space);
  assert.equal(state.describe(tree).actions.length, 0);
  assert.equal(state.describe(space).title, 'Wave');
  assert.equal(state.describe(space).members.length, 3);
});

test('scope replacement, aliases, pending state, disconnect and fresh snapshots fail closed', () => {
  const state = browser.createCurrentState();
  const first = snapshot(wave);
  first.live_displays.push({...first.live_displays.at(-1), id: 'display:alias', control: wave});
  state.receive(first);
  assert.equal(state.describe('display:alias').actions.length, 0);
  assert.equal(state.describe('display:alias').owner, tree);
  state.disconnect();
  assert.equal(state.describe(tree).title, 'Wave');
  assert.equal(state.describe(tree).actions.length, 0);
  state.receive(snapshot(wave));
  assert.equal(state.describe('display:alias'), null);
  state.receive({type: 'live_display_update', display: {...first.live_displays[0], state_pending: true}});
  assert.equal(state.describe(tree).actions.length, 0);
  state.receive({type: 'live_displays_update', scope: 'assembly', live_displays: []});
  assert.equal(state.describe(tree), null);
  assert.ok(state.describe(upper));
  state.receive({type: 'spaces_update', light_targets: {...targets, spaces: []}});
  assert.equal(state.describe(space), null);
  state.receive(snapshot());
  assert.equal(state.describe(tree).title, 'Off');
});

test('a changed Space cannot inherit permission over an older, larger music group', () => {
  const state = browser.createCurrentState();
  const changed = snapshot(null, music);
  changed.light_targets = {...targets, spaces: [{...group, member_ids: strands}]};
  state.receive(changed);
  const view = state.describe(space);
  assert.equal(view.title, 'Bass Pulse');
  assert.equal(view.problem, 'Earlier layout');
  assert.equal(view.actual.join(','), 'upper,lower,lamp');
  assert.equal(view.actions.length, 0);
});

test('late registry responses and retired sockets cannot restore stale control', async () => {
  const sockets = [], timers = new Map(), pending = [];
  const ctx = vm.createContext({
    URL, AbortController, location: new URL('https://example.test/ingress/key/next?target=display:tree'),
    WebSocket: class {
      constructor(url) { assert.equal(url, 'wss://example.test/ingress/key/ws'); sockets.push(this); }
      emit(value) { this.onmessage({data: JSON.stringify(value)}); }
      close() { this.onclose(); }
    },
    fetch(path, options) {
      assert.equal(options.method, undefined);
      return new Promise(resolve => pending.push({path, reply: body => resolve({ok: true, json: () => body})}));
    },
    setTimeout(fn, delay) { timers.set(delay, fn); return delay; },
    clearTimeout(delay) { timers.delete(delay); },
  });
  for (const name of ['current_state', 'control', 'current_connection']) {
    vm.runInContext(fs.readFileSync(require.resolve('../apps/server/src/server/static/' + name + '.js'), 'utf8'), ctx);
  }
  const state = ctx.createCurrentState();
  const stop = ctx.followCurrent(state, () => {});
  sockets[0].emit(snapshot(wave));
  sockets[0].emit({type: 'space_playback_update', sessions: []});
  const stale = timers.get(100)();
  assert.deepEqual(pending.map(req => req.path), ['./api/info', './api/playback']);
  sockets[0].emit(snapshot(null, music));
  pending[0].reply(snapshot(wave));
  pending[1].reply({sessions: []});
  await stale;
  assert.equal(state.describe(space).actions.join(), 'take_control');
  sockets[0].close();
  assert.equal(state.describe(space).actions.length, 0);
  timers.get(500)();
  sockets[1].emit(snapshot(wave));
  sockets[0].emit(snapshot(null, music));
  assert.equal(state.describe(tree).title, 'Wave');
  stop();
  assert.equal(state.connected, false);
});

test('saved Space geometry preserves output order and refuses a mismatched catalog', () => {
  vm.runInContext(fs.readFileSync(require.resolve('../apps/server/src/server/static/current_stage.js'), 'utf8'), browser);
  const lamp = {id: 'device:lamp', outputs: ['b', 'a'], points: [[0, 0, 0], [1, 0, 0]]};
  const catalog = {revision: 'v1', devices: [lamp], displays: []};
  const def = {id: 'holiday', display_ids: [lamp.id], placements: {
    [lamp.id]: {position: [2, 0, 1], rotation: [0, 0, 90], scale: [2, 1, 1]},
  }};
  const spaces = {spaces: [def], display_revision: 'v1'};
  const view = {space: true, id: space, members: [{row: {id: lamp.id, reverse: true, driver: 'virtual'}}]};
  const layout = browser.currentLayout(view, catalog, spaces);
  assert.deepEqual(Array.from(layout.points[0]), [2, -1, 1]);
  assert.deepEqual(Array.from(layout.routes[0]), [0, 1]);
  assert.deepEqual(Array.from(layout.routes[1]), [0, 0]);
  view.members[0].row.driver = 'other';
  assert.equal(browser.currentLayout(view, catalog, spaces).routes, null);
  spaces.display_revision = 'v2';
  assert.equal(browser.currentLayout(view, catalog, spaces), null);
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

const chrome = process.env.CHROME_BIN || [
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
].find(file => fs.existsSync(file));

test('Control follows the owner and returns to the same display without writes', {skip: !chrome}, async t => {
  const path = require('node:path');
  const assets = path.resolve(__dirname, '../apps/server/src/server/static');
  const initial = snapshot(null, music);
  const empty = {type: 'snapshot', light_targets: {primary: ['device:lamp'], spaces: []},
    live_displays: [snapshot().live_displays[2]]};
  const script = '(' + exerciseCurrent + ')(' + JSON.stringify(initial) + ',' + JSON.stringify(empty) + ')';
  const html = fs.readFileSync(path.join(assets, 'current.html'), 'utf8')
    .replace('<head>', '<head><script>' + script + '</script>');
  const server = require('node:http').createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname === '/ingress/key/next') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      return res.end(html);
    }
    const name = path.basename(url.pathname);
    if (url.pathname !== '/ingress/key/static/' + name || !fs.existsSync(path.join(assets, name))) {
      return res.writeHead(404).end();
    }
    res.setHeader('Content-Type', name.endsWith('.js') ? 'application/javascript' :
      name.endsWith('.css') ? 'text/css' : 'image/png');
    res.end(fs.readFileSync(path.join(assets, name)));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'wavefront-current-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true, maxRetries: 3}));
  const execute = require('node:util').promisify(require('node:child_process').execFile);
  const {stdout} = await execute(chrome, [
    '--headless', '--disable-background-networking', '--no-first-run', '--disable-gpu',
    '--user-data-dir=' + dir, '--virtual-time-budget=2000', '--dump-dom',
    'http://127.0.0.1:' + server.address().port + '/ingress/key/next?target=display%3Atree',
  ], {timeout: 20000});
  assert.equal(stdout.match(/<body[^>]*data-result="([^"]+)"/)?.[1], 'pass');
});
