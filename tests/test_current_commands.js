'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const ui = vm.createContext({});
for (const file of ['control', 'current_state', 'current_commands', 'current_music']) {
  const path = require.resolve('../apps/server/src/server/static/' + file + '.js');
  vm.runInContext(fs.readFileSync(path, 'utf8'), ui);
}

const {tree, space, upper, strands, group, wave, music, ddp, snapshot} = require('./current_fixture');
const catalog = {revision: 'v1', display_revision: 'd1', wave_effect: wave.effect, pulse_effect: 'Bass Pulse',
  displays: [{id: tree, complete: true, device_ids: strands}, {id: upper, complete: true, device_ids: ['upper']}],
  spaces: [{id: 'holiday'}]};
const style = {palette: 'Candy Cane', speed: 60, custom_colors: []};
const animation = {effect: '3D: Rings', style};
const shared = {...wave, owner_target_id: space, device_ids: group.member_ids, guard: null, actions: []};
const session = run => ({session_id: run.playback_id, state: run.phase, device_ids: run.device_ids,
  target_id: run.owner_target_id, effect: run.effect, style, speed_mps: 1});
const plain = value => JSON.parse(JSON.stringify(value));

function observe(id, run, visitor, options = {}) {
  const state = ui.createCurrentState();
  const info = snapshot(run, visitor);
  for (const row of info.live_displays) row.brightness = 75;
  options.change?.(info);
  state.receive(info);
  state.reconcile(null, {sessions: options.sessions || []});
  if (options.disconnect) state.disconnect();
  return ui.currentControl(state, id, options.catalog || catalog);
}

test('start uses catalog revisions and separate typed display and raw Space IDs', () => {
  const display = observe(tree);
  const group = observe(space);
  assert.deepEqual(plain(ui.controlRequest(display, {animation})), {method: 'POST',
    path: 'displays/display%3Atree/playback', body: {revision: 'd1', ...animation}});
  assert.deepEqual(plain(ui.controlRequest(group, {animation})), {method: 'POST',
    path: 'spaces/playback', body: {revision: 'v1', space_id: 'holiday', ...animation}});
  assert.deepEqual(plain(ui.controlRequest(group, {light: {brightness: 90}})), {method: 'POST',
    path: 'spaces/holiday/command', body: {revision: 'v1', brightness: 90}});
});

test('tuning is scoped to the owner, with no stop, input or playback replacement', async () => {
  const preferences = {front_yaw_deg: -25, music_sensitivity: 45, music_smoothing: 35};
  const data = {...catalog, playback_tuning: true};
  const display = yaw => observe(tree, wave, null, {catalog: data, sessions: [session(wave)], change(info) {
    Object.assign(info.live_displays.find(d => d.id === tree), preferences, {front_yaw_deg: yaw});
  }});
  const destination = observe(space, null, music, {catalog: data, change(info) {
    info.light_targets = {...info.light_targets, spaces: [{...group, ...preferences}]};
  }});
  const angle = {tuning: {key: 'front_yaw_deg', value: 90}};
  const gain = {tuning: {key: 'music_sensitivity', value: 200}};
  const before = display(-25);
  assert.deepEqual(plain(ui.controlRequest(before, angle)), {method: 'POST',
    path: 'displays/display%3Atree/live/command', body: {front_yaw_deg: 90}});
  assert.deepEqual(plain(ui.controlRequest(destination, gain)), {method: 'PATCH',
    path: 'spaces/holiday/tuning', body: {revision: 'v1', music_sensitivity: 200}});
  const undo = ui.controlUndo(before, angle);
  assert(undo.matches(display(90)));
  assert.equal(undo.action.tuning.value, -25);
  assert.throws(() => ui.controlRequest(observe(tree), gain));
  assert.throws(() => ui.controlRequest(before, {tuning: {key: 'on', value: 1}}));
  let writes = 0;
  await assert.rejects(ui.runControl(before, angle, () => before, async () => display(45), () => writes++));
  await assert.rejects(ui.runControl(before, angle, () => destination, async () => before, () => writes++));
  assert.equal(writes, 0);
});

