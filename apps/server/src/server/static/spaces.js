'use strict';

// A space is a draft selection until Save. Only the engine computes the geometry and colors.
function createSpaces({ relUrl }) {
  const el = key => document.getElementById('space' + key);
  const library = el('Library'), name = el('Name'), members = el('Members'), target = el('Target');
  const fields = ['X', 'Y', 'Z', 'RX', 'RY', 'RZ', 'SX', 'SY', 'SZ'].map(el);
  const stage = createSpaceStage(el('Canvas'), move, () => ready && !direct() && !stale && !busy && !playing);
  const visible = () => document.getElementById('tab-spaces').classList.contains('active');
  let catalog, current, ids = [], placements = {}, layout, dirty = false, stale = false, busy = false;
  let pendingLayout, timer, playing, cancelFrames, invalid = false, ready = false;
  let playback, liveAction, liveError = '', poll, readVersion = 0, offline = false, initialEffect = true;
  let music = false, single = '';
  // A single display has its own revision. Adding members starts a draft
  // and leaves the original display and any saved space untouched.
  const direct = () => !!single && !dirty;
  const choice = () => single || current;
  const effects = new Map(), speeds = new Map();
  const selectedPlayback = () => playbackSelection(playback, layout, ids,
    direct() ? single : current && !dirty ? 'space:' + current : null);
  const changes = new Map();

  function status(text, problem = false) {
    el('Status').textContent = text;
    el('Status').classList.toggle('problem', problem);
  }

  function problem() {
    if (stale) return 'The layout changed elsewhere. Reload before continuing.';
    if (invalid) return 'Use numbers for all axes and a positive scale.';
    for (const id of ids) {
      const d = catalog.displays.find(item => item.id === id);
      if (!d || d.missing) return 'Remove the unavailable display or repair its outputs in Displays.';
      if (d.conflicts.some(k => ids.includes(k))) return 'Remove displays that share the same lights.';
    }
    return '';
  }

  function controls() {
    const issue = problem();
    const locked = !catalog || busy;
    library.disabled = el('New').disabled = locked;
    name.disabled = members.disabled = locked || stale;
    el('Placement').disabled = busy || stale || direct();
    el('Editor').classList.toggle('single', direct());
    el('Action').textContent = current ? 'Edit space' : direct() ? 'Add displays' : 'Choose displays';
    if (catalog) library.value = dirty && single ? '' : choice() || '';
    el('Reset').disabled = !invalid && !placements[target.value];
    el('Reload').disabled = busy;
    el('Discard').disabled = busy || !(dirty || stale);
    el('Delete').hidden = !current;
    el('Delete').disabled = stale || busy;
    el('Save').disabled = locked || !dirty || !!issue || !name.value.trim() || ids.length < 2;
    el('Save').textContent = current ? 'Save changes' : 'Save space';
    name.parentElement.hidden = !current && ids.length < 2;
    if (initialEffect && playback && ready && !busy) {
      initialEffect = false;
      const session = selectedPlayback().match;
      if (session) {
        if (session.speed_mps) speeds.set(session.effect, session.speed_mps);
        showEffects(session.audio_requirement === 'required' || !!session.audio_source, session.effect);
        if (session.origin_id && ids.includes(session.origin_id)) el('Origin').value = session.origin_id;
      }
    }
    el('Modes').hidden = !catalog?.music_effects?.length;
    el('Music').disabled = el('Effects').disabled = locked;
    el('Effect').disabled = locked || !ready;
    el('SpeedLabel').hidden = !speedEffect();
    el('Source').hidden = !pulse() || ids.length < 2;
    el('Origin').disabled = locked || !ready;
    const syncBeat = el('Effect').value === 'Stream: Sync Beat';
    el('MusicNote').hidden = !music && !syncBeat;
    el('MusicNote').textContent = syncBeat
      ? '60 BPM · One cyan beat, then three white. Watch for all lights to turn on together.'
      : canSync()
      ? 'Preview uses a 120 BPM beat. Sync follows your music.'
      : 'Preview uses a 120 BPM test beat. Enable an audio input to sync your lights.';
    el('Speed').disabled = locked || !ready;
    el('Play').disabled = locked || !ready || !!issue || badSpeed();
    liveControls();
    const selected = direct() && catalog.displays.find(d => d.id === single);
    el('Count').textContent = selected ? selected.count + (selected.count === 1 ? ' light' : ' lights')
      : ids.length + (ids.length === 1 ? ' display' : ' displays');
    el('Editor').classList.toggle('edited', dirty || stale);
    el('Editor').classList.toggle('saved', !!current);
    if (issue) status(issue, true);
    else if (catalog && !busy) {
      if (!catalog.displays.length) status('Add a display to try an effect.');
      else if (ids.length === 1) status('Play this display or add another to save a space.');
      else if (dirty) status(current ? 'Unsaved changes' : 'Preview this selection or save it for later.');
      else status(current ? 'Saved in this engine.' : 'Choose a display to get started.');
    }
  }

  function stopClip() {
    playing?.abort();
    playing = null;
    cancelFrames?.();
    cancelFrames = null;
    stage.frame(null);
    el('Play').textContent = 'Play preview';
    el('Hint').hidden = false;
  }

  function stop() {
    clearTimeout(timer);
    pendingLayout?.abort();
    pendingLayout = null;
    stopClip();
  }

  async function request(path, method, body, signal, binary = false) {
    let root = './api/spaces';
    if (path === '/playback' && method !== 'POST') root = './api';
    else if (direct() && method === 'POST' && (path === '/preview' || path === '/playback')) {
      root = './api/displays/' + encodeURIComponent(single);
    }
    const response = await fetch(relUrl(root + path), {
      method, signal,
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body && JSON.stringify(body),
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const error = new Error(payload?.error || (response.status ? `Request failed (HTTP ${response.status})` : 'Request failed'));
      error.conflict = response.status === 409;
      throw error;
    }
    return binary ? new Uint8Array(await response.arrayBuffer()) : response.json();
  }

  function fail(error) {
    if (error.conflict) stale = true;
    controls();
    status(error.message, true);
  }

  function selection() {
    if (direct()) return { revision: catalog.display_revision };
    return { revision: catalog.revision, display_ids: ids, placements };
  }

  const pulse = () => music && el('Effect').value === catalog?.pulse_effect;
  const speedEffect = () => pulse() || (!!catalog?.wave_effect && el('Effect').value === catalog.wave_effect);
  const badSpeed = () => speedEffect() && !(el('Speed').valueAsNumber > 0 && el('Speed').valueAsNumber <= 100);
  const feeds = () => (catalog?.input_providers || []).filter(p => p.signal === 'audio' && p.available);
  const inputLabel = id => catalog?.input_providers?.find(p => p.id === id)?.label || id;
  const canSync = () => feeds().length > 0;
  const optionalAudio = () => catalog?.stream_presets?.some(p => p.id === el('Effect').value);
  function inputControls(session, blocked) {
    const picker = el('Input');
    const optional = optionalAudio();
    const compatible = session?.effect === el('Effect').value && session.input_guard;
    const changed = picker.dataset.effect !== el('Effect').value;
    picker.dataset.effect = el('Effect').value;
    const selected = compatible ? session.inputs?.audio || '' : (optional && changed ? '' : picker.value);
    const choices = feeds().map(p => new Option(p.label, p.id));
    if (compatible && selected && !choices.some(o => o.value === selected)) {
      choices.push(new Option(inputLabel(selected) + ' (offline)', selected));
    }
    if (optional) choices.unshift(new Option('No audio', ''));
    const signature = JSON.stringify(choices.map(o => [o.value, o.text]));
    if (picker.dataset.options !== signature) {
      picker.replaceChildren(...choices);
      picker.dataset.options = signature;
    }
    if (choices.some(o => o.value === selected)) picker.value = selected;
    el('InputRow').hidden = !(music || optional) || !choices.length;
    picker.disabled = busy || !ready || offline || !!liveAction || (blocked && !compatible);
    picker.onchange = () => {
      stopClip();
      if (compatible) {
        changePlayback('PATCH', { session_id: session.session_id, if_control: session.input_guard,
          inputs: picker.value ? { audio: picker.value } : {} });
      }
    };
  }

  function showEffects(useMusic, preferred) {
    music = useMusic && !!catalog.music_effects?.length;
    el('Music').setAttribute('aria-pressed', String(music));
    el('Effects').setAttribute('aria-pressed', String(!music));
    const names = music ? catalog.music_effects : catalog.preview_effects;
    el('Effect').replaceChildren(...names.map(k => new Option(
      k === catalog.wave_effect ? 'Wave' : k === 'Stream: Sync Beat' ? 'Sync Beat' : k, k)));
    if (!music) {
      for (const p of catalog.stream_presets || []) el('Effect').add(new Option(p.name, p.id));
    }
    if (names.includes(preferred) || (!music && catalog.stream_presets?.some(p => p.id === preferred))) {
      el('Effect').value = preferred;
    }
    el('Speed').value = speeds.get(el('Effect').value) ?? (pulse() ? 3 : 1);
  }

  function effectRequest() {
    const body = { ...selection(), effect: el('Effect').value };
    if (speedEffect()) body.speed_mps = el('Speed').valueAsNumber;
    if (pulse()) body.origin_id = el('Origin').value;
    return body;
  }

  function describe(row) {
    const provider = inputLabel(row.inputs?.audio || row.audio_source);
    const state = { waiting: 'Waiting for ' + (provider || 'audio'), starting: 'Connecting', pausing: 'Pausing',
      playing: provider ? provider + ' live' : 'Live', stopping: 'Stopping' }[row.state];
    const label = row.effect === catalog?.wave_effect ? 'Wave' :
      catalog?.stream_presets?.find(p => p.id === row.effect)?.name || row.effect;
    const effect = row.speed_mps ? label + ' · ' + row.speed_mps + ' m/s' : label;
    const space = catalog?.spaces.find(s => 'space:' + s.id === row.target_id);
    const names = space?.name || row.display_ids.map(id =>
      catalog?.displays.find(d => d.id === id)?.name || 'Unavailable display').join(', ');
    return [names, effect, state].join(' · ');
  }

  function otherSessions(rows) {
    const box = el('Sessions');
    box.hidden = !rows.length;
    // Keep button focus and touch targets stable across status polls.
    const old = new Map([...box.children].map(node => [node.dataset.session, node]));
    for (const row of rows) {
      const key = row.session_id;
      let node = old.get(key);
      if (!node) {
        node = document.createElement('div');
        node.dataset.session = key;
        const stop = document.createElement('button');
        stop.type = 'button';
        stop.className = 'warn';
        stop.onclick = () => changePlayback('DELETE', { session_id: key });
        node.append(document.createElement('span'), stop);
        box.append(node);
      }
      old.delete(key);
      node.firstChild.textContent = describe(row);
      const stop = node.lastChild;
      stop.textContent = row.inputs?.audio || row.audio_source ? 'Stop sync' : 'Stop live';
      stop.setAttribute('aria-label', stop.textContent + ' · ' + node.firstChild.textContent);
      stop.disabled = !!liveAction || row.state === 'stopping';
    }
    for (const node of old.values()) node.remove();
  }

  function liveControls() {
    const { sessions, match, conflicts, failure } = selectedPlayback();
    const session = match || (!playback?.sessions && conflicts[0]);
    const blocked = !!session || conflicts.length > 0;
    inputControls(session, blocked);
    otherSessions(sessions.filter(row => row !== session));
    const partial = ready && layout.outputs?.filter(o => o.selected < o.total);
    const needsConsent = !!partial?.length;
    el('Partial').hidden = blocked || !needsConsent;
    if (needsConsent) {
      const excluded = partial.map(o => {
        const n = o.total - o.selected;
        const device = catalog.displays.find(d => d.source === 'device' && d.device_ids[0] === o.device_id);
        return n + (n === 1 ? ' other light on ' : ' other lights on ') + (device?.name || 'this device');
      });
      el('Warning').textContent = 'Allow ' + excluded.join(' and ') + ' to go dark during playback.';
    }
    el('Start').hidden = blocked;
    el('Start').textContent = music ? 'Sync lights' : 'Play on lights';
    el('Start').disabled = blocked || !playback || offline || !!liveAction || el('Play').disabled || !layout?.outputs?.length ||
      (music && !canSync()) || (needsConsent && !el('Blackout').checked);
    el('Stop').hidden = !session;
    el('Stop').dataset.session = session?.session_id || '';
    el('Stop').textContent = session?.inputs?.audio || session?.audio_source ? 'Stop sync' : 'Stop live';
    el('Stop').disabled = !!liveAction || session?.state === 'stopping';
    let text = offline ? 'Playback status unavailable' : liveError ||
      (badSpeed() ? 'Enter a speed above 0 and up to 100 m/s.' : '');
    if (session) text = describe(session) + (text ? ' — ' + text : '');
    else if (!text && blocked) text = 'Some of these lights are already in use by ' + conflicts.map(describe).join(' and ') + '.';
    else if (!text) text = failure?.error || (!playback?.sessions && playback?.error) || '';
    el('Live').textContent = text;
    el('Live').hidden = !text;
    el('Live').classList.toggle('active', session?.state === 'playing' && !liveError && !offline);
    el('Live').classList.toggle('waiting', !!session && session.state !== 'playing' && !liveError && !offline);
  }

  async function refreshPlayback(keepError = false) {
    clearTimeout(poll);
    if (!visible() || liveAction) return;
    const version = ++readVersion;
    try {
      const result = await request('/playback', 'GET');
      if (version !== readVersion) return;
      const roster = value => (value?.sessions || []).map(row => row.session_id + ':' + row.state).join(',');
      if (!keepError && (playback?.session_id !== result.session_id || playback?.state !== result.state ||
          roster(playback) !== roster(result))) {
        liveError = '';
      }
      playback = result;
      offline = false;
    } catch {
      if (version !== readVersion) return;
      offline = true;
    }
    if (initialEffect && playback && ready) controls();
    else liveControls();
    // Recover a missed transition even if the WebSocket disconnected during startup.
    const pending = selectedPlayback().sessions.some(row => ['starting', 'stopping'].includes(row.state));
    if (visible()) poll = setTimeout(() => refreshPlayback(), pending ? 750 : 5000);
  }

  async function changePlayback(method, body) {
    if (liveAction) return;
    ++readVersion;
    liveAction = method;
    liveError = '';
    el('Blackout').checked = false;
    liveControls();
    try {
      await request('/playback', method, body);
    } catch (error) {
      liveError = error.message;
    } finally {
      liveAction = null;
      // A write returns one session. Refresh the entire roster before re-enabling actions.
      await refreshPlayback(!!liveError);
      if (visible() && !el('Live').hidden) el('Live').scrollIntoView({ block: 'nearest' });
    }
  }

  el('Blackout').onchange = liveControls;
  el('Start').onclick = () => {
    if (el('Start').disabled || el('Start').hidden) return;
    const body = effectRequest();
    if (current && !dirty) {
      delete body.display_ids;
      delete body.placements;
      body.space_id = current;
    }
    if ((music || optionalAudio()) && el('Input').value) body.inputs = { audio: el('Input').value };
    if (!el('Partial').hidden && el('Blackout').checked) body.blackout_unselected = true;
    changePlayback('POST', body);
  };
  el('Stop').onclick = event => changePlayback('DELETE', { session_id: event.currentTarget.dataset.session });

  function select(id) {
    const member = layout?.members.find(m => m.id === id);
    if (!member) return;
    target.value = id;
    const t = placements[id] || member;
    const values = [...t.position, ...t.rotation, ...t.scale];
    fields.forEach((field, i) => { field.value = values[i]; });
    el('Shape').hidden = member.count === 1;
    stage.select(id);
    controls();
  }

  function preview(delay = 0) {
    stop();
    ready = false;
    controls();
    if (!visible() || !ids.length || problem()) return;
    const controller = new AbortController();
    pendingLayout = controller;
    async function load() {
      try {
        const result = await request('/preview', 'POST', selection(), controller.signal);
        if (controller !== pendingLayout) return;
        layout = result;
        ready = true;
        const prior = target.value;
        const options = layout.members.map((m, i) =>
          new Option((i + 1) + ' · ' + catalog.displays.find(d => d.id === m.id).name, m.id));
        target.replaceChildren(...options);
        el('Placement').hidden = direct();
        stage.set(layout, !direct());
        const id = ids.includes(prior) ? prior : ids[0];
        // Keep the caret and partially typed decimals during debounced placement edits.
        if (delay && id === prior) {
          target.value = id;
          stage.select(id);
          controls();
        } else select(id);
        el('Note').textContent = direct() ? 'Preview an effect without changing the lights.'
          : ids.some(k => !placements[k])
          ? 'Unplaced displays start in a row. Drag a marker in Top view to move it.'
          : 'Positions are in meters. Your original display maps stay unchanged.';
      } catch (error) {
        if (controller === pendingLayout) fail(error);
      }
    }
    if (delay) timer = setTimeout(load, delay);
    else load();
  }

  function roster() {
    const list = document.createDocumentFragment();
    const all = [...primaryDisplays(catalog.displays), ...catalog.displays.filter(d => !d.primary)];
    for (const id of ids) {
      if (!all.some(d => d.id === id)) all.unshift({ id, name: 'Unavailable display', missing: true });
    }
    const extra = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = 'More displays';
    extra.append(summary);
    extra.open = !!members.querySelector('details[open]');
    for (const d of all) {
      const label = document.createElement('label'), tick = document.createElement('input');
      tick.type = 'checkbox';
      tick.value = d.id;
      tick.checked = ids.includes(d.id);
      const overlap = d.conflicts?.some(k => ids.includes(k));
      tick.disabled = !tick.checked && (!!d.missing || overlap);
      const note = document.createElement('small');
      note.textContent = d.missing ? 'Unavailable' : overlap ? 'Shares lights' :
        d.count + (d.count === 1 ? ' light' : ' lights');
      label.append(tick, document.createTextNode(d.name), note);
      if (d.primary === false) {
        extra.append(label);
        if (tick.checked) extra.open = true;
      } else list.append(label);
      tick.onchange = () => {
        if (tick.checked) ids.push(d.id);
        else {
          ids = ids.filter(k => k !== d.id);
          delete placements[d.id];
        }
        dirty = true;
        roster();
        const replacement = Array.from(members.querySelectorAll('input')).find(input => input.value === d.id);
        replacement?.focus({ preventScroll: true });
      };
    }
    if (extra.childElementCount > 1) list.append(extra);
    const scroll = members.scrollTop;
    members.replaceChildren(list);
    members.scrollTop = scroll;
    const origin = el('Origin').value;
    const names = ids.map(k => all.find(d => d.id === k).name);
    el('Summary').textContent = names.join(' · ');
    el('Origin').replaceChildren(...ids.map((id, i) => new Option(names[i], id)));
    if (ids.includes(origin)) el('Origin').value = origin;
    invalid = false;
    el('Blackout').checked = false;
    liveError = '';
    layout = null;
    stage.set(null);
    el('Placement').hidden = true;
    el('Note').textContent = 'Preview an effect without changing the lights.';
    el('Hint').textContent = viewHint(el('Top').getAttribute('aria-pressed') === 'true');
    preview();
  }

  function openSpace(id) {
    single = catalog.displays.some(d => d.id === id) ? id : '';
    const saved = catalog.spaces.find(s => s.id === id);
    current = saved?.id || '';
    name.value = saved?.name || '';
    ids = single ? [single] : [...(saved?.display_ids || [])];
    placements = { ...saved?.placements };
    el('Choices').open = (!single && !saved) || !!saved?.issue || matchMedia('(min-width: 821px)').matches;
    el('Shape').open = false;
    dirty = false;
    target.replaceChildren();
    roster();
  }

  async function sync(method = 'GET', id = choice(), display) {
    if (busy) return;
    busy = true;
    stop();
    controls();
    const read = method === 'GET', deleting = method === 'DELETE';
    status(read ? 'Loading spaces…' : 'Saving…');
    try {
      const path = read || !current ? '' : '/' + encodeURIComponent(current);
      const body = read ? undefined : deleting ? { revision: catalog.revision } : { ...selection(), name: name.value.trim() };
      catalog = await request(path, method, body);
      busy = false;
      stale = false;
      library.replaceChildren(new Option('Choose displays', ''), ...displayOptions(catalog.displays,
        d => new Option(d.name + (d.missing ? ' · Missing lights' : ''), d.id), catalog.spaces));
      showEffects(display ? false : music, display?.effect || el('Effect').value);
      const first = primaryDisplays(catalog.displays).find(d => d.complete);
      const initial = first?.id || catalog.spaces[0]?.id || '';
      const raw = display?.id || id;
      const missingDisplay = (
        display || (typeof raw === 'string' && (raw.startsWith('display:') || raw.startsWith('device:')))
      ) && !catalog.displays.some(d => d.id === raw);
      let requested = raw == null || missingDisplay ? initial : raw;
      if (read && id == null && !display) {
        const destination = new URLSearchParams(location.search).get('destination');
        const tool = document.body.dataset.tool;
        const focus = new URLSearchParams(location.search).get('focus') || new URLSearchParams(location.search).get('target');
        if (tool === 'new-space') requested = '';
        else if (tool && focus) {
          const key = focus.startsWith('space:') ? focus.slice(6) : focus;
          requested = [...library.options].some(option => option.value === key) ? key : '';
        } else if (location.hash === '#new-space') requested = '';
        else if (location.hash === '#destinations' && destination) {
          const key = destination.startsWith('space:') ? destination.slice(6) : destination;
          if ([...library.options].some(option => option.value === key)) requested = key;
        }
      }
      openSpace(read ? requested : deleting ? '' : catalog.space_id);
      if (display && visible()) el('Scene').scrollIntoView({ block: 'center' });
    } catch (error) {
      busy = false;
      fail(error);
    }
    const changed = [...changes].some(([field, rev]) => catalog?.[field] !== rev);
    changes.clear();
    if (changed) invalidate();
  }

  function invalidate() {
    if (visible() && !dirty) sync();
    else {
      stop();
      stale = true;
      controls();
    }
  }

  function discardOK() {
    return !dirty || window.confirm('Discard unsaved changes to this space?');
  }
  library.onchange = () => {
    if (!discardOK()) library.value = dirty && single ? '' : choice();
    else if (stale) sync('GET', library.value);
    else openSpace(library.value);
  };
  el('New').onclick = () => {
    if (!discardOK()) return;
    if (stale) sync('GET', '');
    else openSpace('');
  };
  el('Reload').onclick = () => { refreshPlayback(); if (discardOK()) sync(); };
  el('Discard').onclick = () => stale ? sync() : openSpace(choice());
  el('Delete').onclick = () => {
    if (window.confirm('Delete this space? Its displays and their maps will stay available.')) sync('DELETE');
  };
  el('Save').onclick = () => sync(current ? 'PUT' : 'POST');
  name.oninput = () => { dirty = true; controls(); };
  target.onchange = () => {
    if (invalid) { target.value = stage.selected(); return; }
    select(target.value);
  };
  el('Reset').onclick = () => {
    delete placements[target.value];
    invalid = false;
    dirty = true;
    preview();
  };
  function move(id, x, y) {
    if (!ready || invalid || stale || busy || direct()) return;
    select(id);
    if (x === undefined) return;
    fields[0].value = x.toFixed(2);
    fields[1].value = y.toFixed(2);
    update();
  }
  function update() {
    const v = fields.map(f => f.valueAsNumber);
    dirty = true;
    invalid = !v.every(Number.isFinite) || v.slice(6).some(n => n <= 0);
    if (!invalid) placements[target.value] = {
      ...placements[target.value], position: v.slice(0, 3), rotation: v.slice(3, 6), scale: v.slice(6),
    };
    preview(130);
  }
  fields.forEach(f => { f.oninput = update; });
  function viewHint(top) {
    return top ? (direct() ? 'Top view' : 'Drag a marker to move') : 'Drag to rotate';
  }
  function view(top) {
    el('Orbit').setAttribute('aria-pressed', String(!top));
    el('Top').setAttribute('aria-pressed', String(top));
    el('Hint').textContent = viewHint(top);
    el('Hint').hidden = !!playing && top;
    stage.view(top);
  }
  el('Top').onclick = () => view(true);
  el('Orbit').onclick = () => view(false);
  function editEffect() {
    initialEffect = false;
    stopClip();
    liveError = '';
    controls();
  }
  function switchMode(useMusic) {
    effects.set(music, el('Effect').value);
    showEffects(useMusic, effects.get(useMusic));
    editEffect();
  }
  el('Music').onclick = () => switchMode(true);
  el('Effects').onclick = () => switchMode(false);
  el('Origin').onchange = editEffect;
  el('Effect').onchange = () => {
    el('Speed').value = speeds.get(el('Effect').value) ?? (pulse() ? 3 : 1);
    editEffect();
  };
  el('Speed').oninput = () => {
    speeds.set(el('Effect').value, el('Speed').value);
    editEffect();
  };
  el('Play').onclick = async () => {
    if (playing) return stopClip();
    const controller = new AbortController();
    playing = controller;
    el('Play').textContent = 'Stop preview';
    el('Hint').hidden = el('Top').getAttribute('aria-pressed') === 'true';
    try {
      const body = effectRequest();
      if (optionalAudio() && el('Input').value) body.inputs = { audio: el('Input').value };
      const bytes = await request('/preview', 'POST', body, controller.signal, true);
      if (controller !== playing) return;
      cancelFrames = playDisplayClip(bytes, catalog.preview_fps, layout.points.length, stage.frame, stopClip);
    } catch (error) {
      if (controller !== playing) return;
      stopClip();
      fail(error);
    }
  };

  return {
    canSelect: () => !busy && discardOK(),
    open(display) {
      refreshPlayback();
      if (display) {
        initialEffect = false;
        sync('GET', '', display);
      } else if (!dirty) sync();
      else if (!invalid && !stale) preview();
    },
    stop() {
      clearTimeout(poll);
      ++readVersion;
      stop();
    },
    refreshPlayback,
    changed(field, revision) {
      if (busy) changes.set(field, revision);
      else if (catalog && catalog[field] !== revision) invalidate();
    },
  };
}

// Points and transforms come from the engine. Top view moves a whole display as one unit.
function createSpaceStage(canvas, move, canMove) {
  const ctx = canvas.getContext('2d');
  const w = canvas.width, h = canvas.height;
  let layout, selected, colors, drag, top = false, yaw = -0.42, pitch = 0.38;
  let projection, markers = [], showMarkers = true;
  const hue = i => (185 + 103 * i) % 360;

  function camera() {
    const a = top ? 1 : Math.cos(yaw), b = top ? 0 : Math.sin(yaw);
    const c = top ? 0 : Math.cos(pitch), d = top ? 1 : Math.sin(pitch);
    const project = ([x, y, z]) => [x * a - y * b, (x * b + y * a) * d - z * c];
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const bounds = [...layout.points, ...layout.members.map(m => m.position)];
    for (const p of bounds) {
      for (const [u, v] of [project(p), project([p[0], p[1], 0])]) {
        x0 = Math.min(x0, u); x1 = Math.max(x1, u);
        y0 = Math.min(y0, v); y1 = Math.max(y1, v);
      }
    }
    const scale = Math.min((w - 134) / Math.max(2, x1 - x0), (h - 142) / Math.max(1.5, y1 - y0));
    function view(p) {
      const [u, v] = project(p);
      return [w / 2 + (u - (x0 + x1) / 2) * scale, h / 2 - 12 + (v - (y0 + y1) / 2) * scale];
    }
    // Bound the grid density even for large outdoor installations.
    const step = 2 ** Math.ceil(Math.log2(50 / scale));
    const mid = layout.members[0].position.map(v => Math.round(v / step) * step);
    const grid = [];
    for (let i = -18; i <= 18; i++) {
      const x = mid[0] + i * step, y = mid[1] + i * step;
      grid.push([view([x, mid[1] - 18 * step, 0]), view([x, mid[1] + 18 * step, 0])],
                [view([mid[0] - 18 * step, y, 0]), view([mid[0] + 18 * step, y, 0])]);
    }
    projection = { scale, grid, step, points: layout.points.map(view) };
    markers = layout.members.map(m => view(m.position));
  }

  function dot(x, y, r, fill, stroke) {
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fillStyle = fill;
    ctx.fill();
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 2.5; ctx.stroke(); }
  }

  function paint() {
    ctx.clearRect(0, 0, w, h);
    ctx.font = '500 24px system-ui';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = '#9aa7bd';
    if (!layout) {
      ctx.fillText('Choose a display to preview', w / 2, h / 2);
      return;
    }
    const { grid, points, scale, step } = projection;
    ctx.beginPath();
    grid.forEach(([p, q]) => { ctx.moveTo(...p); ctx.lineTo(...q); });
    ctx.strokeStyle = '#7dafe22b';
    ctx.lineWidth = 1;
    ctx.stroke();
    layout.members.forEach(({ id, start, count }, i) => {
      const dx = drag?.id === id ? drag.dx : 0, dy = drag?.id === id ? drag.dy : 0;
      const r = count === 1 ? 16 : count < 50 ? 7 : count < 800 ? 4.7 : 3.3;
      for (let k = start; k < start + count; k++) {
        const [u, v] = points[k], j = k * 3;
        const color = colors ? `rgb(${colors[j]},${colors[j + 1]},${colors[j + 2]})` : `hsl(${hue(i)},88%,69%)`;
        ctx.globalAlpha = 0.12;
        dot(u + dx, v + dy, r * 2.2, color);
        ctx.globalAlpha = 1;
        dot(u + dx, v + dy, r, color);
      }
    });
    if (!colors && showMarkers) {
      ctx.font = 'bold 23px system-ui';
      markers.forEach(([x, y], i) => {
        const id = layout.members[i].id;
        if (drag?.id === id) { x += drag.dx; y += drag.dy; }
        const tint = `hsl(${hue(i)},90%,72%)`;
        const offset = top ? 0 : 36;
        dot(x, y + offset, 21, id === selected ? tint : '#121e33', tint);
        ctx.fillStyle = id === selected ? '#08101f' : '#fff';
        ctx.fillText(i + 1, x, y + offset);
      });
    }
    ctx.fillStyle = '#bdcce0';
    ctx.font = '500 21px system-ui';
    ctx.textAlign = 'left';
    ctx.fillRect(22, h - 30, scale * step, 2);
    ctx.fillText(step + ' m', 30 + scale * step, h - 30);
  }

  function pointer(e) {
    const rect = canvas.getBoundingClientRect();
    return [(e.clientX - rect.left) * w / rect.width, (e.clientY - rect.top) * h / rect.height];
  }
  canvas.onpointerdown = e => {
    if (!layout || !e.isPrimary || e.button !== 0) return;
    const [x, y] = pointer(e);
    let hit;
    if (top) {
      if (!canMove()) return;
      let distance = 22 * w / canvas.clientWidth;
      markers.forEach(([u, v], i) => {
        const d = Math.hypot(x - u, y - v);
        if (d < distance || (d === distance && layout.members[i].id === selected)) {
          hit = layout.members[i];
          distance = d;
        }
      });
      if (!hit) return;
    }
    drag = { pointer: e.pointerId, x, y, yaw, pitch, id: hit?.id, origin: hit?.position, dx: 0, dy: 0 };
    canvas.setPointerCapture(e.pointerId);
  };
  canvas.onpointermove = e => {
    if (drag?.pointer !== e.pointerId) return;
    const [x, y] = pointer(e);
    drag.dx = x - drag.x;
    drag.dy = y - drag.y;
    if (!top) {
      yaw = drag.yaw + drag.dx * 0.008;
      pitch = Math.max(0.12, Math.min(1.48, drag.pitch + drag.dy * 0.006));
      camera();
    }
    paint();
  };
  canvas.onpointerup = e => {
    if (drag?.pointer !== e.pointerId) return;
    const { id, origin, dx, dy } = drag;
    drag = null;
    if (id && Math.hypot(dx, dy) > 3) move(id, origin[0] + dx / projection.scale, origin[1] + dy / projection.scale);
    else if (id) move(id);
  };
  canvas.onlostpointercapture = () => { if (drag) { drag = null; paint(); } };
  return {
    set(value, editable = true) {
      layout = value;
      showMarkers = editable;
      drag = null;
      if (layout) camera();
      paint();
    },
    view(value) { top = value; drag = null; if (layout) camera(); paint(); },
    selected: () => selected,
    select(id) { selected = id; paint(); },
    frame(rgb) { colors = rgb; paint(); },
  };
}
