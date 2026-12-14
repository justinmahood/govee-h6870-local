import test from 'node:test';
import assert from 'node:assert/strict';
import {
  installation,
  restorePreview,
  storedPreview,
  available,
  addFixtures,
  combine,
  separate,
  putAway,
  saveSpace,
  portsFor,
  endHolds,
} from './installation.js';

test('a single tree needs no space, and adding lights gives them independent settings', () => {
  const light = { look: { name: 'Aurora' } };
  const state = installation(light);
  assert.deepEqual(portsFor(state, state.home), [0, 11]);
  assert.deepEqual(addFixtures(state, [7, 7, 0, 6], light), ['p7', 'p6']);
  state.displays.p7.light.look.name = 'Embers';
  assert.equal(state.displays.tree.light.look.name, 'Aurora');
  assert.equal(state.displays.p6.light.look.name, 'Aurora');
  assert.deepEqual(portsFor(state, ['tree', 'p6']), [0, 11, 6]);
  assert.deepEqual(state.spaces, {});
});

test('legacy preview keeps named outputs and assigns every fixture exactly once', () => {
  const state = installation({}, { brightness: 77 }, { tree: 'Pine', hue: 'Walls' });
  assert.equal(state.displays.tree.name, 'Pine');
  assert.equal(state.displays.hue.name, 'Walls');
  assert.equal(state.displays.p7.light.brightness, 77);
  assert.equal(portsFor(state, Object.keys(state.displays)).length, 12);
  assert.deepEqual(available(state), []);
});

test('existing saved groups keep their identities, names and selection across the terminology change', () => {
  const saved = {
    displays: { tree: { ports: [0, 11] }, p7: { ports: [7] } },
    rooms: { r1: { name: 'Living room', ids: ['tree', 'p7'] } },
    home: 'r1',
    nextId: 2,
  };
  const state = restorePreview(saved);
  assert.equal(state.spaces[state.home].name, 'Living room');
  assert.deepEqual(portsFor(state, state.home), [0, 11, 7]);
  assert.deepEqual(storedPreview(state), saved);
  saveSpace(state, ['tree', 'p7'], 'Front yard', state.home, 'outdoor');
  const restored = restorePreview(storedPreview(state));
  saveSpace(restored, ['p7', 'tree'], 'Holiday lights', restored.home);
  assert.equal(restored.spaces.r1.backdrop, 'outdoor');
  assert.deepEqual(portsFor(restored, 'r1'), [7, 0, 11]);
});

test('saved space membership follows grouping, splitting and removing displays', () => {
  const state = installation({});
  const group = addFixtures(state, [7, 6], {});
  const yard = saveSpace(state, ['tree', ...group], 'Front yard');
  const pair = saveSpace(state, group, 'Lamps');
  state.home = pair;
  const joined = combine(state, group, 'Two lamps');
  assert.deepEqual(state.spaces[yard].ids, ['tree', joined]);
  assert.equal(state.spaces[pair], undefined);
  assert.equal(state.home, joined);
  assert.deepEqual(separate(state, joined), group);
  assert.deepEqual(portsFor(state, yard), [0, 11, 7, 6]);
  putAway(state, 'p7');
  putAway(state, 'p6');
  assert.equal(state.home, 'tree');
  assert.deepEqual(state.spaces, {});
  assert.throws(() => saveSpace(state, ['tree'], 'Invalid'));
});

test('an override releases only on the selected event, time or manual rejoin', () => {
  const holds = {
    1: { duration: 'effect' },
    2: { duration: 'effect' },
    3: { duration: '15', until: 1000 },
    4: { duration: 'manual' },
  };
  endHolds(holds, [1, 3, 4], 900);
  assert.deepEqual(Object.keys(holds), ['2', '3', '4']);
  endHolds(holds, [], 1000);
  assert.deepEqual(Object.keys(holds), ['2', '4']);
});