test('a guarded direct run never inherits the latest unrelated playback ID', () => {
  const direct = {...wave, effect: '3D: Spin', guard: 'opaque'};
  const unrelated = {...session(wave), target_id: 'device:lamp', device_ids: ['lamp'], session_id: 'latest'};
  const c = observe(tree, direct, null, {sessions: [unrelated]});
  assert.equal(c.editable, true);
  assert.deepEqual(plain(ui.controlRequest(c, {animation})), {method: 'POST',
    path: 'displays/display%3Atree/live/command',
    body: {effect: '3D: Rings', palette: 'Candy Cane', speed: 60, if_control: 'opaque'}});
  assert.deepEqual(plain(ui.controlRequest(c, {stop: true}).body), {targets: [{target_id: tree, if_control: 'opaque'}]});
  assert.throws(() => ui.controlRequest(observe(upper, direct), {stop: true}));
});

test('playback on the exact Space edits and stops in place, aliases remain locked', () => {
  const options = {sessions: [session(shared)]};
  const c = observe(space, shared, null, options);
  assert.deepEqual(plain(ui.controlRequest(c, {animation})), {method: 'PATCH', path: 'playback',
    body: {session_id: 'original', ...animation}});
  assert.deepEqual(plain(ui.controlRequest(c, {stop: true})), {method: 'DELETE', path: 'playback',
    body: {session_id: 'original'}});
  const member = observe(tree, shared, null, options);
  assert.equal(member.takeover, true);
  for (const action of [{animation}, {stop: true}, {light: {on: false}}]) {
    assert.throws(() => ui.controlRequest(member, action));
  }
});

test('only the exact external owner can release, retaining its original guard', () => {
  const c = observe(space, null, music);
  const member = observe(tree, null, music);
  assert.deepEqual(plain(ui.controlRequest(c, {take: true})), {path: 'control/take', method: 'POST',
    body: {target_id: space, control_session_id: 'audio', if_control: 'group'}});
  assert.throws(() => ui.controlRequest(member, {take: true}));
  assert.throws(() => ui.controlRequest(c, {light: {on: false}}));
  assert.equal(observe(tree, {...wave, phase: 'partial'}, ddp).canWrite, false);
});

test('waiting sessions reserve the outputs through silence and cannot become manual edits', () => {
  const reserved = {...session(shared), state: 'waiting', audio_requirement: 'required', inputs: {audio: 'sendspin'}};
  const c = observe(space, null, null, {sessions: [reserved]});
  assert.equal(c.free, false);
  assert.equal(c.editable, false);
  assert.equal(c.stop, true);
  assert.throws(() => ui.controlRequest(c, {animation}));
  assert.equal(ui.controlRequest(c, {stop: true}).body.session_id, 'original');
});

test('both takeover directions stop the exact run and recheck before starting', async () => {
  for (const [id, run] of [[tree, shared], [space, wave]]) {
    const before = observe(id, run, null, {sessions: [session(run)]});
    const after = observe(id);
    const calls = [];
    await ui.runControl(before, {takeover: true, animation}, () => before,
      async () => calls.length ? after : before, async r => calls.push(r));
    assert.deepEqual(calls.map(r => r.method), ['DELETE', 'POST']);
    assert.equal(calls[0].body.session_id, run.playback_id);
    assert.equal(calls[1].path, id === tree ? 'displays/display%3Atree/playback' : 'spaces/playback');
  }
});

test('ownership, membership or connection changes cannot replay a gesture or finish a stale review', async () => {
  const before = observe(tree, shared, null, {sessions: [session(shared)]});
  const replaced = observe(tree, wave);
  for (const next of [replaced, observe(tree, null, music), observe(tree, shared, null, {disconnect: true}),
    observe(tree, shared, null, {catalog: {...catalog, display_revision: 'd2'}})]) {
    const calls = [];
    await assert.rejects(ui.runControl(before, {takeover: true, animation}, () => before,
      async () => next, async r => calls.push(r)), /changed/);
    assert.equal(calls.length, 0);
  }
  const calls = [];
  await assert.rejects(ui.runControl(before, {takeover: true, animation}, () => before,
    async () => calls.length ? replaced : before, async r => calls.push(r)), /Previous playback stopped/);
  assert.equal(calls.length, 1);
  const changed = observe(tree, {...wave, guard: 'another'});
  await assert.rejects(ui.runControl(replaced, {light: {brightness: 4}}, () => replaced, async () => changed,
    async r => calls.push(r)), /changed/);
  assert.equal(calls.length, 1);
});

test('no output command for pending, stale membership or mismatched catalog', () => {
  const pending = observe(tree, wave, null, {change: i => { i.live_displays[0].state_pending = true; }});
  const stale = observe(tree, null, null, {catalog: {...catalog, revision: 'obsolete'}});
  const earlier = observe(space, {...shared, device_ids: strands});
  for (const c of [pending, stale, earlier]) {
    assert.equal(c.canWrite, false);
    assert.throws(() => ui.controlRequest(c, {light: {rgb: [1, 2, 3]}}));
  }
});

