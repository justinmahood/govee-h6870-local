'use strict';

// Changes here apply to saved identities, never an unsaved Spaces draft.
function setupMusicTargets(api) {
  const get = id => document.getElementById(id);
  const panel = get('musicDestinations'), list = get('destinationList');
  const status = get('destinationStatus'), path = './api/sendspin/targets';
  let data, busy = false, poll;
  const visible = () => panel.open && get('tab-spaces').classList.contains('active');
  const node = (tag, text = '', cls = '') => {
    const element = document.createElement(tag);
    element.textContent = text;
    element.className = cls;
    return element;
  };
  function button(label, click) {
    const b = node('button', label, 'sec mini-btn');
    b.type = 'button';
    b.onclick = click;
    return b;
  }

  function describe(row) {
    if (!data.enabled) return 'Sendspin disabled';
    if (row.issue || row.settings_error) return row.issue || row.settings_error;
    if (!row.enabled) return 'Hidden';
    if (row.ignore_music) return 'Ignoring music';
    const blocked = row.devices.filter(d => !['sendspin', 'sendspin_targets'].includes(d.sync_source));
    if (blocked.length) return 'Input disabled on ' + blocked.map(d => d.name).join(', ');
    if (row.playback?.error) return row.playback.error;
    if (row.playback?.state === 'blocked') return 'Another selection is using these lights';
    if (row.streaming) return (row.playback?.state === 'playing' ? 'Playing' : 'Starting') +
      ' · ' + (row.title || row.effect);
    return row.connected ? 'Connected · ' + row.effect : 'Connecting…';
  }

  function card(row, names) {
    const details = node('details');
    details.dataset.key = row.id;
    const summary = node('summary');
    summary.append(node('strong', row.name), node('small', describe(row)));
    details.append(summary);
    const fields = node('div', '', 'destination-fields');
    const show = node('input');
    show.type = 'checkbox';
    show.checked = row.enabled;
    const label = node('label');
    label.append(show, document.createTextNode(' Show in Music Assistant'));
    fields.append(label);
    const effect = node('select'), origin = node('select'), speed = node('input');
    function field(input, title) {
      const wrap = node('label', title);
      wrap.append(input);
      fields.append(wrap);
      return wrap;
    }
    const choices = data.music_effects || data.effects;
    effect.replaceChildren(...choices.map(e => new Option(data.preset_names?.[e] || e, e)));
    if (typeof row.ignore_music === 'boolean') effect.prepend(new Option('Ignore music', ''));
    if (!row.ignore_music && !choices.includes(row.effect)) {
      const current = new Option('Previously saved · ' + (data.preset_names?.[row.effect] || row.effect), row.effect);
      current.disabled = true;
      effect.prepend(current);
    }
    effect.value = row.ignore_music ? '' : row.effect;
    field(effect, 'Music effect');
    origin.replaceChildren(...row.display_ids.map(id => new Option(names.get(id) || 'Unavailable', id)));
    origin.value = row.origin_id || row.display_ids[0];
    speed.type = 'number';
    speed.step = 'any';
    speed.min = '0';
    speed.max = '100';
    speed.required = true;
    speed.value = row.speed_mps ?? 3;
    const from = field(origin, 'Pulse from'), rate = field(speed, 'Speed (m/s)');
    function controls() {
      const pulse = effect.value === 'Bass Pulse';
      from.hidden = !pulse || row.display_ids.length === 1;
      rate.hidden = !pulse;
    }
    effect.onchange = controls;
    controls();
    fields.append(button('Save', () => {
      const body = { id: row.id, revision: data.revision, enabled: show.checked, effect: effect.value || row.effect };
      if (typeof row.ignore_music === 'boolean') body.ignore_music = !effect.value;
      if (body.ignore_music) {
        body.speed_mps = row.speed_mps;
        body.origin_id = row.origin_id;
      }
      if (!rate.hidden) {
        if (!speed.reportValidity() || !(speed.valueAsNumber > 0)) {
          status.textContent = 'Use a speed above 0 and at most 100 m/s.';
          return;
        }
        body.speed_mps = speed.valueAsNumber;
        if (!from.hidden) body.origin_id = origin.value;
      }
      request(path, body, 'PUT', row.id);
    }));
    details.append(fields);
    if (row.issue) fields.querySelectorAll('input, select, button').forEach(el => el.disabled = true);
    for (const device of row.devices) {
      if (!['sendspin', 'sendspin_targets'].includes(device.sync_source)) {
        details.append(button('Allow displays & spaces on ' + device.name, () => {
          if (window.confirm('Change Live Sync on ' + device.name + ' from ' + device.sync_source +
              ' to Displays & spaces only? This applies to every selection using this device.')) {
            request('./api/devices/' + encodeURIComponent(device.id) + '/command',
              { sync_source: 'sendspin_targets' }, 'POST', row.id);
          }
        }));
      }
    }
    if (row.pairing_available) {
      const pair = button('Show pairing token', async () => {
        try {
          const res = await api(path + '/pairing', { id: row.id });
          if (!res.pairing_token) throw new Error(res.error || 'Pairing token unavailable');
          if (!details.open || !visible()) return;
          const token = node('input');
          token.readOnly = true;
          token.value = res.pairing_token;
          token.setAttribute('aria-label', 'Private pairing token for ' + row.name);
          token.onclick = () => token.select();
          pair.replaceWith(token);
          token.select();
          details.addEventListener('toggle', () => token.replaceWith(pair), { once: true });
        } catch (err) { status.textContent = err.message; }
      });
      details.append(pair);
    }
    return details;
  }

  function render(openId) {
    const names = new Map(data.targets.map(row => [row.id, row.name]));
    const shown = data.targets.filter(r => r.enabled && !r.issue);
    get('destinationCount').textContent = data.enabled ? shown.filter(r => r.connected).length +
      ' of ' + shown.length + ' connected' : 'Disabled';
    get('destinationHelp').textContent = data.enabled ?
      'Link a display or space to a speaker in Music Assistant. Spaces take priority over their displays. ' +
      data.legacy_name + ' still uses whole-engine routing.' :
      'Enable Sendspin and set a server URL in the engine settings.';
    const other = node('details');
    other.append(node('summary', 'Hidden displays and devices'));
    list.replaceChildren();
    for (const row of data.targets) {
      const item = card(row, names);
      const hidden = !row.enabled && !row.settings_error;
      (hidden ? other : list).append(item);
      if (row.id === openId) {
        item.open = true;
        if (hidden) other.open = true;
      }
    }
    if (other.childElementCount > 1) list.append(other);
  }

  async function request(endpoint = path, body = null, method = 'GET', openId = '', auto = false) {
    if (busy || !visible()) return;
    busy = true;
    try {
      const result = await api(endpoint, body, method);
      if (result.error) throw new Error(result.error);
      const next = endpoint === path ? result : await api(path);
      if (next.error) throw new Error(next.error);
      if (!visible()) return;
      if (auto && list.querySelector('details[open]')) {
        for (const item of list.querySelectorAll('[data-key]')) {
          const row = next.targets.find(r => r.id === item.dataset.key);
          item.querySelector('small').textContent = row ? describe(row) : 'Unavailable';
        }
        return;
      }
      data = next;
      status.textContent = body ? 'Saved' : '';
      render(openId);
    } catch (err) {
      status.textContent = err.message;
    } finally { busy = false; }
  }

  get('destinationRefresh').onclick = () => request();
  panel.ontoggle = () => {
    clearInterval(poll);
    if (panel.open) {
      const params = new URLSearchParams(location.search);
      const destination = document.body.dataset.tool ? params.get('focus') || params.get('target') : params.get('destination');
      request(path, null, 'GET', destination);
      poll = setInterval(() => request(path, null, 'GET', '', true), 4000);
    } else list.replaceChildren();
  };
}
