'use strict';

// A response is a preference for one destination. Never change the music
// transport, destination visibility or device sync policy while styling it.
function musicResponse(data, control) {
  const row = data.targets.find(t => t.id === control.view.id);
  const valid = row && !row.issue && data.revision && data.display_revision === control.catalog.display_revision &&
    row.devices.length === control.view.members.length &&
    control.view.members.every(m => row.devices.some(d => d.id === m.row?.local_id));
  if (!valid) throw new Error(row?.issue || 'This music destination is unavailable. Check its layout.');
  return {row, enabled: data.enabled, effects: data.effects, revision: data.revision,
    scope: control.scope, effect: row.effect, style: row.style,
    metric: row.effect === control.catalog.pulse_effect ? row.speed_mps ?? 3 : null};
}

function musicRequest(response, animation, pulse) {
  const {row, revision} = response;
  const {effect, style} = animation;
  const body = {id: row.id, enabled: row.enabled, revision, effect, style};
  if (effect === pulse) {
    body.speed_mps = animation.speed_mps ?? response.metric ?? 3;
    const origin = animation.origin_id || row.origin_id;
    if (origin) body.origin_id = origin;
  }
  return {method: 'PUT', path: 'sendspin/targets', body};
}

function showMusicResponse(get, response, state, label) {
  const {row} = response;
  const excluded = row.devices.filter(d => !['sendspin', 'sendspin_targets'].includes(d.sync_source));
  get('musicTitle').textContent = 'Music response · ' + label;
  get('musicStatus').textContent = response.live ? 'Changing the current song’s effect and future music on ' + row.name + '.' :
    'For music sent to ' + row.name + ' in Music Assistant. ' +
    (!response.enabled ? 'Sendspin is disabled. Changes are saved for later.' :
      !row.enabled ? 'The destination is hidden. Changes are saved for later.' :
      excluded.length ? 'Check Live Sync on ' + excluded.map(d => d.name).join(', ') + '.' :
      'Changes are saved immediately.');
  const origin = get('origin');
  get('pulseOrigin').hidden = response.metric == null || row.display_ids.length < 2;
  if (!get('pulseOrigin').hidden) {
    origin.replaceChildren(...row.display_ids.map(id => new Option(state.describe(id)?.name || id, id)));
    origin.value = row.origin_id || row.display_ids[0];
  }
}
