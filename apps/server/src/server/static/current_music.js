'use strict';

// A response is a preference for one destination. Never change the music
// transport, destination visibility or device sync policy while styling it.
function musicResponse(data, control) {
  const row = data.targets.find(t => t.id === control.view.id);
  const valid = row && !row.issue && data.revision && data.display_revision === control.catalog.display_revision &&
    row.devices.length === control.view.members.length &&
    control.view.members.every(m => row.devices.some(d => d.id === m.row?.local_id));
  if (!valid) throw new Error(row?.issue || 'This music destination is unavailable. Check its layout.');
  const effects = (data.music_effects || control.catalog.music_effects || []).filter(name => data.effects.includes(name));
  const legacy = !row.ignore_music && !effects.includes(row.effect);
  const effect = row.ignore_music || legacy ? '' : row.effect;
  return {row, enabled: data.enabled, effects, legacy, revision: data.revision,
    scope: control.scope, effect, style: row.style,
    metric: effect === control.catalog.pulse_effect ? row.speed_mps ?? 3 : null};
}

function musicRequest(response, animation, pulse) {
  const {row, revision} = response;
  // Ignoring a destination retains its last effect and tuning. Never send a
  // synthetic effect name or confuse opting out with hiding the destination.
  const ignore = animation === null;
  if (ignore && typeof row.ignore_music !== 'boolean') throw new Error('Update the engine to ignore music.');
  if (!ignore && !response.effects.includes(animation.effect)) throw new Error('Choose a music effect.');
  const {effect, style} = ignore ? row : animation;
  const body = {id: row.id, enabled: row.enabled, revision, effect, style};
  if (typeof row.ignore_music === 'boolean') body.ignore_music = ignore;
  if (ignore) {
    if (row.speed_mps != null) body.speed_mps = row.speed_mps;
    if (row.origin_id) body.origin_id = row.origin_id;
  } else if (effect === pulse) {
    body.speed_mps = animation.speed_mps ?? row.speed_mps ?? 3;
    const origin = animation.origin_id || row.origin_id;
    if (origin) body.origin_id = origin;
  }
  return {method: 'PUT', path: 'sendspin/targets', body};
}

function showMusicResponse(get, response, state) {
  const {row} = response;
  const excluded = row.devices.filter(d => !['sendspin', 'sendspin_targets'].includes(d.sync_source));
  get('effectHint').textContent = row.ignore_music ?
    'Music sent to ' + row.name + ' leaves the lights alone. Choose an effect to respond again.' :
    response.legacy ? 'Your saved effect runs without reacting to music. Choose a music effect to replace it.' :
    response.live ? 'Changes apply to this song and future music.' :
    !response.enabled ? 'Sendspin is disabled. Changes are saved for later.' :
    !row.enabled ? 'This destination is hidden. Changes are saved for later.' :
    excluded.length ? 'Check Live Sync on ' + excluded.map(d => d.name).join(', ') + '.' :
    'Choose what runs next time music starts on ' + row.name + '.';
  const origin = get('origin');
  get('pulseOrigin').hidden = response.metric == null || row.display_ids.length < 2;
  if (!get('pulseOrigin').hidden) {
    origin.replaceChildren(...row.display_ids.map(id => new Option(state.describe(id)?.name || id, id)));
    origin.value = row.origin_id || row.display_ids[0];
  }
}

// A Space's music belongs to the Space, even if the display below it covers
// the same devices. One-way audio feeds have no Music Assistant destination.
function musicOwnsTarget(c) {
  const [owner] = c.visitors;
  return c.visitors.length === 1 && !owner.one_way && owner.controller === 'sendspin' &&
    owner.owner_target_id === c.view.id && !c.view.actual &&
    owner.device_ids?.length === c.view.members.length &&
    c.view.members.every(m => owner.device_ids.includes(m.row?.local_id));
}

// Choose a default once on entry. Playback changes update the live header,
// never the tab that the user is editing.
function createEffectTabs(get, render) {
  const tabs = [get('regular'), get('music')];
  const panel = get('effectPanel');
  let tab, request, response, error, scope;

  function resetMusic() {
    request?.abort();
    request = response = error = scope = null;
  }

  function select(next) {
    if (tab === next) return;
    resetMusic();
    tab = next;
    get('adjust').setAttribute('aria-expanded', 'false');
    render();
  }
  for (const [i, button] of tabs.entries()) {
    button.onclick = () => select(i);
    button.onkeydown = event => {
      const next = {ArrowLeft: 1 - i, ArrowRight: 1 - i, Home: 0, End: 1}[event.key];
      if (next == null || tabs[next].disabled) return;
      event.preventDefault();
      select(next);
      tabs[next].focus({preventScroll: true});
    };
  }
  get('retryMusic').onclick = () => {
    resetMusic();
    render();
  };

  async function load(c) {
    const pending = new AbortController();
    request = pending;
    scope = c.scope;
    const deadline = setTimeout(() => pending.abort(), 8000);
    try {
      const data = await readCurrent('sendspin/targets', pending.signal);
      if (request === pending) response = musicResponse(data, c);
    } catch (e) {
      if (request === pending) error = pending.signal.aborted ? 'Music effects timed out.' : e.message;
    } finally {
      clearTimeout(deadline);
      if (request === pending) {
        request = null;
        render();
      }
    }
  }

  function update(c, active, reset, busy) {
    if (reset) {
      tab = null;
      resetMusic();
    }
    if (active && c?.ready && tab == null) tab = musicOwnsTarget(c) ? 1 : 0;
    if (scope && scope !== c?.scope) resetMusic();
    if (tab === 1 && c?.ready && !scope) load(c);
    get('effectTabs').hidden = !active;
    if (active) {
      const index = tab ?? 0;
      panel.setAttribute('role', 'tabpanel');
      panel.setAttribute('aria-labelledby', tabs[index].id);
      tabs.forEach((button, i) => {
        button.disabled = tab == null || busy;
        button.tabIndex = i === index ? 0 : -1;
        button.setAttribute('aria-selected', String(i === index));
      });
    } else {
      panel.removeAttribute('role');
      panel.removeAttribute('aria-labelledby');
    }
    get('musicLink').hidden = tab !== 1;
    get('retryMusic').hidden = !error;
    get('effectHint').textContent = error || (tab === 1 && !response ? 'Loading music effects…' : '');
    return response;
  }

  return {
    update,
    get musicSelected() { return tab === 1; },
    saved(previous, data, c) {
      if (response === previous) response = musicResponse(data, c);
    },
    failed(previous) {
      if (response === previous) resetMusic();
    },
  };
}
