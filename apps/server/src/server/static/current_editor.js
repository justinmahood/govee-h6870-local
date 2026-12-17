'use strict';

function createCurrentEditor(state, get, element, refresh, navigate, redraw) {
  const tools = get('controls'), undo = get('undo'), review = get('review');
  const effects = get('effects'), notice = get('notice');
  let context, selected, catalog, loading, busy = false, inverse, tileKey, gesture, modal;
  let timeout, scenes, music, started;

  const studio = createWorkspaceLibrary(get, () => render(selected), (live, settings) => {
    navigate('control');
    commit(live, {animation: settings});
  });
  get('editCopy').onclick = () => {
    if (!context) return;
    studio.remember(selected, studio.copy(context));
    navigate('library');
  };
  get('saveCurrent').onclick = () => {
    get('editCopy').click();
    get('lookName').focus();
  };

  get('music').onclick = async () => {
    const observed = context;
    if (!observed?.ready || busy) return;
    get('music').disabled = true;
    try {
      const data = await readCurrent('sendspin/targets', AbortSignal.timeout(8000));
      if (context?.scope !== observed.scope || !context.ready || document.body.dataset.workspace !== 'control') return;
      music = musicResponse(data, context);
      inverse = null;
      render(selected);
      get('returnLive').focus({preventScroll: true});
      get('response').scrollIntoView({block: 'center'});
    } catch (error) {
      message(error.message, true);
    } finally {
      get('music').disabled = !context?.ready;
    }
  };
  get('returnLive').onclick = () => {
    music = null;
    render(selected);
    get('choose').focus({preventScroll: true});
  };
  get('origin').onchange = () => {
    if (music) commit(context, {animation: {effect: music.effect, style: music.style, origin_id: get('origin').value}});
  };

  function message(text, error = false) {
    clearTimeout(timeout);
    notice.textContent = text;
    notice.classList.toggle('error', error);
    notice.hidden = !text;
    if (text && !error) timeout = setTimeout(() => { notice.hidden = true; }, 4200);
  }
  notice.onclick = () => message('');

  async function load() {
    const request = new AbortController();
    loading = request;
    const timer = setTimeout(() => request.abort(), 8000);
    try {
      const data = await readCurrent('spaces', request.signal);
      if (loading !== request) return;
      if (!data.preview_effects || data.revision !== state.revision) throw new Error();
      catalog = data;
      state.setCatalog(catalog);
      loading = null;
      redraw();
    } catch {
      if (loading !== request) return;
      get('access').textContent = 'Waiting for the effect catalog…';
      setTimeout(() => { if (loading === request && state.connected) load(); }, 2500);
    } finally {
      clearTimeout(timer);
    }
  }

  async function commit(observed, action, reverting = false) {
    if (busy || !observed) return;
    if (observed.signature !== context?.signature) {
      message('The lights changed. Review the current output.', true);
      render(selected);
      return;
    }
    if (observed.privateCopy) {
      if (action.animation) studio.choose(action.animation);
      return;
    }
    busy = true;
    tools.disabled = undo.disabled = get('take').disabled = get('stop').disabled = get('retrySave').disabled = true;
    inverse = null;
    message('');
    try {
      if (observed.music && !action.tuning) {
        if (!context?.ready || observed.signature !== context.signature || !action.animation) {
          throw new Error('Music settings changed. Reopen the response.');
        }
        const request = musicRequest(observed.music, action.animation, catalog.pulse_effect);
        const data = await sendControl(request);
        if (context?.scope === observed.scope && music === observed.music) {
          music = musicResponse(data, context);
          message('Music response saved for ' + observed.view.name);
        }
        return;
      }
      const result = await runControl(observed, action, () => context);
      if (action.animation && result.session_id && observed.view.id === selected) started = result.session_id;
      if (!reverting) inverse = controlUndo(observed, action);
      if (action.tuning && result.display?.unsaved_preferences) {
        message('Applied on ' + observed.view.name + ' but could not save. Retry from Control.', true);
      } else if (action.take) message(takeControlMessage(result), result.local !== 'reclaimed' ||
        result.departure === 'unconfirmed');
      else if (reverting) message('Undone on ' + observed.view.name);
      else if (result.display?.state_pending) message('Waiting for the lights to respond…');
    } catch (error) {
      if (observed.music && !action.tuning) music = null;
      const reason = error.name === 'TimeoutError' || error.name === 'TypeError' ?
        'Couldn’t confirm the result. Check the lights before trying again.' : error.message;
      message(observed.view.name + ' · ' + reason, true);
    } finally {
      busy = false;
      refresh();
    }
  }

  undo.onclick = () => {
    if (inverse && inverse.signature === context?.signature) commit(context, inverse.action, true);
  };
  get('retrySave').onclick = () => commit(context, {retry: true});
  get('stop').onclick = () => commit(context, {stop: true});
  get('power').onclick = () => commit(context, {light: {on: !allOn(context.view)}});
  get('recall').onclick = () => commit(context, {light: {recall_saved_solid: true}});
  get('scene').onchange = event => {
    if (event.target.value) commit(gesture?.observed || context, {light: {scene: event.target.value}});
    gesture = null;
    event.target.value = '';
  };
  const allOn = view => view.members.every(m => m.row?.on);
  const rgb = hex => hex.slice(1).match(/../g).map(k => parseInt(k, 16));
  for (const color of ['#fff3e4', '#ffbb6c', '#ff4657', '#fa65be', '#8b61ff', '#298dff', '#28e4bc']) {
    const b = element('button');
    b.style.background = color;
    b.setAttribute('aria-label', 'Solid ' + color);
    b.onclick = () => commit(context, {light: {rgb: rgb(color)}});
    get('colors').append(b);
  }

  const animation = (c, effect, style, speed) => ({effect, style,
    speed_mps: effect === c.catalog.wave_effect ? speed ?? 1 :
      effect === c.catalog.pulse_effect ? speed ?? 3 : undefined});
  function choose(c, effect) {
    if (!c || effect === c.effect && c.editable) return;
    commit(c, {animation: animation(c, effect, c.style)});
  }
  const library = createEffectLibrary(effect => choose(modal, effect), () => {
    if (modal) commit(modal, {animation: animation(modal, modal.effect, {...library.style}, modal.metric)});
  });
  for (const button of [get('browse'), get('palette')]) {
    button.addEventListener('click', () => { modal = context; }, true);
  }

  // Keep a drag bound to the original target even when socket events replace
  // the editor underneath it. Emit one write when the value is committed.
  function gestureStart(input) {
    gesture = {input, observed: context};
  }
  for (const id of ['speed', 'brightness', 'kelvin', 'color', 'scene', ...Object.keys(tuningFields)]) {
    const input = get(id);
    input.onpointerdown = () => gestureStart(input);
    input.onkeydown = () => { gestureStart(input); };
    input.onpointercancel = () => { gesture = null; render(selected); };
    input.onpointerup = () => {
      const pending = gesture;
      if (input.type === 'range') setTimeout(() => { if (gesture === pending) gesture = null; }, 0);
    };
    if (id === 'scene') continue;
    input.oninput = () => {
      if (gesture?.input !== input) gestureStart(input);
      if (id !== 'color') readout(id);
    };
    input.onchange = () => {
      const c = gesture?.input === input ? gesture.observed : context;
      gesture = null;
      if (!c) return;
      const value = input.valueAsNumber;
      if (Object.hasOwn(tuningFields, id)) {
        commit(c, {tuning: {key: id, value}});
      } else if (id === 'speed') {
        const style = c.metric != null ? c.style : {...c.style, speed: value};
        commit(c, {animation: animation(c, c.effect, style, value)});
      } else {
        commit(c, {light: id === 'color' ? {rgb: rgb(input.value)} : {[id]: value}});
      }
    };
  }

  function readout(id, mixed = false) {
    const output = tuningFields[id]?.[2] || {speed: 'units', brightness: 'level', kelvin: 'temperature'}[id];
    const unit = id === 'front_yaw_deg' ? '°' : id === 'kelvin' ? ' K' :
      id === 'speed' && context.metric != null ? ' m/s' : '%';
    get(output).value = mixed ? 'Mixed' : get(id).value + unit;
  }

  function slider(id, value, min, max, step) {
    const input = get(id);
    if (gesture?.input === input && gesture.observed?.signature === context.signature) return;
    input.min = min;
    input.max = max;
    input.step = step;
    input.value = value ?? (min + max) / 2;
    input.classList.toggle('mixed', value == null);
    readout(id, value == null);
  }

  function tiles(c, options, locked) {
    const favorites = [catalog.wave_effect, '3D: Rings', '3D: Aurora', '3D: Spin', 'Stream: Twinkle', 'Stream: Fire'];
    const names = [...new Set([...(c.music ? [] : favorites), ...options].filter(k => options.includes(k)))].slice(0, 6);
    if (options.includes(c.effect) && !names.includes(c.effect)) names[names.length - 1] = c.effect;
    const key = JSON.stringify([!!c.music, names]);
    if (key !== tileKey) {
      tileKey = key;
      effects.replaceChildren();
      for (const name of names) {
        const button = element('button', library.label(name));
        const canvas = element('canvas');
        canvas.setAttribute('aria-hidden', 'true');
        paintCover(canvas, name === catalog.wave_effect ? 'Wave' : name, true);
        button.prepend(canvas);
        button.value = name;
        button.onclick = () => choose(context, name);
        effects.append(button);
      }
    }
    for (const tile of effects.children) {
      tile.setAttribute('aria-pressed', String(tile.value === c.effect));
      tile.disabled = locked;
    }
  }

  get('take').onclick = () => {
    modal = context;
    const {view, claims, take, visitors} = modal;
    get('reviewTitle').textContent = get('take').textContent + '?';
    const impact = get('impact');
    impact.replaceChildren();
    function detail(name, text) {
      impact.append(element('strong', name), element('p', text));
    }
    if (take) {
      const reason = visitors[0].one_way ? 'Ignore this feed until it stops.' :
        'Leave the Music Assistant group for this entire destination. Music elsewhere can continue.';
      detail(view.name, reason + ' A previous effect may resume.');
    } else {
      for (const {owner, run} of claims) {
        const other = owner.members.filter(m => !view.members.some(v => v.id === m.id));
        detail(owner.name, 'Stop ' + currentEffect(run.effect) + ' for the whole ' +
          (owner.space ? 'Space' : 'display') + '.' + (other.length ? ' ' +
          other.map(m => m.row.name).join(', ') + ' will return to their previous state.' : ''));
      }
      get('replacement').replaceChildren(...allEffects(catalog).map(n => new Option(library.label(n), n)));
      get('destination').textContent = view.name;
    }
    detail(take ? 'Affected outputs' : 'New playback', view.members.map(m => m.row.name).join(', '));
    get('newEffect').hidden = !!take;
    get('confirm').textContent = take ? 'Take control' : 'Stop and start on ' + view.name;
    review.showModal();
  };
  get('cancel').onclick = () => review.close();
  get('confirm').onclick = () => {
    review.close();
    commit(modal, modal.take ? {take: true} :
      {takeover: true, animation: animation(modal, get('replacement').value, modal.style)});
  };

  function allEffects(data) {
    return [...data.preview_effects, ...(data.stream_presets || []).map(p => p.id)];
  }

  async function loadScenes() {
    try {
      const result = await readCurrent('scenes', AbortSignal.timeout(8000));
      get('scene').replaceChildren(new Option('Onboard scenes…', ''),
        ...result.scenes.map(s => new Option(s.label, s.label)));
    } catch {
      scenes = null;
      message('Couldn’t load onboard scenes.', true);
    }
  }

  function links(view) {
    const link = page => workspacePath(page, view.id, view.id);
    const copying = document.body.dataset.workspace === 'library';
    get('designerLink').href = link('designer');
    get('designerLink').hidden = view.space || view.target.fixed;
    const layout = view.target.fixed || view.target.geometry_source === 'outputs';
    get('mapLink').textContent = view.space ? 'Arrange Space' : layout ? 'Edit layout' : 'Map display';
    get('mapLink').href = view.space ? link('spaces') : layout ? link('displays') : link('mapper');
    get('musicLink').href = link('destinations');
    get('playbackLink').href = link('playback');
    get('renderLink').href = link('stream');
    get('speechLink').href = link('speech');
    get('inputsLink').href = link('inputs');
    get('scenesLink').href = link('scenes');
    get('scenesLink').hidden = !view.target.capabilities?.onboard_scenes || copying;
    get('speechLink').hidden = get('inputsLink').hidden = get('renderLink').hidden = view.space || view.target.fixed || copying;
    get('music').hidden = get('mapLink').hidden = get('editCopy').hidden = get('playbackLink').hidden = copying;
  }

  function render(id, reload = false) {
    const view = state.describe(id);
    const copying = document.body.dataset.workspace === 'library';
    const live = document.body.dataset.workspace === 'control';
    if (selected !== id || !state.connected || !live) {
      music = null;
      inverse = null;
      started = null;
      if (selected !== id || !state.connected) message('');
    }
    selected = id;
    if (reload || !state.connected || catalog && catalog.revision !== state.revision) {
      loading?.abort();
      catalog = loading = null;
      tileKey = null;
    }
    if (view) links(view);
    if (state.connected && !catalog && !loading) load();
    context = currentControl(state, id, catalog);
    if (started && state.ready) {
      const result = state.registry.recent.find(s => s.session_id === started);
      if (result?.state === 'failed') message(result.error || 'Playback failed. Check the outputs.', true);
      if (result) started = null;
    }
    const copy = studio.open(copying ? context : null);
    if (copy) context = copy;
    for (const name of ['now', 'owners', 'interruptions', 'settings']) get(name).hidden = copying ||
      name === 'settings' && !get(name).childElementCount;
    get('privateActions').hidden = get('copy').hidden = get('collection').hidden = !copy;
    if (music && context?.scope !== music.scope) music = null;
    if (music) {
      context = {...context, music, effect: music.effect, style: music.style, metric: music.metric,
        signature: JSON.stringify([music.scope, music.revision, context.tuningSignature]), canWrite: true, editable: true, free: false,
        stop: false, take: false, takeover: false};
    }
    const c = context;
    get('response').hidden = !music;
    get('tools').hidden = !!music;
    get('powerRow').hidden = get('solids').hidden = !!music || copying;
    get('editCopy').disabled = !c || busy;
    get('saveCurrent').hidden = !live || !c?.editable;
    get('music').textContent = c?.take && !c.visitors[0].one_way ? 'Edit music response' : 'Music response';
    get('music').disabled = busy || !c?.ready;
    get('pulseOrigin').hidden = true;
    const syncBeat = c?.effect === 'Stream: Sync Beat';
    get('tuning').hidden = copying || !c?.tuning || syncBeat;
    if (!get('tuning').hidden) {
      get('audioTuning').hidden = !music;
      get('tuneTitle').textContent = 'Shared across effects · ' + view.name;
      for (const [key, [min, max]] of Object.entries(tuningFields)) slider(key, c.tuning[key], min, max, 1);
    }
    const locked = busy || !c?.ready;
    const dialogs = [review, get('paletteDialog'), get('libraryDialog')];
    if (dialogs.some(d => d.open) && (!state.connected || !c || c.signature !== modal?.signature)) {
      dialogs.forEach(d => d.close());
      message('The lights changed. Review the new output before continuing.', true);
    }
    undo.disabled = true;
    tools.disabled = locked || !c.canWrite;
    get('retrySave').hidden = !view?.target.unsaved_preferences || !!music || copying;
    get('retrySave').disabled = get('take').disabled = get('stop').disabled = locked;
    if (!c) {
      get('take').hidden = get('stop').hidden = true;
      get('access').textContent = state.connected ? 'Loading controls…' : 'Waiting for the engine…';
      return;
    }
    if (!locked && inverse) {
      if (c.identity !== inverse.identity || !inverse.matches(c) ||
          inverse.signature && inverse.signature !== c.signature) inverse = null;
      else {
        inverse.signature = c.signature;
        undo.disabled = !c.canWrite;
        undo.title = 'Undo ' + inverse.label + ' on ' + view.name;
      }
    }
    get('stop').hidden = !c.stop;
    get('take').hidden = !(c.take || c.takeover);
    get('take').textContent = c.take ? 'Take control' : view.space ? 'Take over Space' : 'Take over display';
    const hint = get('access');
    hint.textContent = (music || copying) ? '' :
      view.target.fixed && !view.target.complete ? 'This layout uses part of a device. Review unselected lights in Playback & inputs.' :
      c.takeover ? view.space ? 'Individual displays are playing. Edit them above or start one effect across this Space.' :
      'This display is part of another effect. Open its owner above to edit it together.' :
      c.take ? 'An external source is driving these lights.' :
      c.visitors.length ? 'Open the controlling display or Space to change this output.' :
      c.session?.state === 'waiting' ? 'Waiting for audio · ' + (c.session.inputs?.audio || 'Sendspin') :
      c.stop && !c.editable ? 'Stop this program to start a different effect.' :
      !c.canWrite ? view.problem || 'Waiting for control of these lights.' : '';
    get('power').textContent = allOn(view) ? 'Turn off' : 'Turn on';
    slider('brightness', c.brightness, 1, 100, 1);
    const caps = view.target.capabilities || {};
    const range = !view.space && caps.kelvin_range;
    get('whiteRow').hidden = !range;
    if (range) {
      const first = view.members[0].row?.kelvin;
      const value = view.members.every(m => m.row?.kelvin === first) ? first : null;
      slider('kelvin', value, range[0], range[1], 1);
    }
    get('scene').hidden = !caps.onboard_scenes;
    if (caps.onboard_scenes && !scenes) scenes = loadScenes();
    get('recall').hidden = !view.target.has_saved_solid;

    // Direct device streams use the live command vocabulary. Wave needs a
    // coordinated playback session and can't replace a device stream in place.
    const data = music ? {...catalog, music_effects: music.effects} : !copying && c.run && !c.session ? {...catalog,
      preview_effects: catalog.preview_effects.filter(k => view.target.stream_effects?.includes(k))} : catalog;
    library.configure(data, music ? 'music' : 'effects', {...c.style});
    library.setEffect(c.effect || '');
    if (copy) get('copyName').textContent = library.label(copy.effect);
    const fixed = !c.editable && !c.free;
    get('browse').disabled = fixed;
    get('palette').hidden = syncBeat || !!c.free || !c.effect || !music && !copying && (!!c.visitors.length || view.mixed);
    get('palette').disabled ||= fixed;
    if (music) showMusicResponse(get, {...music, live: c.visitors.some(v => v.owner_target_id === id &&
      !v.one_way && v.controller === 'sendspin')}, state, library.label(music.effect));
    tiles(c, music ? music.effects : allEffects(data), fixed);
    get('rate').hidden = copying ? false : music ? !catalog.preview_effects.includes(c.effect) && !c.effect.startsWith('preset:') &&
      ![catalog.pulse_effect, '3D Singing Tree', 'Beat Scroll', 'Center Burst', '3D Bass Ripples',
        '3D Candy Spin', '3D Rotating Radar', 'Beat Strobe & Glow'].includes(c.effect) :
      !c.effect || !!c.free || view.mixed || c.run?.execution === 'device_native' ||
        !!c.visitors.length && c.metric == null;
    if (syncBeat) get('rate').hidden = true;
    get('speed').disabled = !c.editable;
    if (c.metric != null) slider('speed', c.metric, Math.min(0.1, c.metric), Math.max(10, c.metric), 0.1);
    else slider('speed', c.style.speed, 0, 100, 1);
  }

  return render;
}
