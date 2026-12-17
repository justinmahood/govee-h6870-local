'use strict';

(() => {
  const get = id => document.getElementById(id);
  const stage = createHomeStage(get('points'), get('motion'), get('reset'));
  const placement = createHomeLayout(request, reloadLayout, configure);
  const editDisplay = createDisplayEditor(request, reloadLayout, id =>
    status?.devices.find(d => d.id === id)?.capabilities?.calibration_pixel_count > 0);
  const navigation = createHomeNavigation({ changePage, select, configure });
  const library = createEffectLibrary(name => {
    dirty = true;
    effect = name;
    drawTiles();
  }, () => { dirty = true; preview(); });
  const modes = [...document.querySelectorAll('[data-mode]')];
  const colors = [
    ['Candle', '#ff9848'], ['Warm white', '#ffdbb3'], ['Ice', '#bbebff'],
    ['Rose', '#ff407b'], ['Violet', '#9952ff'], ['Ocean', '#1254fa'],
    ['Coral', '#ff4937'], ['Mint', '#0ae5ad'], ['Forest', '#00a553'],
  ];
  const studioPath = new URL('./home', location.href).pathname;
  const storageKey = studioPath + ':selection';
  let catalog, choices, selected, layout, status, musicRevision, mode, effect, color;
  let changing = false, online = false, stale = false, dragging = false, ready = false;
  let sequence = 0, clipRequest, statusRequest = 0, polling = false;
  let timer, signature;
  let dirty = false, lastAnimation;
  const animationDrafts = new Map();
  let layoutRequest = 0, savedOnly = false;
  const looks = createSavedLooks(studioPath, applyLook);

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

  let reclaimedSession;
  function notice(message, session) {
    reclaimedSession = session;
    get('notice').setAttribute('role', session ? 'status' : 'alert');
    get('retry').hidden = !!session;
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
      status = { devices: inventory.devices, displayStates: inventory.display_states, playback, music };
      if (reclaimedSession && external()?.mode === 'external' &&
          external().control_session_id !== reclaimedSession) notice('');
      connected(true);
      if (catalog && music && (music.display_revision !== catalog.display_revision ||
          (signature && target()?.signature !== signature))) {
        stale = true;
        notice('The display layout has changed. Refresh before controlling the lights.');
      }
      if (layout && !stale) followSource();
    } catch (error) {
      if (token !== statusRequest) return;
      connected(false);
      notice('Could not reach the engine. Refresh to reconnect.');
    }
    render();
  }

  const target = () => status?.music?.targets.find(t => t.id === selected?.key);
  const external = () => target()?.playback?.control || controls()?.control;
  const playback = () => playbackSelection(status?.playback, layout, selected.ids, selected.key);
  const label = library.label;
  const controls = () => selected.space ? null : selected.source === 'device' ?
    members()[0] : status.displayStates?.[selected.id];
  const controlStyle = live => live?.palette && {
    speed: live.speed, palette: live.custom_colors?.length ? 'Default' : live.palette,
    custom_colors: live.custom_colors || [],
  };

  // Match the pinned target AND output set. A tab that did not start the
  // session can still edit it, but a second name for the same lights cannot.
  function animation() {
    const { match, conflicts } = playback();
    if (match || conflicts.length) {
      return match?.target_id === selected.key && match.session_id && !match.audio_source &&
        match.audio_requirement !== 'required' ? match : null;
    }
    const live = controls();
    const control = live?.control;
    if (control?.owner_target_id !== selected.key || !control.guard ||
        !control.actions.includes('edit') || !control.effect) return null;
    const preset = catalog.stream_presets?.find(p => p.name === control.effect);
    return { direct: true, state: control.phase, effect: preset?.id ?? control.effect, style: controlStyle(live) };
  }

  function sourceKey(active) {
    const live = controls();
    return mode === 'color' ? JSON.stringify([live?.mode, live?.rgb, live?.kelvin]) :
      JSON.stringify([active?.session_id, active?.effect, active?.style || controlStyle(live), active?.speed_mps]);
  }

  function followColor() {
    const live = controls();
    if (live?.rgb && (live.mode === 'color' || !live.kelvin)) {
      color = get('picker').value = '#' + live.rgb.map(v => v.toString(16).padStart(2, '0')).join('');
    }
  }

  function followSource() {
    const active = animation();
    const key = sourceKey(active);
    if (key === lastAnimation) return;
    // A poll must never discard an unapplied preview or change the output.
    if (dirty || savedOnly || mode === 'music' || get('paletteDialog').open) return;
    lastAnimation = key;
    if (mode === 'color') {
      followColor();
    } else {
      library.configure(catalog, mode, active?.style || controlStyle(controls()));
      if (active) effect = active.effect;
    }
    drawTiles();
  }
  const sessionName = row => choices.get(row.target_id)?.name ||
    row.display_ids.map(id => choices.get(id)?.name || 'another display').join(', ');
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
    for (const row of [...primary, ...other]) {
      choices.set(row.id, { ...row, key: row.id, ids: [row.id] });
    }
    for (const row of catalog.spaces) {
      const key = 'space:' + row.id;
      choices.set(key, { ...row, key, space: true, ids: row.display_ids });
    }
    let remembered;
    try { remembered = localStorage.getItem(storageKey); } catch {}
    const playing = status?.music?.targets.find(t => t.playback?.state === 'playing');
    const initial = choices.get(preferred) || choices.get(remembered) || choices.get(playing?.id) ||
      [...choices.values()].find(d => d.primary && d.complete) || choices.values().next().value;
    if (!initial) {
      get('name').textContent = 'No displays yet';
      get('detail').textContent = 'Connect your lights to get started.';
      get('choose').classList.add('single');
      get('power').hidden = true;
      navigation.update(choices, status.devices, null);
      get('setupStart').hidden = false;
      return;
    }
    get('choose').disabled = choices.size < 2;
    get('setupStart').hidden = true;
    get('choose').classList.toggle('single', choices.size < 2);
    choose(initial);
  }

  function select(item) {
    if (changing) return;
    try { localStorage.setItem(storageKey, item.key); } catch {}
    choose(item);
  }

  async function choose(item) {
    const token = ++sequence;
    clipRequest?.abort();
    clearTimeout(timer);
    saveDraft();
    mode = null;
    selected = item;
    navigation.update(choices, status.devices, selected);
    get('choose').setAttribute('aria-label', 'Choose lights · ' + item.name);
    signature = target()?.signature;
    const raw = selected.source === 'device' ? selected.device_ids[0] :
      !selected.space && selected.complete ? selected.id : '';
    const base = raw ? './advanced?target=' + encodeURIComponent(raw) : './advanced';
    for (const section of ['designer', 'scenes', 'mapper', 'controls']) {
      get(section + 'Link').href = base + '#' + (section === 'controls' ? 'control' : section);
    }
    get('manageMusic').href = './advanced?destination=' + encodeURIComponent(selected.key) + '#destinations';
    get('scenesLink').hidden = true;
    layout = null;
    get('positionOpen').hidden = true;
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
      layout = plan;
      modes.forEach(button => { button.disabled = false; });
      get('workspace').hidden = false;
      stage.layout(plan.points, plan.members);
      const music = navigation.page === 'music';
      switchMode(music ? 'music' : 'effects');
    } catch (error) {
      if (sequence !== token) return;
      layout = null;
      get('workspace').hidden = true;
      get('detail').textContent = 'Layout unavailable';
      fail(error);
    }
  }

  function saveDraft() {
    if (dirty && mode === 'effects' && selected && layout) {
      animationDrafts.set(selected.key, {
        effect, style: library.style, speed_mps: metric() ? get('speed').valueAsNumber : null,
      });
    }
  }

  function changePage(page) {
    ++layoutRequest;
    get('createTools').hidden = page !== 'create';
    get('power').hidden = page !== 'control' || !get('setupStart').hidden;
    get('brightness').hidden = page === 'create';
    document.querySelector('.modes').hidden = page !== 'control';
    if (page === 'setup' || !layout) return;
    if (page === 'music' && mode !== 'music') switchMode('music');
    else if (page !== 'music' && (mode === 'music' || page === 'create' && mode === 'color')) switchMode('effects');
    else {
      showCollection(false);
      render();
    }
  }

  function showCollection(saved) {
    savedOnly = saved;
    const create = navigation.page === 'create';
    const canTune = mode !== 'color' && !saved;
    get('tune').hidden = !canTune || create;
    get('tune').setAttribute('aria-expanded', 'false');
    get('tuning').hidden = !create;
    get('savedTab').setAttribute('aria-pressed', String(saved));
    get('savedLooks').hidden = !saved;
    get('tiles').hidden = saved || create;
    get('allEffects').hidden = saved || create || !canTune;
    get('allEffects').textContent = mode === 'music' ? 'All visualizers' : 'All effects';
    get('custom').hidden = mode !== 'color' || saved || create;
    modes.forEach(button => button.setAttribute('aria-pressed', String(!saved && button.dataset.mode === mode)));
    if (saved) looks.show(catalog);
  }

  function applyLook(settings) {
    animationDrafts.set(selected.key, settings);
    mode = null;
    switchMode('effects');
  }

  function switchMode(next) {
    saveDraft();
    mode = next;
    showCollection(false);
    const music = mode === 'music';
    if (music) musicRevision = status?.music?.revision;
    get('musicStatus').hidden = !music;
    const draft = mode === 'effects' && animationDrafts.get(selected.key);
    dirty = !!draft;
    const active = animation();
    lastAnimation = sourceKey(active);
    const source = music ? target() : draft || active;
    const names = music ? status.music?.music_effects || catalog.music_effects : catalog.preview_effects;
    library.configure(music ? { ...catalog, music_effects: names } : catalog, mode,
      source?.style || (music ? undefined : controlStyle(controls())));
    effect = source?.effect || names[0];
    color = get('picker').value;
    if (mode === 'color') followColor();
    drawTiles();
  }

  function drawTiles() {
    const names = (mode === 'music' ? catalog.music_effects : catalog.preview_effects).slice(0, 6);
    if (!names.includes(effect) && (mode !== 'music' || catalog.music_effects.includes(effect))) {
      names.splice(0, 1, effect);
    }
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
        dirty = true;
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
    const active = playback().match;
    const speed = pulse ? target()?.speed_mps ?? 3 : animationDrafts.get(selected.key)?.speed_mps ??
      (active?.effect === effect ? active.speed_mps ?? 1 : 1);
    get('rate').hidden = mode === 'color' || effect === 'Stream: Sync Beat' || (!metric() && mode === 'music' &&
      !catalog.preview_effects.includes(effect) && !effect.startsWith('preset:') &&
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
      if (!stale && online) notice('');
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
        if (!stale && online) notice('');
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
    const lights = !selected.space && status.displayStates?.[selected.id];
    const count = devices.filter(d => d.on).length;
    const partial = layout.outputs.some(o => o.selected !== o.total);
    const unavailable = !online || stale || changing || partial || devices.length !== layout.outputs.length;
    const single = selected.source === 'device' && devices.length === 1;
    get('positionOpen').hidden = navigation.page !== 'control' || !(selected.space || single && devices[0].layout_revision);
    get('positionOpen').textContent = selected.space ? 'Scan space' : 'Layout';
    get('positionOpen').disabled = unavailable;
    get('scenesLink').hidden = navigation.page !== 'control' || savedOnly || mode !== 'color' ||
      !(single || (!selected.space && selected.complete)) || !devices.every(d => d.capabilities?.onboard_scenes);
    placement.sync(status.devices);
    const row = target();
    const music = mode === 'music';
    const { match: state, conflicts, failure } = playback();
    const active = animation();
    const live = controls();
    const visitor = external()?.mode === 'external' && external().control_session_id ? external() : null;
    const take = takeControlRequest(visitor, selected.key);
    const owner = visitor?.owner_target_id || live?.control?.owner_target_id || live?.source?.target_id;
    const shared = live?.mode === 'shared' || (owner && owner !== selected.key);
    const mixedStreams = live?.mode === 'mixed' && devices.some(d => !['off', 'color', 'white', 'scene'].includes(d.mode));
    const blocked = conflicts.length > 0 || !!state || !!active || shared || mixedStreams;
    const playing = status.music?.targets.find(t => !t.ignore_music && t.streaming && t.playback?.state !== 'reclaimed' &&
      t.devices.some(d => devices.some(device => device.id === d.id)));
    const source = state || conflicts[0] || playing || active;
    const power = lights ? (lights.mixed_power ? 'Partly on' : lights.on ? 'On' : 'Off') :
      count === 0 ? 'Off' : count === devices.length ? 'On' : 'Partly on';
    const description = selected.ids.map(id => choices.get(id)?.name).join(' · ');
    get('detail').textContent = visitor ? externalLabel(visitor) :
      playing ? 'Music · ' + playing.name :
      state ? state.state + ' · ' + label(state.effect) :
      active ? 'Playing · ' + label(active.effect) :
      shared ? 'Playing on ' + (choices.get(owner)?.name || 'another target') :
      live?.mode === 'mixed' ? (mixedStreams ? 'Multiple sources' : 'Mixed settings') :
      live?.effect || (selected.space ? description : power);
    get('power').setAttribute('aria-pressed', power === 'Partly on' ? 'mixed' : String(power === 'On'));
    get('power').setAttribute('aria-label', 'Turn ' + selected.name + (power === 'On' ? ' off' : ' on'));
    get('power').disabled = get('level').disabled = unavailable;
    get('saveLook').querySelector('button').disabled = !ready || stale || !online;
    if (!dragging && devices.length) {
      get('level').value = lights?.brightness ?? Math.round(devices.reduce((total, d) => total + d.brightness, 0) / devices.length);
      showLevel(get('level').value);
    }
    get('brightness').querySelector('label').textContent =
      (lights?.mixed_brightness ?? new Set(devices.map(d => d.brightness)).size > 1) ? 'Avg. brightness' : 'Brightness';
    const modeLabel = mode === 'color' ? colors.find(c => c[1] === color)?.[0] || color.toUpperCase() : label(effect);
    get('current').textContent = modeLabel;
    get('caption').textContent = ready ? (music ? 'Sample beat' : 'Preview') + ' · Drag to rotate' : 'Rendering preview…';
    get('source').textContent = music ? (row?.streaming && row.title || 'Music Assistant') :
      mode === 'color' ? 'Solid color' : get('rate').hidden ? 'Effect preview' : 'Speed · ' + get('units').textContent;
    const own = !!active;
    const stop = get('stop'), action = get('action');
    stop.hidden = visitor ? !take : !own && !live?.control?.actions.includes('stop');
    stop.textContent = take ? 'Take control' : 'Stop';
    stop.disabled = !online || changing || stale || state?.state === 'stopping';
    stop.dataset.session = active?.session_id || '';
    action.hidden = mode === 'effects' && blocked && !own;
    action.textContent = music ? 'Save visualizer' : mode === 'color' ? 'Set color' : own ? 'Apply' : 'Play on lights';
    action.disabled = unavailable || !ready;
    let note = '';
    if (music) {
      const blocked = row?.devices.some(d => !['sendspin', 'sendspin_targets'].includes(d.sync_source));
      const conflict = musicRevision !== status.music?.revision;
      const issue = !status.music ? 'Music status unavailable.' : !status.music.enabled ? 'Sendspin is disabled.' :
        !row?.enabled ? 'Choose Manage to enable this destination.' : row.issue || row.settings_error ||
        (row.ignore_music ? 'Ignoring music. Choose Manage to select a music effect.' : '') ||
        (conflict ? 'Settings changed. Reopen Music to load them.' : '');
      const connection = row?.streaming ? (row.playback?.state || 'Streaming') : row?.connected ? 'Connected' : 'Connecting…';
      get('destination').textContent = issue || (blocked ? 'Choose Manage to allow display input.' :
        row.playback?.error || row.client_name + ' · ' + connection + ' · ' + row.effect);
      action.disabled ||= Boolean(issue);
      note = row?.streaming ? '' : 'Choose ' + selected.name + ' on your speaker in Music Assistant. This preview uses a sample beat.';
    } else if (mode === 'effects' && blocked) {
      action.disabled ||= !own || !['starting', 'playing'].includes(active.state);
      const names = conflicts.map(sessionName).join(' and ') ||
        choices.get(owner)?.name || 'another target';
      note = own ? 'Apply to update the running effect.' :
        state ? 'Already playing on ' + selected.name + '.' : 'These lights are in use by ' + names + '.';
      if (active?.direct && metric()) {
        action.disabled = true;
        note = 'Stop the direct effect before starting Wave.';
      }
    } else if (mode === 'effects' && playing) {
      action.disabled = true;
      note = 'Music is using these lights. Pause it in Music Assistant to play an effect.';
    } else if (mode === 'color' && source) {
      note = 'Setting a color takes manual control of these lights.';
    } else if (failure) {
      note = failure.error || 'Playback stopped.';
    }
    if (live?.control?.failed_members?.length) {
      note = 'Failed on ' + live.control.failed_members.join(', ') + '. ' + note;
    }
    get('managePlayback').hidden = partial || mode !== 'effects' || !blocked || own;
    const manage = get('managePlayback');
    manage.onclick = null;
    if (visitor) {
      if (!music) action.disabled = true;
      manage.hidden = !!take;
      const scope = choices.get(owner);
      if (scope && !take) manage.onclick = e => { e.preventDefault(); select(scope); };
      const deviceCount = visitor.device_ids?.length || 1;
      const coverage = deviceCount > 1 ? ' (all ' + deviceCount + ' devices)' : '';
      note = take && visitor.execution === 'external_frames' ?
        'Take control to ignore incoming frames until the sender goes quiet for three seconds.' :
        take && visitor.one_way ? 'Take control to ignore this audio feed on ' + selected.name + coverage +
          ' until the stream ends.' :
        take ? 'Take control to remove ' + selected.name + coverage +
          ' from the Music Assistant group. An interrupted effect resumes if it’s still running.' :
        'Manage ' + (scope?.name || 'the full destination') + ' to take control.';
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
      if (path === 'control/take') notice(takeControlMessage(result),
        result.local === 'reclaimed' ? body.control_session_id : undefined);
      if (method === 'PUT') musicRevision = result.revision;
      if (body.rgb) dirty = false;
      if (method !== 'DELETE' && (result.session_id || path.endsWith('/live/command') && !body.stop_effect)) {
        dirty = false;
        animationDrafts.delete(selected.key);
      }
    } catch (error) {
      fail(error, path === 'control/take' || path.endsWith('/playback') || path === 'playback' || path.endsWith('/live/command'));
    } finally {
      await refresh();
      changing = false;
      get('choose').disabled = choices.size < 2;
      render();
    }
  }
  const command = values => change(path() + '/command', { revision: revision(), ...values });
  get('power').onclick = () => command({ on: get('power').getAttribute('aria-pressed') !== 'true' });
  get('level').oninput = event => { dragging = true; showLevel(event.target.value); };
  get('level').onchange = event => {
    dragging = false;
    command({ brightness: event.target.valueAsNumber });
  };
  get('level').onpointercancel = () => { dragging = false; render(); };
  get('picker').oninput = event => { dirty = true; color = event.target.value; selectTile(); };
  get('speed').oninput = event => {
    dirty = true;
    if (metric()) event.target.value = Math.max(.1, Math.round(event.target.valueAsNumber * 10) / 10);
    else library.speed = event.target.valueAsNumber;
    preview(180);
  };
  const direct = values => {
    const guard = controls()?.control?.guard;
    if (guard) change(path() + '/live/command', { if_control: guard, ...values });
  };
  get('stop').onclick = () => {
    const take = takeControlRequest(external(), selected.key);
    if (take) return change('control/take', take);
    const active = animation();
    if (active?.direct || (!active && controls()?.control?.actions.includes('stop'))) direct({ stop_effect: true });
    else if (active?.session_id) change('playback', { session_id: active.session_id }, 'DELETE');
  };
  get('action').onclick = () => {
    const active = animation();
    if (mode === 'color') command({ rgb: rgb() });
    else if (mode === 'music') {
      change('sendspin/targets', { id: selected.key, revision: musicRevision, enabled: true, ...effectSettings() }, 'PUT');
    } else if (active?.direct) {
      const { speed, palette, custom_colors } = library.style;
      const settings = custom_colors.length ? { speed, custom_colors } : { speed, palette };
      if (effect !== active.effect) settings.effect = catalog.stream_presets?.find(p => p.id === effect)?.name ?? effect;
      direct(settings);
    } else if (active) {
      change('playback', { session_id: active.session_id, ...effectSettings() }, 'PATCH');
    } else change(route('playback'), { ...selection(), ...effectSettings() });
  };
  modes.forEach(button => {
    button.onclick = () => {
      if (button.dataset.mode !== mode) switchMode(button.dataset.mode);
      else showCollection(false);
    };
  });
  get('savedTab').onclick = () => {
    if (mode !== 'effects') switchMode('effects');
    showCollection(true);
  };
  get('saveLook').onsubmit = event => {
    event.preventDefault();
    if (!ready || mode !== 'effects') return;
    looks.save(effectSettings());
  };
  get('allEffects').onclick = () => get('browse').click();
  get('tune').onclick = () => {
    const panel = get('tuning');
    panel.hidden = !panel.hidden;
    get('tune').setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) panel.scrollIntoView({ block: 'nearest' });
  };
  get('positionOpen').onclick = () => configure(selected);

  async function configure(item, returnTo) {
    if (!item || changing || stale || !online) return;
    if (item.assembly) return editDisplay(item.id);
    const token = ++layoutRequest;
    try {
      if (item.space) {
        const plan = item.key === selected.key && layout || await request('spaces/preview',
          { space_id: item.id, revision: catalog.revision });
        if (token !== layoutRequest || document.getElementById('layoutDialog').open) return;
        if (plan.outputs.some(o => o.selected !== o.total)) throw new Error('Include every light on each device to scan a space.');
        const editable = new Set(status.devices.filter(d => d.layout_revision).map(d => d.id));
        placement.openSpace({ space: item, layout: plan, revision: catalog.revision, choices, editable });
      } else {
        const device = status.devices.find(d => d.id === item.device_ids[0]);
        if (!device?.layout_revision) throw new Error('This layout is no longer available. Refresh to check the lights.');
        placement.openDevice(device, returnTo);
      }
    } catch (error) {
      if (token === layoutRequest) fail(error);
    }
  }
  get('retry').onclick = () => location.reload();

  async function reloadLayout(returnTo) {
    // Recompile the selected display after saving without losing effect drafts.
    changing = true;
    render();
    try {
      catalog = await request('spaces');
      stale = false;
      signature = null;
      await refresh();
      chooser(selected?.key);
    } catch (error) {
      stale = true;
      fail(error);
    } finally {
      changing = false;
      render();
    }
    if (returnTo && !stale) configure(choices.get(returnTo));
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
  navigation.navigate();
  setupLightPicker(request, reloadLayout);
  start();
})();
