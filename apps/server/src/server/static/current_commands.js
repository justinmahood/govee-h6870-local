'use strict';

// Bind edits to the observed owner and pinned outputs, not to the last active
// session in /playback. A silent input can still reserve its entire selection.
function currentControl(state, id, catalog) {
  const view = state.describe(id);
  if (!view || !catalog) return null;
  const {runs, sessions, external} = state.registry;
  const {space, target, members} = view;
  const keys = members.map(m => m.row?.local_id);
  const overlaps = r => r.owner_target_id === id || r.device_ids?.some(k => keys.includes(k));
  const exact = r => r.device_ids?.length === keys.length && keys.every(k => r.device_ids.includes(k));
  const destination = space ? catalog.spaces?.find(s => s.id === id.slice(6)) :
    catalog.displays?.find(d => d.id === id);
  const visitors = external.filter(overlaps);
  const direct = runs.filter(overlaps);
  // Waiting and temporary sessions need not have a corresponding live row.
  for (const s of sessions) {
    if ((s.target_id === id || overlaps(s)) && !direct.some(r => r.playback_id === s.session_id)) {
      direct.push({owner_target_id: s.target_id, playback_id: s.session_id, device_ids: s.device_ids,
        phase: s.state, effect: s.effect, actions: []});
    }
  }
  const claims = direct.map(run => {
    const owner = state.describe(run.owner_target_id);
    const session = sessions.find(s => s.session_id === run.playback_id && s.target_id === run.owner_target_id);
    const devices = run.device_ids || [];
    const matches = owner && devices.length === owner.members.length &&
      owner.members.every(m => devices.includes(m.row?.local_id));
    const stable = (run.phase === 'playing' || run.phase === 'waiting') &&
      !owner?.members.some(m => m.row?.state_pending || m.row?.reachable === false);
    const stoppable = matches && stable && (session ?
      session.device_ids.length === devices.length && session.device_ids.every(k => devices.includes(k)) &&
        session.state === run.phase && session.effect === run.effect :
      !!run.guard && run.actions?.includes('stop') && owner.target.control?.guard === run.guard);
    return {run, owner, session, stoppable};
  });
  const own = claims.length === 1 && claims[0].run.owner_target_id === id && exact(claims[0].run)
    ? claims[0] : null;
  const visitor = visitors.length === 1 && visitors[0].owner_target_id === id &&
    exact(visitors[0]) ? visitors[0] : null;
  const take = visitor && view.actions.includes('take_control') && takeControlRequest(visitor, id);
  const busy = members.some(m => m.row?.state_pending || m.row?.reachable === false || !m.row);
  const unknown = members.some(m => {
    if (!m.row) return true;
    const c = m.row.control;
    if (c?.mode === 'external') return !visitors.length;
    if (c?.mode === 'direct' && !direct.some(r => r.playback_id === c.playback_id)) return true;
    if (m.source.kind === 'playback') return !direct.some(r => r.playback_id === m.session);
    return m.source.kind && m.source.kind !== 'direct' && !direct.length && !visitors.length;
  });
  const layout = destination && !destination.issue && (space || destination.complete && exact(destination)) &&
    catalog.revision === state.revision && catalog.display_revision;
  const available = !!layout && !busy && !unknown && !view.actual && !target.state_pending;
  const free = available && !visitors.length && !claims.length;
  const stop = available && !visitors.length && own?.stoppable;
  const takeover = available && !visitors.length && !own && claims.length > 0 &&
    (claims.length === 1 || claims.every(c => c.run.guard && c.run.actions?.includes('stop'))) &&
    claims.every(c => c.stoppable && c.run.owner_target_id && c.run.owner_target_id !== id);
  const session = own?.session;
  const run = own?.run;
  const editable = stop && !view.problem && (session ?
    !session.audio_source && session.audio_requirement !== 'required' :
    run.actions.includes('edit') && target.control?.actions.includes('edit'));
  const active = visitors.length ? null : session || view.playback;
  const preset = catalog.stream_presets?.find(p => p.name === run?.effect);
  const effect = visitors.length ? members[0]?.source?.effect_id :
    active?.effect || preset?.id || run?.effect || members[0]?.source?.effect_id;
  const format = active?.style || (view.owner && state.describe(view.owner)?.target) || target;
  const style = {speed: format.speed ?? 50, palette: format.custom_colors?.length ? 'Default' :
    format.palette || 'Default', custom_colors: format.custom_colors || []};
  const brightness = members.every(m => m.row?.brightness === members[0].row?.brightness)
    ? members[0]?.row?.brightness : null;
  const metric = active?.speed_mps ?? members[0]?.source?.speed_mps;
  const scope = JSON.stringify([id, keys, catalog.revision, catalog.display_revision]);
  // Exclude frame counters, delivery latency and other continuously changing telemetry.
  const identity = JSON.stringify([scope, visitors.map(v => [v.owner_target_id, v.control_session_id, v.guard]),
    claims.map(c => [c.run.owner_target_id, c.run.playback_id, c.run.guard, c.run.device_ids])]);
  const tuning = catalog.playback_tuning && !target.fixed && !view.actual && layout &&
    Object.keys(tuningFields).every(key => Number.isInteger(target[key])) ?
    Object.fromEntries(Object.keys(tuningFields).map(key => [key, target[key]])) : null;
  const tuningSignature = JSON.stringify([identity, tuning]);
  const signature = JSON.stringify([identity, tuning, target.unsaved_preferences, effect, style, metric,
    visitors.map(v => v.effect),
    claims.map(({run, session}) => [run.phase, run.effect, run.actions, session?.input_guard, session?.style]),
    members.map(m => [m.owner, m.session, m.source?.kind, m.title, m.row?.brightness, m.row?.on, m.row?.rgb,
      m.row?.kelvin, m.problem])]);
  return {view, catalog, claims, session, run, effect, style, metric, brightness, free, stop, takeover,
    take: available && take, editable, canWrite: free || stop && !view.problem && run.phase === 'playing',
    available, visitors,
    scope, identity, signature, tuning, tuningSignature, ready: state.ready};
}

