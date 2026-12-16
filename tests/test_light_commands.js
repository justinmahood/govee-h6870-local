'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const browser = vm.createContext({});
vm.runInContext(fs.readFileSync(require.resolve('../apps/server/src/server/static/control.js'), 'utf8'), browser);
const script = require.resolve('../apps/server/src/server/static/light_commands.js');
vm.runInContext(fs.readFileSync(script, 'utf8'), browser);

function setup() {
  const view = { selected: 'pair', alert: '', brightness: 30 };
  const commands = browser.createLightCommands({
    selected: () => view.selected,
    post: (path, data) => view.post(path, data),
    showMessage: (message, reclaimed) => { view.alert = message; view.reclaimed = reclaimed; },
    restoreControls: () => { view.brightness = 80; },
  });
  return { ...commands, view };
}

test('reclaim feedback survives a redraw but expires on reselection or a newer command', async () => {
  const { takeControl, send, view, updateTargets } = setup();
  const data = { target_id: 'pair', control_session_id: 'music', if_control: 'observed' };
  view.post = async (path, body) => {
    assert.equal(path, './api/control/take');
    assert.equal(body, data);
    return { local: 'reclaimed', departure: 'unconfirmed' };
  };
  await takeControl(data);
  updateTargets(['pair']);
  assert.match(view.alert, /confirm departure/);
  assert.equal(view.reclaimed, true);
  updateTargets(['pair'], 'new-music');
  assert.equal(view.alert, '');
  let finish;
  view.post = () => new Promise(resolve => { finish = resolve; });
  const pending = takeControl(data);
  view.post = async () => ({ error: 'Power failed' });
  await send({ on: false });
  finish({ local: 'reclaimed', departure: 'confirmed' });
  await pending;
  updateTargets(['pair']);
  assert.equal(view.alert, 'Power failed');
  assert.equal(view.reclaimed, false);
});

test('rejection restores the selected controls and retry clears the message', async () => {
  const { send, view } = setup();
  view.post = async () => ({ error: 'Failed on left' });
  await send({ brightness: 30 });
  assert.equal(view.alert, 'Failed on left');
  assert.equal(view.brightness, 80);
  view.post = async () => ({ display: {} });
  await send({ brightness: 30 });
  assert.equal(view.alert, '');
});

test('network and malformed response errors both restore controls', async () => {
  for (const error of [new TypeError('offline'), new SyntaxError('bad JSON')]) {
    const { send, view } = setup();
    view.post = async () => { throw error; };
    await send({ brightness: 30 });
    assert.match(view.alert, /connection/);
    assert.equal(view.brightness, 80);
  }
});

test('late rejection cannot overwrite a newer success or a recreated target', async () => {
  for (const recreate of [true, false]) {
    const { send, view, updateTargets } = setup();
    let finish;
    view.post = () => new Promise(resolve => { finish = resolve; });
    const pending = send({ on: false });
    if (recreate) {
      updateTargets([]);
      updateTargets(['pair']);
    } else {
      view.post = async () => ({ display: {} });
      await send({ on: true });
    }
    finish({ error: 'outdated' });
    await pending;
    updateTargets(['pair']);
    assert.equal(view.alert, '');
    assert.equal(view.brightness, 30);
  }
});

test('a reply for a different target stays scoped and disappears on deletion', async () => {
  const { send, view, updateTargets } = setup();
  view.post = async () => ({ error: 'Rejected' });
  const pending = send({ on: false });
  view.selected = 'left';
  await pending;
  assert.equal(view.alert, '');
  assert.equal(view.brightness, 30);
  view.selected = 'pair';
  updateTargets(['pair', 'left']);
  assert.equal(view.alert, 'Rejected');
  updateTargets(['left']);
  updateTargets(['pair', 'left']);
  assert.equal(view.alert, '');
});
