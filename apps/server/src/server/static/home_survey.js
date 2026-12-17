'use strict';

// A space draft owns only display transforms. The local maps never enter a save request.
function createSpaceSurvey({ api, capture, saved, close, configure }) {
  const el = name => document.getElementById('survey' + name);
  const stage = createHomeStage(el('Canvas'), null, el('Reset'));
  const colors = [[149, 137, 255], [66, 235, 218], [255, 185, 90], [255, 129, 190], [112, 191, 255]];
  const dismiss = document.getElementById('positionClose');
  const status = el('Status');
  let active, draft, saving = false;

  function setup(context) {
    const { space, layout, choices } = context;
    // Even if Home still has the same selection, a reopened dialog must
    // ignore a preview response from the previous capture.
    active = { ...context };
    el('Panel').hidden = el('Setup').hidden = false;
    el('Actions').hidden = el('Review').hidden = el('Replay').hidden = true;
    el('Save').disabled = true;
    el('Height').value = status.textContent = '';
    const reference = el('Reference');
    reference.replaceChildren();
    let missing;
    let largest = 0;
    for (const { id, count, start } of layout.members) {
      const name = choices.get(id).name;
      if (count === 1) continue;
      const points = layout.points.slice(start, start + count);
      if (new Set(points.map(p => p.join(','))).size < 4) missing ??= choices.get(id);
      reference.add(new Option(name, id));
      if (count > largest) {
        largest = count;
        reference.value = id;
      }
    }
    el('Form').hidden = !!missing || !largest;
    const fix = el('Fix');
    fix.hidden = !missing;
    if (missing) {
      fix.textContent = 'Set up ' + missing.name;
      fix.onclick = () => {
        close();
        if (missing.source === 'device' && context.editable.has(missing.device_ids[0])) configure(missing, space.key);
        else if (document.body.dataset.workspace) location.href = workspacePath(
          missing.source === 'saved' ? 'displays' : 'mapper', new URLSearchParams(location.search).get('target'), missing.id);
        else location.href = missing.source === 'saved' ? './advanced#displays' :
          './advanced?target=' + encodeURIComponent(missing.source === 'assembly' ? missing.id : missing.device_ids[0]) + '#mapper';
      };
    }
    el('Intro').textContent = missing ?
      'First, map ' + missing.name + '. We need at least four distinct light positions to place it in ' + space.name + '.' :
      !largest ? 'Add a display with lights at different heights to set the scale.' :
      'Pause playback and check that each display has a layout. Scan all displays in ' + space.name +
      ' together to measure their spacing and orientation.';
    el('Replay').href = './api/spaces/' + encodeURIComponent(space.id) + '/scan';
  }

  function offerReplay() {
    el('Replay').hidden = false;
  }

  function showMatches(plan, map) {
    const colorsByPoint = new Uint8Array(plan.points.length * 3);
    el('Matches').replaceChildren();
    plan.members.forEach(({ id, count, start, position }, i) => {
      const color = colors[i % colors.length];
      for (let j = start; j < start + count; j++) colorsByPoint.set(color, j * 3);
      const row = document.createElement('div');
      const label = document.createElement('strong');
      const details = document.createElement('small');
      const { matched, median_error_m } = map.quality[id];
      const distance = Math.hypot(...position);
      label.textContent = active.choices.get(id).name;
      label.style.color = 'rgb(' + color.join(',') + ')';
      const location = id === el('Reference').value ? 'Reference' : distance.toFixed(2) + ' m away';
      const fit = matched === 1 ? '' : ' · ' + (100 * median_error_m).toFixed(1) + ' cm median fit error';
      details.textContent = location + ' · ' + matched + ' matched' + fit;
      row.append(label, details);
      el('Matches').append(row);
    });
    el('Review').hidden = false;
    stage.layout(plan.points, plan.members);
    stage.show(colorsByPoint, 0);
  }

  async function review(map) {
    const context = active;
    const { space, revision } = context;
    offerReplay();
    status.textContent = 'Checking the proposed layout…';
    el('Setup').hidden = true;
    try {
      if (map.revision !== revision || map.space_id !== space.id ||
          !space.ids.every(id => map.placements[id] && map.quality[id])) {
        throw new Error('Space changed. Refresh Home before scanning again.');
      }
      const change = { revision, display_ids: space.ids, placements: map.placements };
      const plan = await api('spaces/preview', change);
      if (context !== active) return;
      showMatches(plan, map);
      draft = { ...change, name: space.name };
      el('Actions').hidden = el('Save').disabled = false;
      status.textContent = '';
      el('Canvas').focus();
    } catch (error) {
      if (context !== active) return;
      el('Setup').hidden = false;
      status.textContent = error.message;
    }
  }

  el('Form').onsubmit = event => {
    event.preventDefault();
    const { space, revision } = active;
    status.textContent = '';
    el('Replay').hidden = true;
    capture.openSpace({
      id: space.id, name: space.name, revision, reference: el('Reference').value,
      height_m: el('Height').valueAsNumber, review, offerReplay,
      cancel(message) {
        status.textContent = message;
        el('Open').focus();
      },
    });
  };
  el('Discard').onclick = () => {
    draft = null;
    close();
  };
  el('Save').onclick = async () => {
    if (saving || !draft) return;
    saving = dismiss.disabled = el('Save').disabled = el('Discard').disabled = true;
    status.textContent = 'Saving placements…';
    try {
      await api('spaces/' + encodeURIComponent(active.space.id), draft, 'PUT');
    } catch (error) {
      status.textContent = error.message;
      el('Save').disabled = error.status === 409 || error.status === 404;
      return;
    } finally {
      saving = dismiss.disabled = el('Discard').disabled = false;
    }
    draft = null;
    close();
    await saved();
  };

  return {
    setup,
    clear() {
      active = draft = null;
      el('Panel').hidden = true;
    },
    get saving() { return saving; },
    get dirty() { return !!draft; },
  };
}