const tuningFields = {
  music_sensitivity: [10, 300, 'gainValue', 'sensitivity'],
  music_smoothing: [0, 95, 'smoothValue', 'smoothing'],
  front_yaw_deg: [-180, 180, 'yawValue', 'facing angle'],
};

function controlRequest(context, action) {
  if (!context.ready) throw new Error('Waiting for an up-to-date view of the lights.');
  const {view, catalog, session, run} = context;
  const {id, space} = view;
  const base = 'displays/' + encodeURIComponent(id);
  const live = body => ({method: 'POST', path: base + '/live/command',
    body: run?.guard ? {...body, if_control: run.guard} : body});
  const revision = space ? catalog.revision : catalog.display_revision;
  if (action.tuning) {
    const {key, value} = action.tuning;
    if (!context.tuning || !Object.hasOwn(tuningFields, key) || !Number.isInteger(value) ||
        value < tuningFields[key][0] || value > tuningFields[key][1]) throw new Error('Check the tuning settings.');
    // A preference is independent of who owns the lights. Never stop or rebind a source.
    return space ? {method: 'PATCH', path: 'spaces/' + encodeURIComponent(id.slice(6)) + '/tuning',
      body: {revision, [key]: value}} : {method: 'POST', path: base + '/live/command', body: {[key]: value}};
  }
  if (action.retry && view.target.unsaved_preferences && !space) {
    return {method: 'POST', path: base + '/live/command', body: {retry_save: view.target.unsaved_preferences}};
  }
  if (action.take && context.take) return {method: 'POST', path: 'control/take', body: context.take};
  if (action.stop && context.stop) return stopRequest(context.claims);
  if (action.animation && (context.free || context.editable)) {
    const {effect, style, speed_mps} = action.animation;
    const settings = {effect, style};
    if (effect === catalog.wave_effect) settings.speed_mps = speed_mps ?? 1;
    if (session) return {method: 'PATCH', path: 'playback', body: {session_id: session.session_id, ...settings}};
    if (run) {
      const body = style.custom_colors.length ? {speed: style.speed, custom_colors: style.custom_colors} :
        {speed: style.speed, palette: style.palette};
      if (context.effect !== effect) body.effect = catalog.stream_presets?.find(p => p.id === effect)?.name || effect;
      return live(body);
    }
    return space ? {method: 'POST', path: 'spaces/playback', body: {revision, space_id: id.slice(6), ...settings}} :
      {method: 'POST', path: base + '/playback', body: {revision, ...settings}};
  }
  if (action.light && context.canWrite) {
    if (view.target.fixed) return {method: 'POST', path: base + '/command', body: {revision, ...action.light}};
    return space ? {method: 'POST', path: 'spaces/' + encodeURIComponent(id.slice(6)) + '/command',
      body: {revision, ...action.light}} : live(action.light);
  }
  throw new Error('Control changed. Check the current output.');
}

