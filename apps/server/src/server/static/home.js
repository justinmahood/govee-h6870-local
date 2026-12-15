'use strict';

(() => {
  const get = id => document.getElementById(id);
  const stage = createHomeStage(get('points'), get('motion'), get('reset'));
  const placement = createHomeLayout(request, reloadLayout);
  const library = createEffectLibrary(name => {
    effect = name;
    drawTiles();
  }, () => preview());
  const modes = [...document.querySelectorAll('[data-mode]')];
  const colors = [
    ['Candle', '#ff9848'], ['Warm white', '#ffdbb3'], ['Ice', '#bbebff'],
    ['Rose', '#ff407b'], ['Violet', '#9952ff'], ['Ocean', '#1254fa'],
    ['Coral', '#ff4937'], ['Mint', '#0ae5ad'], ['Forest', '#00a553'],
  ];
  const storageKey = location.pathname + ':selection';
  let catalog, choices, selected, layout, status, musicRevision, mode, effect, color;
  let changing = false, online = false, stale = false, dragging = false, ready = false;
  let sequence = 0, clipRequest, statusRequest = 0, polling = false;
  let timer, started, signature;
  const ownerKey = location.pathname + ':playback';
  const animationDrafts = new Map();
  try { started = JSON.parse(sessionStorage.getItem(ownerKey)); } catch {}

  async function request(path, body, method = 'POST', signal, binary = false) {
    const options = { signal, cache: 'no-store' };
    if (body) Object.assign(options, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const res = await fetch('./api/' + path, options);
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      const error = new Error(data.error || 'Engine request failed (' + res.status + ')');
      error.status = res.status;
      throw error;
    }
    return binary ? new Uint8Array(await res.arrayBuffer()) : res.json();
  }

  function notice(message) {
    get('notice').hidden = !message;
    get('notice').querySelector('span').textContent = message || '';
  }
  function fail(error, playback = false) {
    // A busy or manually powered-off device also returns 409 on start.
    // Leave power available. The engine checks revisions on every write.
    if ((!playback && error.status === 409) || error.status === 404) stale = true;
    notice(error.message);
    render();
  }
  function connected(ok) {
    online = ok;
    get('connection').textContent = ok ? 'Live' : 'Offline';
    get('connection').classList.toggle('online', ok);
  }

  // Poll only small state summaries. Layouts and rendered clips are fetched
  // once per selection or edit, never once per animation frame.
  async function refresh() {
    const token = ++statusRequest;
    try {
      const [inventory, playback, music] = await Promise.all([
        request('devices'), request('playback'), request('sendspin/targets').catch(() => null),
      ]);
      if (token !== statusRequest) return;
      status = { devices: inventory.devices, playback, music };
      connected(true);
      if (catalog && music && (music.display_revision !== catalog.display_revision ||
          (signature && target()?.signature !== signature))) {
        stale = true;
        notice('The display layout has changed. Refresh before controlling the lights.');
      }
    } catch (error) {
      if (token !== statusRequest) return;
      connected(false);
      notice('Could not reach the engine. Refresh to reconnect.');
    }
    render();
  }

  const target = () => status?.music?.targets.find(t => t.id === selected?.key);
  const active = () => ['waiting', 'starting', 'playing', 'pausing', 'stopping'].includes(status?.playback.state);
  const sameSelection = () => active() && JSON.stringify(status.playback.display_ids) === JSON.stringify(selected.ids);
  const label = library.label;
  const ownSession = () => sameSelection() && started?.key === selected.key && started.id === status.playback.session_id;
  const metric = () => effect === catalog.wave_effect || effect === catalog.pulse_effect;
  const revision = () => selected.space ? catalog.revision : catalog.display_revision;
  const path = () => (selected.space ? 'spaces/' : 'displays/') + encodeURIComponent(selected.id);
  const route = action => (selected.space ? 'spaces' : path()) + '/' + action;
  const selection = () => selected.space ? { revision: revision(), space_id: selected.id } : { revision: revision() };
  const members = () => layout?.outputs.map(output => status?.devices.find(d => d.id === output.device_id)).filter(Boolean) || [];
  const rgb = () => color.slice(1).match(/../g).map(hex => parseInt(hex, 16));

  function chooser(preferred) {
    const primary = catalog.displays.filter(d => d.primary).sort((a,b) => a.name.localeCompare(b.name));
    const other = catalog.displays.filter(d => !d.primary);
    choices = new Map();
    get('choose').replaceChildren();
    function group(title, rows, space = false) {
      if (!rows.length) return;
      const options = document.createElement('optgroup');
      options.label = title;
      for (const row of rows) {
        const key = space ? 'space:' + row.id : row.id;
        const item = { ...row, key, space, ids: space ? row.display_ids : [row.id] };
        choices.set(key, item);
        options.append(new Option(row.name, key));
      }
      get('choose').append(options);
    }
    group('Displays', primary);
    group('Spaces', catalog.spaces, true);
    group('More displays', other);
    let remembered;
    try { remembered = localStorage.getItem(storageKey); } catch {}
    const playing = status?.music?.targets.find(t => t.playback?.state === 'playing');
    const initial = choices.get(preferred) || choices.get(remembered) || choices.get(playing?.id) ||
      [...choices.values()].find(d => d.primary && d.complete) || choices.values().next().value;
    if (!initial) {
      get('name').textContent = 'No displays yet';
      get('detail').textContent = 'Add a device in Controls to get started.';
      return;
    }
    get('choose').value = initial.key;
    get('choose').disabled = choices.size < 2;
    get('name').nextElementSibling.hidden = choices.size < 2;
    choose();
  }

  async function choose() {
    const token = ++sequence;
    clipRequest?.abort();
    clearTimeout(timer);
    saveDraft();
    mode = null;
    selected = choices.get(get('choose').value);
    signature = target()?.signature;
    const raw = selected.source === 'device' ? selected.device_ids[0] : selected.source === 'group' ? selected.id : '';
    const base = raw ? './?target=' + encodeURIComponent(raw) : './';
    for (const section of ['designer', 'scenes', 'mapper', 'controls']) {
      get(section + 'Link').href = base + (section === 'controls' ? '' : '#' + section);
    }
    document.querySelector('header a').href = get('mapperLink').href;
    layout = null;
    placement.sync(null);
    dragging = false;
    get('action').disabled = get('stop').disabled = get('level').disabled = true;
    stage.layout([]);
    modes.forEach(button => { button.disabled = true; });
    ready = false;
    get('workspace').hidden = true;
    get('name').textContent = selected.name;
    get('detail').textContent = 'Loading layout…';
    get('power').disabled = true;
    if (!stale && online) notice('');
    try {
      if (selected.issue) throw new Error(selected.issue);
      const plan = await request(route('preview'), selection());
      if (sequence !== token) return;
      if (!plan.points?.length) throw new Error('This layout has no lights.');
      layout = { ...plan, positions: new Set(plan.points.map(point => point.join(','))).size };
      modes.forEach(button => { button.disabled = false; });
      get('workspace').hidden = false;
      stage.layout(plan.points, plan.members);
      const destination = target();
      const source = destination?.streaming ? destination : sameSelection() ? status.playback : null;
      switchMode(source && catalog.music_effects.includes(source.effect) ? 'music' : 'effects', source?.effect);
    } catch (error) {
      if (sequence !== token) return;
      layout = null;
      get('workspace').hidden = true;
      get('detail').textContent = 'Layout unavailable';
      fail(error);
    }
  }

  function saveDraft() {
    if (mode === 'effects' && selected && layout) {
      animationDrafts.set(selected.key, {
        effect, style: library.style, speed_mps: metric() ? get('speed').valueAsNumber : null,
      });
    }
  }

  function switchMode(next, preferred) {
    saveDraft();
    mode = next;
    modes.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.mode === mode)));
    const music = mode === 'music';
    if (music) musicRevision = status?.music?.revision;
    get('music').hidden = !music;
    get('custom').hidden = mode !== 'color';
    const source = music ? target() : animationDrafts.get(selected.key) ||
      (sameSelection() && !status.playback.audio_source ? status.playback : null);
    library.configure(catalog, mode, source?.style);
    const names = music ? catalog.music_effects : catalog.preview_effects;
    effect = source?.effect || preferred || names[0];
    color = get('picker').value;
    drawTiles();
  }

  function drawTiles() {
    const names = (mode === 'music' ? catalog.music_effects : catalog.preview_effects).slice(0, mode === 'music' ? 3 : 4);
    if (!names.includes(effect)) names.splice(0, 1, effect);
    const tiles = get('tiles');
    tiles.replaceChildren();
    tiles.classList.toggle('effects', mode === 'effects');
    tiles.classList.toggle('music', mode === 'music');
    tiles.scrollLeft = 0;
    const entries = mode === 'color' ? colors : names.map(name => [label(name), name]);
    for (const [title, value] of entries) {
      const tile = document.createElement('button');
      tile.className = 'tile';
      tile.textContent = title;
      tile.value = value;
      if (mode === 'color') {
        tile.style.background = 'radial-gradient(ellipse at top left, #ffffff60, transparent 65%), ' + value;
      } else {
        const canvas = document.createElement('canvas');
        canvas.setAttribute('aria-hidden', 'true');
        paintCover(canvas, value === catalog.wave_effect ? title : value);
        tile.title = title;
        tile.append(canvas);
      }
      tile.onclick = () => {
        if (mode === 'color') get('picker').value = color = value;
        else effect = value;
        selectTile();
      };
      tiles.append(tile);
    }
    selectTile();
  }

  function selectTile() {
    document.querySelectorAll('.tile').forEach(tile =>
      tile.setAttribute('aria-pressed', String(tile.value === (mode === 'color' ? color : effect))));
    library.setEffect(effect);
    const pulse = effect === catalog.pulse_effect;
    const speed = pulse ? target()?.speed_mps ?? 3 : animationDrafts.get(selected.key)?.speed_mps ??
      (sameSelection() && status.playback.effect === effect ? status.playback.speed_mps ?? 1 : 1);
    get('rate').hidden = mode === 'color' || (!metric() && mode === 'music' &&
      !['3D Singing Tree', 'Beat Scroll', 'Center Burst', '3D Bass Ripples', '3D Candy Spin',
        '3D Rotating Radar', 'Beat Strobe & Glow'].includes(effect));
    // Preserve custom values entered in Playback until the user edits the slider.
    get('speed').min = metric() ? Math.min(.1, speed) : 0;
    get('speed').step = metric() ? 'any' : 1;
    get('speed').max = metric() ? Math.max(10, speed) : 100;
    get('speed').value = metric() ? speed : library.style.speed;
    preview();
  }

  function effectSettings() {
    const body = { effect, style: library.style };
    if (metric()) body.speed_mps = get('speed').valueAsNumber;
    if (effect === catalog.pulse_effect && mode === 'music' && target()?.origin_id) body.origin_id = target().origin_id;
    return body;
  }

  async function preview(delay = 0) {
    const token = ++sequence;
    clipRequest?.abort();
    clearTimeout(timer);
    get('units').textContent = Number(get('speed').valueAsNumber.toPrecision(3)) + (metric() ? ' m/s' : '%');
    ready = false;
    if (mode === 'color') {
      stage.show(null, 0, rgb());
      ready = true;
    }
    render();
    if (ready) return;
    timer = setTimeout(async () => {
      clipRequest = new AbortController();
      try {
        const body = { ...selection(), ...effectSettings() };
        const clip = await request(route('preview'), body, 'POST', clipRequest.signal, true);
        if (token !== sequence) return;
        if (clip.length !== layout.points.length * 3 * 4 * catalog.preview_fps) throw new Error('Incomplete preview');
        stage.show(clip, catalog.preview_fps);
        ready = true;
        render();
      } catch (error) {
        if (token === sequence) fail(error);
      }
    }, delay);
  }
