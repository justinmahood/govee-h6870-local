'use strict';

// Match SpaceTransform.place for the saved map. This is independent of the
// pinned geometry of a running effect. Never request a rendered preview here.
function placeCurrent(points, placement, index, total) {
  const {position = [(index - (total - 1) / 2) * 2.5, 0, points.length === 1 ? 1 : 0],
    rotation = [0, 0, 0], scale = [1, 1, 1], mirror_depth = false} = placement || {};
  const [ox, oy, oz] = [0, 1, 2].map(i => {
    let min = Infinity, max = -Infinity;
    for (const point of points) {
      min = Math.min(min, point[i]);
      max = Math.max(max, point[i]);
    }
    return i === 2 ? min : (min + max) / 2;
  });
  const angles = rotation.map(angle => angle * Math.PI / 180);
  const [cx, cy, cz] = angles.map(Math.cos);
  const [sx, sy, sz] = angles.map(Math.sin);
  return points.map(([x, y, z]) => {
    x = (x - ox) * scale[0];
    y = (y - oy) * scale[1] * (mirror_depth ? -1 : 1);
    z = (z - oz) * scale[2];
    [y, z] = [y * cx - z * sx, y * sx + z * cx];
    [x, z] = [x * cy + z * sy, z * cy - x * sy];
    return [x * cz - y * sz + position[0], x * sz + y * cz + position[1], z + position[2]];
  });
}

function currentLayout(view, catalog, spaces) {
  const group = spaces?.spaces.find(s => 'space:' + s.id === view.id);
  if (view.space && (!group || group.issue || catalog.revision !== spaces.display_revision)) return null;
  const ids = group ? group.display_ids : [view.id];
  const definitions = new Map([...catalog.devices, ...catalog.displays].map(d => [d.id, d]));
  const points = [], members = [], outputs = [];
  for (const [index, id] of ids.entries()) {
    const d = definitions.get(id);
    if (!d?.points.length) return null;
    members.push({start: points.length, count: d.points.length});
    const samples = group ? placeCurrent(d.points, group.placements[id], index, ids.length) : d.points;
    for (const p of samples) points.push(p);
    for (const key of d.outputs) outputs.push(key);
  }

  // Join opaque output keys, never assume adjacent points are the same strand.
  const slots = new Map();
  const devices = view.members.map(m => m.row);
  // Each virtual device has a separate frame endpoint. Keep large installations
  // on the static map instead of opening an unbounded number of polling loops.
  const virtual = devices.length <= 4 && devices.every(row => row?.driver === 'virtual');
  if (virtual) {
    for (const [i, row] of devices.entries()) {
      const keys = definitions.get(row.id)?.outputs || [];
      keys.forEach((key, n) => {
        if (key) slots.set(key, [i, row.reverse ? keys.length - n - 1 : n]);
      });
    }
  }
  const routes = outputs.map(key => slots.get(key));
  return {points, members, devices, routes: routes.length === points.length && routes.every(Boolean) ? routes : null};
}

function createCurrentStage(canvas, reset, evidence) {
  const stage = createHomeStage(canvas, null, reset);
  let key, request, timer, layout;

  function geometry() {
    stage.show(null, 0, [141, 139, 245]);
    evidence.textContent = 'Saved layout';
  }

  async function sample(signal) {
    try {
      const frames = await Promise.all(layout.devices.map(row =>
        readCurrent('devices/' + encodeURIComponent(row.local_id) + '/frame', signal)));
      if (signal.aborted) return;
      const bytes = new Uint8Array(3 * layout.points.length);
      layout.routes.forEach(([index, pixel], n) => {
        const frame = frames[index];
        if (frame.id !== layout.devices[index].local_id || frame.pixels[pixel]?.length !== 3) {
          throw new Error('Output map changed');
        }
        bytes.set(frame.pixels[pixel], n * 3);
      });
      stage.show(bytes, 0, null);
      evidence.textContent = 'Virtual output';
    } catch {
      if (!signal.aborted) geometry();
    }
    if (!signal.aborted) timer = setTimeout(() => sample(signal), 150);
  }

  async function show(view, revision, refresh = false) {
    const next = view && !document.hidden ? JSON.stringify([view.id, revision,
      view.members.map(m => [m.id, m.row?.driver, m.row?.reverse])]) : null;
    if (!refresh && key === next) return;
    clearTimeout(timer);
    request?.abort();
    key = next;
    canvas.style.visibility = 'hidden';
    reset.hidden = true;
    if (!next) return;
    request = new AbortController();
    const {signal} = request;
    evidence.textContent = 'Loading layout…';
    try {
      const [catalog, spaces] = await Promise.all([
        readCurrent('displays', signal), view.space ? readCurrent('spaces', signal) : null,
      ]);
      if (signal.aborted) return;
      layout = currentLayout(view, catalog, spaces);
      if (!layout || (spaces && spaces.revision !== revision)) throw new Error('Layout changed');
      canvas.style.visibility = '';
      reset.hidden = false;
      stage.layout(layout.points, layout.members);
      geometry();
      if (layout.routes && !matchMedia('(prefers-reduced-motion: reduce)').matches) sample(signal);
    } catch {
      if (!signal.aborted) evidence.textContent = 'Layout unavailable';
    }
  }
  return show;
}