test('mixed brightness, Stop and takeover do not manufacture inverses', () => {
  const mixed = observe(tree, wave, null, {change: i => { i.live_displays[0].brightness = 1; }});
  const action = {light: {brightness: 50}};
  assert.equal(ui.controlUndo(mixed, action), null);
  const c = observe(tree, wave);
  assert.equal(ui.controlUndo(c, {stop: true}), null);
  assert.equal(ui.controlUndo(observe(tree), {takeover: true, animation}), null);
  const undo = ui.controlUndo(c, action);
  assert.equal(undo.action.light.brightness, 75);
  assert.equal(undo.matches(c), false);
  assert.equal(undo.matches({...c, brightness: 50}), true);
});

test('report incomplete writes, delayed deliveries and partial success on HTTP 200', () => {
  assert.match(ui.commandFailure({status: 502}, {members: {succeeded: ['A'], failed: ['B'], pending: ['C']}}),
    /succeeded · A.*failed · B.*pending · C/);
  assert.match(ui.commandFailure({ok: true}, {results: [{target_id: tree, status: 'stale'}]}), /stale/);
  assert.match(ui.commandFailure({status: 409}, {error: 'Device manually turned off'}), /Turn on/);
});

test('saved displays are selected by ID, use revisioned commands and reject incomplete coverage', () => {
  const id = 'display:fixed';
  const state = ui.createCurrentState();
  state.receive(snapshot());
  state.reconcile(null, {sessions: []});
  const data = {...catalog, displays: [{id, name: 'Area', device_ids: strands, primary: true,
    complete: true, source: 'saved'}]};
  state.setCatalog(data);
  assert.ok(state.primary.includes(id));
  const c = ui.currentControl(state, id, data);
  assert.equal(c.view.members.length, 2);
  assert.deepEqual(plain(ui.controlRequest(c, {light: {brightness: 7}})), {method: 'POST',
    path: 'displays/display%3Afixed/command', body: {brightness: 7, revision: 'd1'}});
  data.displays[0].complete = false;
  assert.throws(() => ui.controlRequest(ui.currentControl(state, id, data), {light: {on: false}}));
  state.setCatalog(catalog);
  assert.equal(state.describe(id), null);
});

test('destination edits preserve visibility, scope and style, with origin only for pulse', () => {
  const row = {id: space, devices: group.member_ids.map(id => ({id})), enabled: false, style, effect: 'Bass Pulse',
    origin_id: tree, speed_mps: 2};
  const data = {revision: 'music-v2', display_revision: 'd1', targets: [row],
    music_effects: ['Bass Pulse', '3D Spectrum'], effects: ['Bass Pulse', '3D Spectrum', animation.effect]};
  const response = ui.musicResponse(data, observe(space, wave));
  assert.deepEqual(plain(response.effects), data.music_effects);
  assert.throws(() => ui.musicRequest(response, animation, 'Bass Pulse'));
  assert.throws(() => ui.musicRequest(response, null, 'Bass Pulse'));
  const reactive = {effect: '3D Spectrum', style};
  assert.deepEqual(plain(ui.musicRequest(response, reactive, 'Bass Pulse')), {method: 'PUT',
    path: 'sendspin/targets', body: {id: space, enabled: false, revision: 'music-v2', ...reactive}});
  const pulse = ui.musicRequest(response, {effect: 'Bass Pulse', style}, 'Bass Pulse');
  assert.equal(pulse.body.speed_mps, 2);
  assert.equal(pulse.body.origin_id, tree);
  row.ignore_music = false;
  const off = ui.musicRequest(response, null, 'Bass Pulse');
  assert.deepEqual(plain(off.body), {...plain(pulse.body), ignore_music: true});
  row.ignore_music = true;
  const ignored = ui.musicResponse(data, observe(space, wave));
  assert.equal(ignored.effect, '');
  assert.deepEqual(plain(ui.musicRequest(ignored, {effect: 'Bass Pulse', style}, 'Bass Pulse').body),
    {...plain(pulse.body), ignore_music: false});
  Object.assign(row, {ignore_music: false, effect: animation.effect});
  const legacy = ui.musicResponse(data, observe(space, wave));
  assert.ok(legacy.legacy && !legacy.effect && !legacy.effects.includes(row.effect));
  assert.throws(() => ui.musicResponse(data, observe(tree)));
  assert.throws(() => ui.musicResponse({...data, display_revision: 'd2'}, observe(space)));
});
