// Fixture numbers 1–10 match the Hue snapshot. The two strands share a tree placement.
export const fixtures = [
  'Strand 1',
  'Window light',
  'Gallery light',
  'Corner light',
  'Wall light',
  'Plant light',
  'Table lamp',
  'Reading lamp',
  'Sofa light',
  'Floor light',
  'Shelf light',
  'Strand 2',
];
export const isStrand = (p) => p === 0 || p === 11;
export const isTree = (ports) => ports.every(isStrand);
export const positionOf = (p) => (isStrand(p) ? 0 : p);
export const clone = (value) => JSON.parse(JSON.stringify(value));

export function installation(tree, hue, names = {}) {
  const displays = {
    tree: {
      name: names.tree && names.tree !== 'Tree' ? names.tree : 'Christmas tree',
      ports: [0, 11],
      light: tree,
    },
  };
  if (hue) {
    // Keep every existing channel, including the original display name and effect.
    displays.p7 = { name: fixtures[7], ports: [7], light: clone(hue) };
    displays.p6 = { name: fixtures[6], ports: [6], light: clone(hue) };
    displays.hue = { name: names.hue || 'Accent lights', ports: [1, 2, 3, 4, 5, 8, 9, 10], light: clone(hue) };
  }
  return { displays, rooms: {}, home: 'tree', nextId: 1 };
}

// A transient selection is an array of display IDs. Only named rooms and single
// displays have a stable identity, so a one-off selection never creates a room.
export const members = (state, target) =>
  Array.isArray(target) ? target : (state.rooms[target]?.ids ?? [target]);
export const selection = (ids) => (ids.length === 1 ? ids[0] : ids);
export const portsFor = (state, target) => members(state, target).flatMap((id) => state.displays[id].ports);
export function available(state) {
  const assigned = new Set(Object.values(state.displays).flatMap((d) => d.ports));
  return fixtures.map((_, i) => i).filter((i) => !assigned.has(i));
}
export function addFixtures(state, ports, light) {
  const free = available(state);
  const ids = [];
  for (const p of new Set(ports)) {
    if (!free.includes(p)) continue;
    const id = 'p' + p;
    state.displays[id] = { name: fixtures[p], ports: [p], light: clone(light) };
    ids.push(id);
  }
  return ids;
}
export function saveRoom(state, ids, name, id = 'r' + state.nextId++) {
  if (new Set(ids).size < 2 || ids.some((k) => !state.displays[k])) throw Error('Choose two or more displays');
  state.rooms[id] = { name, ids: [...new Set(ids)] };
  return id;
}

// Replace the relevant room members as a unit. Every output keeps exactly one owner.
function replace(state, oldIds, newIds) {
  for (const id of oldIds) delete state.displays[id];
  for (const [id, room] of Object.entries(state.rooms)) {
    room.ids = [...new Set(room.ids.flatMap((k) => (oldIds.includes(k) ? newIds : [k])))];
    if (room.ids.length < 2) delete state.rooms[id];
  }
  if (!state.displays[state.home] && !state.rooms[state.home])
    state.home = newIds[0] ?? Object.keys(state.displays)[0];
}
export function combine(state, ids, name) {
  const id = 'd' + state.nextId++;
  state.displays[id] = { name, ports: portsFor(state, ids), light: clone(state.displays[ids[0]].light) };
  replace(state, ids, [id]);
  return id;
}
export function separate(state, id) {
  const { ports, light } = state.displays[id];
  const ids = ports.map((p) => {
    const key = 'p' + p;
    state.displays[key] = { name: fixtures[p], ports: [p], light: clone(light) };
    return key;
  });
  replace(state, [id], ids);
  return ids;
}
export function putAway(state, id) {
  if (Object.keys(state.displays).length < 2) return;
  replace(state, [id], []);
}
export function endHolds(holds, ports, now = Date.now()) {
  for (const [p, hold] of Object.entries(holds)) {
    if ((hold.until && hold.until <= now) || (hold.duration === 'effect' && ports.includes(Number(p))))
      delete holds[p];
  }
}
