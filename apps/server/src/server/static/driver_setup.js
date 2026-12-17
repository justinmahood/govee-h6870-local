'use strict';

// Registration fields describe the driver. Capabilities are specific to a
// device and only become available after the factory opens it.
function createDriverSetup({ post, registered }) {
  const byId = id => document.getElementById(id);
  const form = byId('driverSetup');
  const controls = byId('driverControls');
  const picker = byId('addDriver');
  const inputs = byId('driverFields');
  const status = byId('addDevStatus');
  const legacy = [
    { name: 'h6870', label: 'H6870 LAN', discoverable: true, options: [],
      fields: [{ name: 'ip', label: 'LAN IPv4 address', kind: 'string', required: true }] },
    { name: 'virtual', label: 'Virtual RGB', discoverable: false, options: [],
      fields: [{ name: 'pixel_count', label: 'Pixels', kind: 'integer', minimum: 1, maximum: 4096, required: true }] },
  ];
  let drivers = [];
  let receivedSnapshot = false;
  let signature = '';
  let pending = false;

  function fieldInput(field, nested) {
    const label = document.createElement('label');
    label.textContent = field.label + (field.required ? '' : ' (optional)');
    const input = document.createElement(field.kind === 'boolean' ? 'select' : 'input');
    input.name = (nested ? 'options.' : '') + field.name;
    input.required = field.required;
    if (field.kind === 'boolean') {
      input.add(new Option(field.required ? 'Choose…' : 'Default', ''));
      input.add(new Option('Yes', 'true'));
      input.add(new Option('No', 'false'));
    } else if (field.kind === 'integer') {
      input.type = 'number';
      input.step = 1;
      if (field.minimum != null) input.min = field.minimum;
      if (field.maximum != null) input.max = field.maximum;
    } else {
      input.type = 'text';
      if (field.required) {
        input.pattern = '.*\\S.*';
        input.title = 'Enter at least one non-whitespace character.';
      }
    }
    if (!nested && field.name === 'pixel_count') {
      input.id = 'txtAddPixels';
      input.value = 37;
    } else if (!nested && field.name === 'ip') {
      input.id = 'txtAddIp';
      input.placeholder = '192.168.1.50';
    } else if (!nested && field.name === 'device_id') {
      input.pattern = '[a-z0-9](?:[a-z0-9_]{0,78}[a-z0-9])?';
      input.placeholder = 'living_room';
      input.title = 'Use 1–80 lowercase letters, digits or internal underscores.';
    }
    label.append(input);
    inputs.append(label);
  }

  function renderFields() {
    const driver = drivers.find(item => item.name === picker.value);
    inputs.replaceChildren();
    controls.disabled = pending || !driver;
    byId('txtAddName').closest('label').hidden = byId('btnAddDevice').hidden = !!driver?.selectable;
    byId('btnScanDriver').hidden = !driver?.discoverable || drivers.filter(d => d.discoverable).length < 2;
    status.textContent = driver ? '' : 'No device drivers are enabled on this server.';
    if (!driver) return;
    if (driver.selectable) {
      const link = document.createElement('a');
      link.textContent = 'Choose lights in Setup';
      link.href = document.body.dataset.tool ?
        workspacePath('maps', new URLSearchParams(location.search).get('target')) + '&add=' + encodeURIComponent(driver.name) :
        './home?add=' + encodeURIComponent(driver.name) + '#setup';
      inputs.append(link);
      return;
    }
    for (const field of driver.fields) fieldInput(field, false);
    if (driver.options === null) {
      const label = document.createElement('label');
      label.textContent = 'Options (JSON object, stored in plain text)';
      const input = document.createElement('textarea');
      input.name = 'options';
      input.rows = 2;
      input.placeholder = '{}';
      input.spellcheck = false;
      label.append(input);
      inputs.append(label);
    } else {
      for (const field of driver.options) fieldInput(field, true);
    }
  }

  // WebSocket snapshots supersede a late boot response. Reconnects with an
  // unchanged catalog must leave a partly completed form intact.
  function update(catalog, snapshot = false) {
    if (receivedSnapshot && !snapshot) return;
    if (snapshot) receivedSnapshot = true;
    const next = Array.isArray(catalog) ? catalog : legacy;
    const key = JSON.stringify(next);
    if (key === signature) return;
    signature = key;
    drivers = next;
    const providers = drivers.filter(d => d.discoverable);
    const discover = byId('btnDiscover');
    discover.hidden = !providers.length;
    discover.title = 'Scan with ' + providers.map(d => d.label).join(', ');
    discover.querySelector('span').textContent = providers.length === 1 && providers[0].name === 'h6870'
      ? 'Discover LAN' : 'Discover devices';
    const previous = picker.value;
    picker.replaceChildren(...drivers.map(d => new Option(d.label, d.name)));
    if (drivers.some(d => d.name === previous)) picker.value = previous;
    renderFields();
  }

  function collect(fields, nested) {
    const values = {};
    for (const field of fields) {
      const input = form.elements.namedItem((nested ? 'options.' : '') + field.name);
      if (!input.value.trim()) continue;
      if (field.kind === 'integer') {
        if (!Number.isSafeInteger(input.valueAsNumber)) throw new Error('Enter a valid integer for ' + field.label);
        values[field.name] = input.valueAsNumber;
      } else if (field.kind === 'boolean') values[field.name] = input.value === 'true';
      else values[field.name] = input.value.trim();
    }
    return values;
  }

  function readOptions(driver) {
    if (driver.options !== null) return collect(driver.options, true);
    const raw = form.elements.namedItem('options').value.trim();
    const options = raw ? JSON.parse(raw) : {};
    if (!options || typeof options !== 'object' || Array.isArray(options)) {
      throw new Error('Enter driver options as a JSON object.');
    }
    return options;
  }

  picker.onchange = renderFields;
  form.onsubmit = async event => {
    event.preventDefault();
    const driver = drivers.find(item => item.name === picker.value);
    if (!driver || driver.selectable || pending) return;
    try {
      const payload = collect(driver.fields, false);
      if (driver.name !== 'h6870') payload.driver = driver.name;
      const options = readOptions(driver);
      if (Object.keys(options).length) payload.options = options;
      const name = byId('txtAddName').value.trim();
      if (name) payload.name = name;
      status.textContent = 'Adding…';
      controls.disabled = pending = true;
      const result = await post('./api/devices', payload);
      if (result.error) {
        status.textContent = result.error;
        return;
      }
      registered(result);
      if (drivers.includes(driver)) {
        renderFields();
        byId('txtAddName').value = '';
        status.textContent = 'Added ' + result.device.name + '.';
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      pending = false;
      controls.disabled = !drivers.length;
    }
  };

  return {
    update,
    lookup: name => drivers.find(d => d.name === name),
    get enabled() { return drivers.length > 0; },
  };
}
