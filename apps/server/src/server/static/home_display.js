'use strict';

// Keep the draft independent of the display selected for playback.
function createDisplayEditor(request, refresh, canScan) {
  const get = id => document.getElementById(id);
  const dialog = get('displayEditor'), fields = get('displayFields'), message = get('displayMessage');
  const name = get('assemblyName'), list = get('assemblyLights'), order = get('assemblyOrder');
  const save = get('saveAssembly'), remove = get('deleteAssembly'), close = get('closeDisplay');
  const map = get('mapAssembly'), reload = get('reloadDisplay'), positions = get('assemblyOffsets');
  let catalog, item, devices, ids, offsets, editing, busy = false, generation = 0;

  function pointsOnly() {
    return !item && ids.every(id => devices.get(id)?.outputs.length === 1);
  }

  function validate() {
    const original = item?.assembly.device_ids;
    const sameOrder = original && original.length === ids.length && ids.every((id, i) => original[i] === id);
    const sameLights = original && original.length === ids.length && ids.every(id => original.includes(id));
    const scanned = !!item?.has_joint_camera_map;
    order.querySelector('[value="joint_camera_map"]').hidden = !scanned;
    order.querySelector('[value="joint_camera_map"]').disabled = !sameOrder;
    const needsLayout = order.value === 'joint_camera_map' && !sameOrder;
    const missing = ids.some(id => !devices.has(id));
    map.hidden = !sameOrder || missing || !(scanned || ids.every(canScan));
    const duplicate = !sameLights && catalog.items.find(d => d.id !== editing && d.complete && d.source !== 'device' &&
      d.device_ids.length === ids.length && d.device_ids.every(id => ids.includes(id)));
    let hint = '';
    if (missing) hint = 'Remove missing lights before saving.';
    else if (needsLayout) hint = 'The scan needs the original lights in order. Restore them or choose another layout.';
    else if (duplicate) hint = 'These lights already form ' + duplicate.name + '. Edit that display in Setup.';
    else if (scanned && !sameOrder) hint = 'Changing the lights or their order disconnects the current camera scan.';
    else if (pointsOnly() && ids.length) hint = 'Lights start in a row, from left to right.';
    else if (item && order.value === 'joint_camera_map') hint = 'Using the saved camera scan.';
    get('assemblyHint').textContent = hint;
    get('arrangementField').hidden = pointsOnly();
    const custom = ids.some(id => offsets.has(id));
    positions.hidden = pointsOnly() || !ids.length || order.value === 'joint_camera_map' ||
      (order.value !== 'side_by_side' && !custom);
    get('resetAssemblyOffsets').hidden = !custom;
    save.disabled = busy || !name.value.trim() || ids.length < (item ? 1 : 2) || missing ||
      needsLayout || !!duplicate;
  }

  function render() {
    for (const button of list.children) {
      const i = ids.indexOf(button.dataset.id);
      button.setAttribute('aria-pressed', String(i >= 0));
      button.lastChild.textContent = i < 0 ? '+' : String(i + 1);
    }
    // Automatic side-by-side positions follow ordering until explicitly edited.
    const box = positions.querySelector('div');
    box.replaceChildren();
    if (pointsOnly()) return validate();
    ids.forEach((id, i) => {
      const row = document.createElement('div');
      row.toggleAttribute('data-custom', offsets.has(id));
      const label = document.createElement('strong');
      label.textContent = devices.get(id)?.name || 'Missing light';
      row.append(label);
      const x = order.value === 'side_by_side' ? Number(((i - (ids.length - 1) / 2) * 2.2).toFixed(3)) : 0;
      const initial = offsets.get(id) || [x, 0, 0];
      for (const [axis, text] of ['X', 'Y', 'Z'].entries()) {
        const field = document.createElement('label'), input = document.createElement('input');
        Object.assign(input, {type: 'number', min: '-20', max: '20', step: 'any', required: true, value: initial[axis]});
        input.oninput = () => {
          const values = Array.from(row.querySelectorAll('input'), node => node.valueAsNumber);
          offsets.set(id, values);
          row.setAttribute('data-custom', '');
          get('resetAssemblyOffsets').hidden = false;
        };
        field.append(text, input);
        row.append(field);
      }
      box.append(row);
    });
    validate();
  }

  function showError(error) {
    message.textContent = error.message;
    if (error?.status === 404) {
      fields.disabled = reload.hidden = map.hidden = true;
      refresh();
    } else if (error?.status === 409 || fields.hidden) {
      fields.disabled = true;
      reload.hidden = false;
    }
    dialog.scrollTop = 0;
  }

  async function open(id = null) {
    if (busy) return;
    const version = ++generation;
    editing = id;
    get('displayTitle').textContent = id ? 'Edit display' : 'New display';
    fields.hidden = reload.hidden = true;
    get('displayPixels').hidden = !!id;
    message.textContent = 'Loading lights…';
    if (!dialog.open) dialog.showModal();
    try {
      const result = await request('displays');
      if (generation !== version || !dialog.open) return;
      catalog = result;
      item = catalog.items.find(d => d.id === id);
      if (id && !item?.assembly) throw Object.assign(Error('This display is no longer available.'), {status: 404});
      devices = new Map(catalog.devices.map(d => [d.device_id, d]));
      ids = [...(item?.assembly.device_ids || [])];
      offsets = new Map(Object.entries(item?.assembly.offsets || {}));
      name.value = item?.name || '';
      order.value = item?.assembly.arrangement || 'side_by_side';
      positions.open = false;
      remove.hidden = !item;
      if (item) map.href = document.body.dataset.workspace ?
        workspacePath('mapper', new URLSearchParams(location.search).get('target'), id) :
        './advanced?target=' + encodeURIComponent(id) + '#mapper';
      list.replaceChildren();
      for (const key of new Set([...ids, ...devices.keys()])) {
        const button = document.createElement('button'), index = document.createElement('b');
        button.dataset.id = key;
        button.append(devices.get(key)?.name || 'Missing light', index);
        button.onclick = () => {
          if (ids.includes(key)) ids = ids.filter(k => k !== key);
          else ids.push(key);
          render();
        };
        list.append(button);
      }
      fields.disabled = fields.hidden = false;
      message.textContent = devices.size < 2 && !item ? 'Add at least two lights to combine them.' : '';
      render();
      dialog.scrollTop = 0;
    } catch (error) {
      if (generation === version && dialog.open) showError(error);
    }
  }

  async function commit(deleting) {
    if (busy || fields.disabled || (!deleting && save.disabled)) return;
    if (deleting && (!item || !window.confirm('Delete “' + item.name + '”? Its lights stay registered. Spaces and automations using this display will need updating.'))) return;
    const data = { revision: catalog.revision };
    if (!deleting) {
      data.name = name.value.trim();
      if (pointsOnly()) {
        Object.assign(data, pointRow(ids.map(id => devices.get(id).outputs[0])));
      } else {
        // Only explicit offsets are sent. Automatic positions may exceed ±20.
        let invalid = positions.querySelector('[data-custom] input:invalid');
        if (invalid) {
          if (order.value === 'joint_camera_map') {
            order.value = 'side_by_side';
            render();
            invalid = positions.querySelector('[data-custom] input:invalid');
          }
          positions.open = true;
          invalid?.reportValidity();
          return;
        }
        data.assembly = {device_ids: ids, arrangement: order.value,
          offsets: Object.fromEntries(ids.filter(id => offsets.has(id)).map(id => [id, offsets.get(id)]))};
      }
    }
    close.disabled = fields.disabled = map.inert = get('displayPixels').inert = busy = true;
    dialog.classList.toggle('saving', true);
    message.textContent = deleting ? 'Deleting…' : 'Saving…';
    try {
      const path = 'displays' + (item ? '/' + encodeURIComponent(editing) : '');
      await request(path, data, deleting ? 'DELETE' : item ? 'PUT' : 'POST');
      dialog.close();
      await refresh();
    } catch (error) {
      fields.disabled = false;
      showError(error);
    } finally {
      close.disabled = map.inert = get('displayPixels').inert = busy = false;
      dialog.classList.toggle('saving', false);
    }
  }

  dialog.oncancel = event => { if (busy) event.preventDefault(); };
  get('combineLights').onclick = () => open();
  close.onclick = () => dialog.close();
  reload.onclick = () => open(editing);
  name.oninput = validate;
  order.onchange = render;
  get('resetAssemblyOffsets').onclick = () => { offsets.clear(); render(); };
  save.onclick = () => commit(false);
  remove.onclick = () => commit(true);
  return open;
}