function stopRequest(claims) {
  if (!claims.length || !claims.every(c => c.stoppable)) throw new Error('This playback has changed.');
  if (claims.length === 1 && claims[0].session) {
    return {method: 'DELETE', path: 'playback', body: {session_id: claims[0].session.session_id}};
  }
  if (!claims.every(c => c.run.guard && c.run.actions.includes('stop'))) {
    throw new Error('Stop each Space from its own controls first.');
  }
  return {method: 'POST', path: 'control/stop',
    body: {targets: claims.map(({run}) => ({target_id: run.owner_target_id, if_control: run.guard}))}};
}

function commandFailure(response, result) {
  if (response.status === 409) return (result.error || 'Control changed.') +
    (result.error?.includes('manually turned off') ? ' Turn on the lights before starting an effect.' :
      ' Check the current output before trying again.');
  const outcomes = result.results || [];
  if (outcomes.some(r => r.status !== 'stopped')) {
    return outcomes.map(r => r.target_id + ' · ' + r.status).join(', ') + '. Check each output.';
  }
  if (result.members?.failed?.length || result.members?.skipped?.length || result.members?.pending?.length) {
    return ['succeeded', 'failed', 'skipped', 'pending'].filter(k => result.members[k]?.length)
      .map(k => k + ' · ' + result.members[k].join(', ')).join('. ');
  }
  if (!response.ok || result.state === 'failed') return result.error || 'Command failed. Check each output.';
  return '';
}

async function sendControl(request) {
  const {path, method, body} = request;
  const response = await fetch('./api/' + path, {method, headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body), signal: AbortSignal.timeout(15000)});
  const result = await response.json();
  const error = commandFailure(response, result);
  if (error) throw new Error(error);
  return result;
}

// A second client may have acted since the gesture started. Read each registry
// again before dispatch. The engine still validates guards and session IDs.
async function inspectControl(id) {
  const signal = AbortSignal.timeout(8000);
  const [info, playback, catalog] = await Promise.all(['info', 'playback', 'spaces'].map(p => readCurrent(p, signal)));
  const state = createCurrentState();
  state.receive({...info, type: 'snapshot'});
  state.reconcile(null, playback);
  state.setCatalog(catalog);
  return currentControl(state, id, catalog);
}

async function runControl(observed, action, current, inspect = inspectControl, send = sendControl) {
  const changed = 'The selection or playback changed. Review the lights again.';
  const matches = c => c?.ready && (action.tuning ? c.tuningSignature === observed.tuningSignature :
    c.signature === observed.signature);
  if (!matches(current())) throw new Error(changed);
  const fresh = await inspect(observed.view.id);
  if (!matches(fresh) || !matches(current())) throw new Error(changed);
  if (!action.takeover) return send(controlRequest(fresh, action));
  if (!fresh.takeover) throw new Error(changed);

  // There is no detach operation. Stop exactly the reviewed session(s), then
  // start a separate run only if those outputs are now free on the same layout.
  await send(stopRequest(fresh.claims));
  try {
    const after = await inspect(observed.view.id);
    if (!after?.free || after.scope !== observed.scope || current()?.scope !== observed.scope ||
        current().visitors.length || current().claims.some(c =>
          !fresh.claims.some(f => f.run.playback_id === c.run.playback_id))) {
      throw new Error(changed);
    }
    return await send(controlRequest(after, {animation: action.animation}));
  } catch (error) {
    throw new Error('Previous playback stopped. Check the output before starting again. ' + error.message);
  }
}

// Only offer an inverse when one command restores the exact prior value.
// Never attempt to resurrect a stopped session or rejoin a music group.
function controlUndo(before, action) {
  if (action.tuning && before.tuning) {
    const {key, value} = action.tuning;
    return {identity: before.identity, label: tuningFields[key][3],
      action: {tuning: {key, value: before.tuning[key]}}, matches: c => c.tuning?.[key] === value};
  }
  if (action.light?.brightness && before.brightness != null) {
    return {identity: before.identity, label: 'brightness', action: {light: {brightness: before.brightness}},
      matches: c => c.brightness === action.light.brightness};
  }
  if (action.animation && before.editable) {
    const {effect, style, speed_mps} = action.animation;
    return {identity: before.identity, label: 'effect change',
      action: {animation: {effect: before.effect, style: before.style, speed_mps: before.metric}},
      matches: c => c.effect === effect && JSON.stringify(c.style) === JSON.stringify(style) &&
        (effect !== before.catalog.wave_effect || c.metric === speed_mps)};
  }
  return null;
}
