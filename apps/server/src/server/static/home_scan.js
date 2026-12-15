'use strict';

// Camera permission, emitting patterns and saving positions are separate actions.
function createFixtureCapture(editor, showDraft) {
  const el = name => document.getElementById('scan' + name);
  const panel = el('Panel'), video = el('Video'), result = el('Result');
  const areaInstructions = el('Instructions').textContent;
  let target, camera, mapper, generation = 0, finishing = false, draft;

  function release() {
    ++generation;
    mapper?.cancel();
    mapper = null;
    camera?.getTracks().forEach(track => track.stop());
    camera = null;
    video.srcObject = null;
    panel.hidden = true;
    el('Tools').hidden = !target || target.space;
    el('Feed').hidden = true;
    finishing = false;
  }

  function cancel(message = '') {
    release();
    if (target?.space) return target.cancel(message);
    result.textContent = message;
    if (target) el('Open').focus();
  }
  el('Cancel').onclick = () => cancel();
  const suspend = () => {
    if (!panel.hidden) cancel('Scan stopped. Keep this page open while scanning.');
  };
  window.addEventListener('pagehide', suspend);
  document.addEventListener('visibilitychange', () => { if (document.hidden) suspend(); });

  el('Open').onclick = openCamera;
  async function openCamera() {
    if (!target || !panel.hidden || editor.dirty || editor.saving) return;
    const token = ++generation;
    const overlay = el('Overlay');
    overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
    el('Instructions').textContent = target.space ?
      'All displays will flash together. Keep them in frame and move slowly sideways with the phone level.' : areaInstructions;
    el('Finish').textContent = target.space ? 'Review placements' : 'Review positions';
    panel.hidden = false;
    el('Tools').hidden = true;
    el('Help').hidden = false;
    el('Start').hidden = false;
    el('Start').disabled = el('Finish').disabled = true;
    el('Finish').hidden = true;
    el('Detail').textContent = '';
    el('Progress').textContent = 'Opening camera…';
    el('Cancel').focus();
    if (!navigator.mediaDevices?.getUserMedia) {
      el('Progress').textContent = 'Open Home over HTTPS in a browser with camera access to scan.';
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment', width: { ideal: 1920 }, height: { ideal: 1080 } }, audio: false,
      });
      if (token !== generation) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      camera = video.srcObject = stream;
      stream.getVideoTracks()[0].onended = () => {
        if (token === generation) cancel('Camera stopped. Start a new scan.');
      };
      el('Feed').hidden = false;
      await video.play();
      if (token !== generation) return;
      el('Progress').textContent = 'Camera ready · Lights unchanged';
      el('Start').disabled = false;
    } catch {
      if (token === generation) cancel('Camera unavailable. Check camera permission and open Home over HTTPS.');
    }
  }

  el('Start').onclick = () => {
    if (!target || !camera || mapper) return;
    const token = generation;
    let message = 'Scan disconnected. Check the lights and try again.';
    el('Help').hidden = el('Start').hidden = true;
    el('Finish').hidden = false;
    mapper = createLiveVideoMapper({
      video, liveCanvas: el('Overlay'), getTarget: () => target,
      relWsUrl(path) {
        const url = new URL(path, location.href);
        url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
        return url.href;
      },
      onProgress(info) {
        if (token !== generation) return;
        if (info.phase === 'error') {
          message = info.label;
          if (finishing && target.space) target.offerReplay();
          else el('Replay').hidden = !finishing;
        }
        if (finishing) return;
        el('Progress').textContent = info.label;
        const views = info.keyframes || 0;
        const hint = info.ready ? 'Review now or capture more angles' : 'Move slowly and keep the phone level';
        el('Detail').textContent = views ? views + (views === 1 ? ' view' : ' views') + ' · ' + hint : '';
        el('Finish').disabled = !info.ready;
      },
      onStateChange(state) {
        if (token === generation && !state.running) cancel(message);
      },
      onDraft(map) {
        if (token !== generation) return;
        if (target.space) {
          mapper = null;
          release();
          target.review(map);
          return;
        }
        if (!editor.useDraft(map)) {
          message = 'Layout changed. Open the latest layout and rescan.';
          return;
        }
        draft = map;
        mapper = null; // The mapper cleans up after delivering a finished draft.
        el('Replay').hidden = false;
        release();
        showDraft();
        el('Result').scrollIntoView({ block: 'nearest' });
      },
    });
    try { mapper.start(); } catch { cancel('Cannot connect to the engine. Reopen the layout and try again.'); }
  };
  el('Finish').onclick = () => {
    if (!mapper || finishing) return;
    finishing = el('Finish').disabled = true;
    el('Progress').textContent = 'Releasing lights and checking depth…';
    el('Detail').textContent = '';
    mapper.finish();
  };

  return {
    get active() { return !panel.hidden; },
    openSpace(options) {
      target = { ...options, space: true };
      openCamera();
    },
    configure(map, device, base) {
      target = device && map.placement.fixture_scan && !map.placement.stale && editor.preview ?
        { id: device.id, name: device.name, revision: map.placement.revision, razer_count: map.leds.length } : null;
      el('Tools').hidden = !target;
      el('Replay').href = './api/' + base + '/map/replay';
      el('Open').disabled = editor.dirty || editor.saving;
    },
    update(disabled) {
      el('Open').disabled = disabled;
      if (!draft) return;
      if (!editor.dirty && !editor.saving) {
        draft = null;
        result.textContent = 'No unsaved position changes.';
        return;
      }
      const row = draft.channels[editor.selected];
      const note = row?.point ? 'Light ' + (row.index + 1) + ' seen in ' + row.views + ' views.' :
        'Check this light. Its depth was uncertain.';
      const kept = draft.channels.filter(c => !c.point).map(c => c.index + 1);
      result.textContent = draft.stats.measured + ' positions measured. ' +
        (kept.length ? 'Previous positions kept for ' + kept.join(', ') + '. ' : '') + note;
    },
    clear() {
      target = draft = null;
      release();
      result.textContent = '';
      el('Replay').hidden = true;
    },
  };
}
