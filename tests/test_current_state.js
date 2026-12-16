'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const browser = vm.createContext({});
for (const file of ['control', 'current_state']) {
  vm.runInContext(fs.readFileSync(require.resolve('../apps/server/src/server/static/' + file + '.js'), 'utf8'), browser);
}

const {tree, space, upper, strands, group, targets, wave, music, ddp, snapshot} = require('./current_fixture');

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
