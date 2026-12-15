'use strict';

// Start with an editable row in tap order. The Bridge never supplies geometry.
function pointRow(outputs) {
  const points = outputs.map((_, i) => [2 * i / Math.max(1, outputs.length - 1) - 1, 0, 0.5]);
  return {kind: 'cloud', outputs, points};
}

// Enumerating a provider never enrolls its lights. Keep the driver inventory
// separate from saved displays so a retry can finish a partially saved batch.
async function setupLightPicker(request, refresh) {
  const el = id => document.getElementById(id);
  const picker = el('lightPicker'), list = el('lightChoices'), filter = el('lightFilter');
  const message = el('lightMessage'), apply = el('addChosen'), combine = el('asDisplay');
  const name = el('lightDisplayName'), close = el('closeLights');
  let providers;
  try {
    const { drivers } = await request('drivers');
    providers = drivers?.filter(d => d.selectable);
  } catch { return; } // The advanced add form remains usable without a catalog.
  if (!providers?.length) return;

  let loading, saving = false, changed = false;
  let selected = new Map(), provider;
  const order = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  function update() {
    const count = selected.size;
    el('lightCombine').hidden = count < 2;
    if (count < 2) combine.checked = false;
    name.hidden = !combine.checked;
    apply.disabled = saving || !count || (combine.checked && !name.value.trim());
    apply.textContent = saving ? 'Adding…' : combine.checked ? 'Create display' :
      count ? 'Add ' + count + (count === 1 ? ' light' : ' lights') : 'Add lights';
  }
  function search() {
    const value = filter.value.trim().toLocaleLowerCase();
    let found = false;
    for (const row of list.children) {
      const label = (row.querySelector('span')?.textContent || '').toLocaleLowerCase();
      row.hidden = !label.includes(value);
      if (!row.hidden) found = true;
    }
    message.textContent = found ? '' : 'No lights match your search.';
  }
  async function load(driver) {
    loading?.abort();
    const token = loading = new AbortController();
    provider = driver.name;
    list.replaceChildren();
    selected.clear();
    filter.hidden = true;
    filter.value = name.value = '';
    message.textContent = 'Looking for lights…';
    update();
    try {
      const [reply, inventory] = await Promise.all([
        request('drivers/' + encodeURIComponent(provider) + '/candidates', null, 'GET', token.signal),
        request('devices', null, 'GET', token.signal),
      ]);
      if (token.signal.aborted) return;
      const added = new Set(inventory.devices.map(d => d.id));
      const rows = reply.candidates.sort((a,b) => Number(added.has(a.device_id)) - Number(added.has(b.device_id)) ||
        order.compare(a.name, b.name));
      for (const candidate of rows) {
        const { device_id, name } = candidate;
        const row = document.createElement('label');
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.disabled = box.checked = added.has(device_id);
        box.onchange = () => {
          if (box.checked) selected.set(device_id, candidate);
          else selected.delete(device_id);
          update();
        };
        const title = document.createElement('span');
        title.textContent = name;
        row.append(box, title);
        if (box.disabled) {
          const note = document.createElement('small');
          note.textContent = 'Added';
          row.append(note);
        }
        list.append(row);
      }
      filter.hidden = rows.length < 6;
      message.textContent = rows.length ? 'Only lights that support live effects are shown.' : 'No compatible lights found.';
    } catch (error) {
      if (!token.signal.aborted) message.textContent = error.message + ' Choose the source to retry.';
    }
  }
  for (const driver of providers) {
    const button = document.createElement('button');
    button.textContent = driver.label;
    button.onclick = () => { if (!saving) load(driver); };
    el('lightSources').append(button);
  }
  function open(event) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    picker.showModal();
    load(providers[0]);
  }
  for (const id of ['addLights', 'setupStart']) {
    el(id).onclick = open;
    el(id).setAttribute('aria-haspopup', 'dialog');
  }
  const url = new URL(location.href);
  const initial = providers.find(driver => driver.name === url.searchParams.get('add'));
  if (initial) {
    url.searchParams.delete('add');
    history.replaceState(null, '', url);
    picker.showModal();
    load(initial);
  }
  close.onclick = () => picker.close();
  picker.oncancel = event => { if (saving) event.preventDefault(); };
  picker.onclose = () => {
    loading?.abort();
    if (changed) {
      changed = false;
      refresh();
    }
  };
  filter.oninput = search;
  name.oninput = combine.onchange = update;
  apply.onclick = async () => {
    if (saving || apply.disabled) return;
    saving = close.disabled = true;
    for (const child of picker.children) child.inert = true;
    picker.classList.add('saving');
    update();
    const batch = [...selected.values()];
    try {
      const current = new Set((await request('devices')).devices.map(d => d.id));
      for (const row of batch) {
        if (current.has(row.device_id)) continue;
        await request('devices', { driver: provider, device_id: row.device_id, name: row.name });
        changed = true;
      }
      if (combine.checked) {
        const catalog = await request('displays');
        const outputs = batch.map(row => {
          const device = catalog.devices.find(d => d.device_id === row.device_id);
          if (device?.outputs.length !== 1) throw Error('Check your lights before combining.');
          return device.outputs[0];
        });
        await request('displays', { revision: catalog.revision, name: name.value.trim(), ...pointRow(outputs) });
      }
      changed = true;
      picker.close();
    } catch (error) {
      message.textContent = (changed ? 'Some lights were added. ' : '') + error.message + ' You can retry.';
    } finally {
      saving = close.disabled = false;
      for (const child of picker.children) child.inert = false;
      picker.classList.remove('saving');
      update();
    }
  };
}
