'use strict';

async function workspaceRequest(path, body, method = 'POST', signal, binary = false) {
  const options = {cache: 'no-store', signal};
  if (body != null) Object.assign(options, {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const result = await fetch('./api/' + path, options);
  if (!result.ok) {
    const message = await result.json().catch(() => ({}));
    const error = new Error(message.error || 'Request failed (' + result.status + ')');
    error.status = result.status;
    throw error;
  }
  return binary ? new Uint8Array(await result.arrayBuffer()) : result.json();
}

function createWorkspaceMaps(get, element, select, refresh) {
  const status = get('inventoryStatus');
  let data, devices = [], choices, generation = 0, target, initialized = false;
  const href = (page, focus, action) => workspacePath(page, target, focus, action);
  const placement = createHomeLayout(workspaceRequest, reload, configure);
  const display = createDisplayEditor(workspaceRequest, reload, id =>
    devices.find(d => d.id === id)?.capabilities?.calibration_pixel_count > 0);

  async function configure(item, returnTo) {
    try {
      if (item.assembly) return display(item.id);
      if (item.space) {
        const layout = await workspaceRequest('spaces/preview', {revision: data.revision, space_id: item.id});
        if (layout.outputs.some(o => o.selected !== o.total)) throw new Error('Space scanning needs every light on each device.');
        const editable = new Set(devices.filter(d => d.layout_revision).map(d => d.id));
        placement.openSpace({space: item, layout, revision: data.revision, choices, editable});
      } else {
        const device = devices.find(d => d.id === item.device_ids[0]);
        if (!device?.layout_revision) throw new Error('Reload this device to check its light positions.');
        placement.openDevice(device, returnTo);
      }
    } catch (error) {
      status.textContent = error.message;
      status.scrollIntoView({block: 'center'});
    }
  }

  function entry(container, item, subtitle, actions) {
    const row = element('div', '', 'inventory-row');
    const label = element('div');
    label.append(element('strong', item.name), element('small', subtitle));
    const links = element('div');
    for (const [name, action] of actions) {
      if (!action) continue;
      const link = element(typeof action === 'string' ? 'a' : 'button', name);
      if (typeof action === 'string') link.href = action;
      else link.onclick = action;
      link.setAttribute('aria-label', name + ' · ' + item.name);
      links.append(link);
    }
    row.append(label, links);
    get(container).append(row);
  }

  function draw() {
    for (const key of ['displayList', 'spaceList', 'deviceList']) get(key).replaceChildren();
    const displays = data.displays.filter(d => d.primary || d.source !== 'device');
    const count = (n, label) => n + ' ' + label + (n === 1 ? '' : 's');
    status.textContent = [count(displays.length, 'display'), count(data.spaces.length, 'Space'),
      count(devices.length, 'device')].join(' · ');
    for (const item of displays) {
      const device = item.source === 'device' && devices.find(d => d.id === item.device_ids[0]);
      const fixed = item.source === 'saved';
      const edit = item.assembly ? () => configure(item) : fixed && href('displays', item.id);
      const map = device?.layout_revision ? () => configure(item) : !fixed && href('mapper', item.id);
      entry('displayList', item, count(item.count, 'light') + ' · ' + (item.missing ? 'Missing outputs' :
        item.assembly ? item.device_ids.length + ' strands' : fixed ? 'Saved layout' : 'Single device'), [
        ['Edit', edit], ['Map', map], ['Control', () => select(item.id)]]);
    }
    for (const space of data.spaces) {
      const item = choices.get('space:' + space.id);
      entry('spaceList', item, item.issue || item.ids.map(id => choices.get(id)?.name || 'Unavailable').join(' · '),
        [['Arrange', href('spaces', item.key)], ['Scan', !item.issue && (() => configure(item))],
          ['Control', !item.issue && (() => select(item.key))]]);
    }
    for (const device of devices) {
      const key = 'device:' + device.id;
      const item = choices.get(key);
      const map = item && device.layout_revision ? () => configure(item) : href('mapper', key);
      entry('deviceList', device, [device.sku || device.driver, device.reachable === false ? 'Offline' :
        device.has_camera_map ? 'Camera map' : device.display_type].filter(Boolean).join(' · '),
      [['Map', map], ['Inputs', href('inputs', key)], ['Details', href('devices', key)]]);
    }
    if (!displays.length) get('displayList').textContent = 'Add lights, then choose which belong together.';
    if (!data.spaces.length) get('spaceList').textContent = 'No saved Spaces yet.';
  }

  async function load(id) {
    target = id;
    const version = ++generation;
    // The display editor owns the New display action.
    get('newSpace').href = href('new-space');
    get('addLights').href = get('setupStart').href = get('otherDevices').href = href('devices', null, 'add');
    get('pixelBuilder').href = get('displayPixels').href = href('displays');
    get('manageDevices').href = href('devices');
    get('inputSettings').href = href('inputs');
    get('destinations').href = href('destinations');
    get('sessions').href = href('playback');
    try {
      if (!initialized) {
        initialized = true;
        setupLightPicker(workspaceRequest, reload);
      }
      const [catalog, info] = await Promise.all(['spaces', 'devices'].map(p => readCurrent(p, AbortSignal.timeout(9000))));
      if (version !== generation) return;
      data = catalog;
      devices = info.devices;
      choices = new Map(data.displays.map(d => [d.id, {...d, key: d.id, ids: [d.id]}]));
      for (const s of data.spaces) {
        const key = 'space:' + s.id;
        choices.set(key, {...s, key, space: true, ids: s.display_ids});
      }
      placement.sync(devices);
      draw();
    } catch (error) {
      if (version === generation) status.textContent = error.message;
    }
  }

  async function reload(returnTo) {
    refresh();
    await load(target);
    if (returnTo && choices?.has(returnTo)) configure(choices.get(returnTo));
  }
  return load;
}
