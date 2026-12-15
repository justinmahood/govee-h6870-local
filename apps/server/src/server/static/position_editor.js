'use strict';

// Local drafts use frame indices for this revision only. The engine owns output bindings.
function createPositionEditor({ api, refresh, redraw }) {
  const el = name => document.getElementById('position' + name);
  const card = el('Editor'), picker = el('Light'), floor = el('Floor'), height = el('Height');
  const fields = ['X', 'Y', 'Z'].map(el);
  const axes = ['x', 'y', 'z'];
  let current = null;
  let drag = null;
  let index = 0;

  function message(text, problem = false) {
    el('Status').textContent = text;
    el('Status').classList.toggle('problem', problem);
  }

  function render(updateFields = true) {
    if (!current) return;
    const { leds, original, pending, conflict, map } = current;
    const stale = map.placement.stale;
    const locked = pending || conflict || stale;
    const point = leds[index];
    if (updateFields) fields.forEach((input, i) => { input.value = point[axes[i]]; });
    const invalid = fields.some(input => !input.validity.valid);
    height.value = point.z;
    picker.value = String(index);
    const dirty = leds.some((p, i) => axes.some(k => p[k] !== original[i][k]));
    current.dirty = dirty || invalid;
    fields.forEach(input => { input.disabled = locked; });
    height.disabled = locked;
    picker.disabled = pending || invalid;
    el('Next').disabled = pending || invalid || leds.length < 2;
    el('Save').disabled = locked || invalid || !dirty;
    el('Undo').disabled = pending || (!current.dirty && !conflict);
    el('Reset').disabled = pending || conflict || (!stale && map.source !== 'engine');
    el('Count').textContent = (index + 1) + ' / ' + leds.length;
    const counts = new Map();
    const spot = ({ x, y }) => x + ',' + y;
    for (const led of leds) counts.set(spot(led), (counts.get(spot(led)) || 0) + 1);
    const beside = counts.get(spot(point)) - 1;
    if (pending) message('Saving…');
    else if (conflict) message('The layout changed elsewhere. Discard edits to reload it.', true);
    else if (stale) message('Saved positions no longer match these outputs. Restore defaults to discard the incompatible layout.', true);
    else if (invalid) message('Use X and Y from −1 to 1, and height from 0 to 1.', true);
    else {
      const hint = beside ? ' · ' + beside + ' other ' + (beside === 1 ? 'light shares' : 'lights share') + ' this spot in top view' : '';
      message((dirty ? 'Unsaved changes' : 'Editing the engine layout only') + hint);
    }
    floor.setAttribute('aria-label', 'Top view. ' + map.placement.labels[index] +
      ' at X ' + point.x + ', Y ' + point.y + ', height ' + point.z);
    floor.replaceChildren();
    leds.forEach(({ x, y }, i) => {
      const dot = document.createElement('span');
      dot.className = 'position-dot' + (i === index ? ' active' : '');
      dot.style.left = ((x + 1) * 50) + '%';
      // Match the map and Designer cameras. Positive Y is nearest the front.
      dot.style.top = ((1 + y) * 50) + '%';
      dot.dataset.index = i;
      dot.textContent = i + 1;
      const count = counts.get(spot(leds[i]));
      if (count > 1) dot.dataset.count = count;
      floor.append(dot);
    });
    document.getElementById('mapTitle').textContent = dirty && !conflict ? '3D placement preview' : 'Current 3D LED Map';
    redraw();
  }

  function detach() {
    current = null;
    drag = null;
    card.hidden = true;
    document.getElementById('mapTitle').textContent = 'Current 3D LED Map';
  }

  function load(map, base) {
    const placement = map.placement;
    if (!placement) return detach();
    if (current?.base === base && current.map.placement.revision === placement.revision) {
      return; // A tab change or an unrelated update must not discard a draft.
    }
    if (current?.base === base && current.pending) {
      // A socket event can arrive before the PUT completes, even for another writer.
      current.incoming = placement.revision;
      return;
    }
    if (current?.base === base && current.dirty) {
      current.conflict = true;
      render();
      return;
    }
    index = current?.base === base ? Math.min(index, map.leds.length - 1) : 0;
    drag = null;
    current = { base, map, original: map.leds, leds: map.leds.map(p => ({ ...p })) };
    picker.replaceChildren();
    placement.labels.forEach((label, i) => picker.add(new Option((i + 1) + ' · ' + label, String(i))));
    card.hidden = false;
    render();
  }

  async function save(reset) {
    const edit = current;
    if (!edit || edit.pending || edit.conflict) return;
    if (reset && !window.confirm('Remove the saved positions for this display and restore driver defaults?')) return;
    const points = reset ? null : edit.leds.map(p => [p.x, p.y, p.z]);
    edit.pending = true;
    drag = null;
    render();
    try {
      const result = await api(edit.base + '/layout', { revision: edit.map.placement.revision, points }, 'PUT');
      if (current !== edit) return;
      if (result.error) throw new Error(result.error);
      edit.pending = edit.dirty = false;
      refresh(result);
      if (edit.incoming && edit.incoming !== result.placement.revision) refresh();
    } catch (err) {
      if (current !== edit) return;
      edit.pending = false;
      render();
      message(err.message, true);
      if (edit.incoming) refresh();
    }
  }

  picker.onchange = () => { index = picker.selectedIndex; render(); };
  el('Next').onclick = () => { index = (index + 1) % current.leds.length; render(); };
  fields.forEach((input, i) => {
    input.oninput = () => {
      if (input.validity.valid) current.leds[index][axes[i]] = input.valueAsNumber;
      render(false);
    };
  });
  height.oninput = () => {
    fields[2].value = height.value;
    current.leds[index].z = height.valueAsNumber;
    render(false);
  };
  function move(event) {
    if (event.pointerId !== drag || !current || fields[0].disabled) return;
    const rect = floor.getBoundingClientRect();
    const clamp = v => Math.max(-1, Math.min(1, Math.round(v * 100) / 100));
    current.leds[index].x = clamp(2 * (event.clientX - rect.left) / rect.width - 1);
    current.leds[index].y = clamp(2 * (event.clientY - rect.top) / rect.height - 1);
    render();
  }
  floor.onpointerdown = event => {
    if (!current || fields[0].disabled || picker.disabled || event.button !== 0 || !event.isPrimary) return;
    drag = event.pointerId;
    floor.setPointerCapture(drag);
    if (event.target.dataset.index !== undefined) {
      index = Number(event.target.dataset.index);
      render();
    } else move(event);
  };
  floor.onpointermove = move;
  floor.onlostpointercapture = () => { drag = null; };
  el('Save').onclick = () => save(false);
  el('Reset').onclick = () => save(true);
  el('Undo').onclick = () => {
    if (current.conflict) {
      detach();
      refresh();
      return;
    }
    current.leds = current.original.map(p => ({ ...p }));
    render();
  };

  function useDraft({ revision, channels }) {
    if (!current || current.dirty || current.pending || current.conflict || current.map.placement.stale ||
        current.map.placement.revision !== revision || !Array.isArray(channels) ||
        channels.length !== current.leds.length) return false;
    const next = current.leds.map(p => ({ ...p }));
    for (const [i, row] of channels.entries()) {
      if (row.index !== i) return false;
      if (row.point == null) continue;
      if (!Array.isArray(row.point) || row.point.length !== 3 || row.point.some((v, axis) =>
        !Number.isFinite(v) || v < (axis === 2 ? 0 : -1) || v > 1)) return false;
      axes.forEach((key, axis) => { next[i][key] = row.point[axis]; });
    }
    current.leds = next;
    index = Math.max(0, channels.findIndex(row => !row.point));
    render();
    return true;
  }

  return {
    load, useDraft,
    select(base) { if (base !== current?.base) detach(); },
    get dirty() { return current?.dirty && !current.pending; },
    get saving() { return !!current?.pending; },
    get preview() { return current && !current.conflict ? current.leds : null; },
    get selected() { return current && !current.conflict ? index : -1; },
  };
}