function showLevel(value) {
    get('percent').textContent = value + '%';
    get('brightness').style.setProperty('--fill', value + '%');
  }

  function render() {
    if (!layout || !status) return;
    const devices = members();
    const count = devices.filter(d => d.on).length;
    const partial = layout.outputs.some(o => o.selected !== o.total);
    const unavailable = !online || stale || changing || partial || devices.length !== layout.outputs.length;
    placement.sync(selected.source === 'device' && devices.length === 1 ? devices[0] : null, unavailable,
      selected.space ? { space: selected, layout, revision: catalog.revision, choices } : null);
    const row = target();
    const music = mode === 'music';
    const state = status.playback;
    const playing = status.music?.targets.find(t => t.streaming &&
      t.devices.some(d => devices.some(device => device.id === d.id)));
    const source = sameSelection() ? state : playing;
    const power = count === 0 ? 'Off' : count === devices.length ? 'On' : 'Partly on';
    const description = selected.space ? selected.ids.map(id => choices.get(id)?.name).join(' · ') :
      layout.points.length + (layout.points.length === 1 ? ' light' : ' lights') +
      (layout.positions === layout.points.length ? '' : ' · ' + layout.positions +
        (layout.positions === 1 ? ' position' : ' positions'));
    get('detail').textContent = power + ' · ' + (playing ? 'Music · ' + playing.name :
      sameSelection() ? state.state + ' · ' + label(state.effect) : description);
    get('power').setAttribute('aria-pressed', power === 'Partly on' ? 'mixed' : String(count > 0));
    get('power').setAttribute('aria-label', 'Turn ' + selected.name + (power === 'On' ? ' off' : ' on'));
    get('power').disabled = get('level').disabled = unavailable;
    if (!dragging && devices.length) {
      get('level').value = Math.round(devices.reduce((total, d) => total + d.brightness, 0) / devices.length);
      showLevel(get('level').value);
    }
    get('brightness').querySelector('label').textContent =
      new Set(devices.map(d => d.brightness)).size > 1 ? 'Avg. brightness' : 'Brightness';
    const modeLabel = mode === 'color' ? colors.find(c => c[1] === color)?.[0] || color.toUpperCase() : label(effect);
    get('current').textContent = modeLabel;
    get('caption').textContent = ready ? (music ? 'Sample beat' : 'Preview') + ' · Drag to rotate' : 'Rendering preview…';
    get('source').textContent = music ? (row?.streaming && row.title || 'Music Assistant') :
      mode === 'color' ? 'Solid color' : get('rate').hidden ? 'Effect preview' : 'Speed · ' + get('units').textContent;
    // Two saved spaces can contain the same displays in different positions.
    // Offer Stop only for the exact session launched here on this identity.
    const own = ownSession();
    const stop = get('stop'), action = get('action');
    stop.hidden = !own;
    stop.disabled = !online || changing || stale || state.state === 'stopping';
    stop.dataset.session = own ? state.session_id : '';
    action.hidden = mode === 'effects' && active() && !own;
    action.textContent = music ? 'Save visualizer' : mode === 'color' ? 'Set color' : own ? 'Apply' : 'Play on lights';
    action.disabled = unavailable || !ready;
    let note = '';
    if (music) {
      const blocked = row?.devices.some(d => !['sendspin', 'sendspin_targets'].includes(d.sync_source));
      const conflict = musicRevision !== status.music?.revision;
      const issue = !status.music ? 'Music status unavailable.' : !status.music.enabled ? 'Sendspin is disabled.' :
        !row?.enabled ? 'Enable this destination in Playback.' : row.issue || row.settings_error ||
        (conflict ? 'Settings changed. Reopen Music to load them.' : '');
      const connection = row?.streaming ? row.playback.state : row?.connected ? 'Connected' : 'Connecting…';
      get('destination').textContent = issue || (blocked ? 'Allow display input in Playback.' :
        row.playback.error || row.client_name + ' · ' + connection + ' · ' + row.effect);
      action.disabled ||= Boolean(issue);
      note = 'Choose this display or space on your speaker in Music Assistant. The sample beat only plays here.';
    } else if (mode === 'effects' && active()) {
      action.disabled ||= !own || !['starting', 'playing'].includes(state.state);
      note = own ? 'Apply to update this session without stopping the lights.' : 'Another session is active. Manage it in Playback.';
    } else if (mode === 'effects' && playing) {
      action.disabled = true;
      note = 'Music is using these lights. Pause it in Music Assistant to play an effect.';
    } else if (mode === 'color' && source) {
      note = 'Setting a color takes manual control of these lights.';
    } else if (state.state === 'failed' && JSON.stringify(state.display_ids) === JSON.stringify(selected.ids)) {
      note = state.error || 'Playback stopped.';
    }
    get('feedback').textContent = partial ? 'Preview only. This selection covers part of a device.' : note;
  }

  async function change(path, body, method = 'POST') {
    if (changing || stale || !online || !layout) return;
    changing = true;
    ++statusRequest;
    notice('');
    get('choose').disabled = true;
    render();
    try {
      const result = await request(path, body, method);
      if (method === 'PUT') musicRevision = result.revision;
      if (result.session_id && method === 'POST') {
        started = { key: selected.key, id: result.session_id };
        try { sessionStorage.setItem(ownerKey, JSON.stringify(started)); } catch {}
      }
    } catch (error) {
      fail(error, path.endsWith('/playback') || path === 'playback');
    } finally {
      await refresh();
      changing = false;
      get('choose').disabled = choices.size < 2;
      render();
    }
  }
  const command = values => change(path() + '/command', { revision: revision(), ...values });
  get('power').onclick = () => command({ on: !members().every(device => device.on) });
  get('level').oninput = event => { dragging = true; showLevel(event.target.value); };
  get('level').onchange = event => {
    dragging = false;
    command({ brightness: event.target.valueAsNumber });
  };
  get('level').onpointercancel = () => { dragging = false; render(); };
  get('picker').oninput = event => { color = event.target.value; selectTile(); };
  get('speed').oninput = event => {
    if (metric()) event.target.value = Math.max(.1, Math.round(event.target.valueAsNumber * 10) / 10);
    else library.speed = event.target.valueAsNumber;
    preview(180);
  };
  get('stop').onclick = event => change('playback', { session_id: event.currentTarget.dataset.session }, 'DELETE');
  get('action').onclick = () => {
    if (mode === 'color') command({ rgb: rgb() });
    else if (mode === 'music') {
      change('sendspin/targets', { id: selected.key, revision: musicRevision, enabled: true, ...effectSettings() }, 'PUT');
    } else if (ownSession()) {
      change('playback', { session_id: started.id, ...effectSettings() }, 'PATCH');
    } else change(route('playback'), { ...selection(), ...effectSettings() });
  };
  modes.forEach(button => { button.onclick = () => switchMode(button.dataset.mode); });
  get('choose').onchange = event => {
    try { localStorage.setItem(storageKey, event.target.value); } catch {}
    choose();
  };
  get('retry').onclick = () => location.reload();

  async function reloadLayout() {
    // Recompile the selected display after saving without losing effect drafts.
    changing = true;
    render();
    try {
      catalog = await request('spaces');
      stale = false;
      signature = null;
      await refresh();
      chooser(selected.key);
    } catch (error) {
      stale = true;
      fail(error);
    } finally {
      changing = false;
      render();
    }
  }

  async function poll() {
    if (!catalog || changing || polling || document.hidden || stale || !selected) return;
    polling = true;
    try { await refresh(); } finally { polling = false; }
  }
  async function start() {
    try {
      [catalog] = await Promise.all([request('spaces'), refresh()]);
      if (!status) return;
      if (status.music && status.music.display_revision !== catalog.display_revision) {
        stale = true;
        notice('The display layout has changed. Refresh before controlling the lights.');
      }
      chooser();
      setInterval(poll, 4000);
      document.addEventListener('visibilitychange', poll);
    } catch (error) {
      connected(false);
      fail(error);
    }
  }
  start();
})();
