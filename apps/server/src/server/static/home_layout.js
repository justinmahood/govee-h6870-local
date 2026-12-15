'use strict';

// Reuse the same position draft, stale-output checks and save semantics as Map.
function createHomeLayout(api, saved, configure) {
  const el = name => document.getElementById('position' + name);
  const dialog = document.getElementById('layoutDialog');
  const stage = createHomeStage(el('Canvas'), null, el('Camera'));
  const editor = createPositionEditor({ api, refresh, redraw });
  const identifyHint = el('IdentifyHint');
  const explanation = identifyHint.textContent;
  let device, base, revision = null, identifying = false, loading = false, generation = 0;
  const manual = document.getElementById('manual');
  const capture = createFixtureCapture(editor, () => { expand(); view(true); });
  let returnTo;
  const survey = createSpaceSurvey({ api, capture, saved, close, configure });

  function expand() {
    manual.hidden = true;
    el('Editor').hidden = false;
    el('Count').hidden = false;
  }
  manual.onclick = expand;

  function redraw() {
    const points = editor.preview;
    capture.update(identifying || !points || el('X').disabled || editor.dirty);
    el('Identify').disabled = identifying || !points || el('X').disabled || el('Light').disabled;
    el('Close').disabled = identifying || editor.saving;
    if (!identifying) identifyHint.textContent = explanation;
    if (!manual.hidden && !editor.preview) expand();
    if (el('Space').hidden) return;
    stage.layout(points?.map(p => [p.x, p.y, p.z]) || [], [], true);
    stage.show(new Uint8Array(points?.flatMap((_, i) =>
      i === editor.selected ? [255, 192, 80] : [97, 110, 216]) || []), 0, null, editor.selected);
  }

  function view(spatial) {
    el('Top').setAttribute('aria-pressed', String(!spatial));
    el('3D').setAttribute('aria-pressed', String(spatial));
    el('Space').hidden = !spatial;
    el('Plan').hidden = spatial;
    el('Hint').textContent = spatial ? 'Drag to rotate. The selected light is gold.' : 'Drag a light or tap to place it.';
    redraw();
  }

  async function refresh(result) {
    if (result) {
      const next = returnTo;
      close();
      await saved(next);
      return;
    }
    const token = ++generation;
    loading = true;
    el('Loading').textContent = 'Loading positions…';
    el('Loading').hidden = false;
    try {
      const map = await api(base + '/map');
      if (token !== generation) return;
      if (!map.placement) throw new Error('This display no longer has editable positions.');
      revision = map.placement.revision;
      editor.load(map, base);
      capture.configure(map, device, base);
      const guided = !document.getElementById('scanTools').hidden && !editor.dirty && !!editor.preview;
      manual.hidden = !guided;
      el('Editor').hidden = el('Count').hidden = guided;
      document.getElementById('scanIntro').textContent =
        'Map ' + map.leds.length + ' lights with your phone. You can review the result before saving.';
      el('Loading').hidden = true;
    } catch (error) {
      if (token === generation) el('Loading').textContent = error.message;
    } finally {
      if (token === generation) loading = false;
    }
  }

  function close() {
    if (identifying || editor.saving || survey.saving) return;
    if (survey.dirty && !window.confirm('Discard these proposed placements?')) return;
    if (editor.dirty && !window.confirm('Discard unsaved light positions?')) return;
    ++generation;
    capture.clear();
    survey.clear();
    manual.hidden = true;
    device = returnTo = revision = null;
    editor.select(null);
    dialog.close();
  }

  function open(spaceInfo) {
    if (dialog.open) return;
    el('Count').textContent = '';
    el('Close').disabled = false;
    document.getElementById('layoutTitle').textContent = spaceInfo ? 'Scan ' + spaceInfo.space.name : device.name;
    el('Loading').hidden = true;
    if (spaceInfo) survey.setup(spaceInfo);
    dialog.showModal();
    dialog.scrollTop = 0;
    if (spaceInfo) return;
    base = 'devices/' + encodeURIComponent(device.id);
    view(false);
    el('Camera').click();
    refresh();
  }
  el('Close').onclick = close;
  dialog.oncancel = event => { event.preventDefault(); close(); };
  window.addEventListener('beforeunload', event => {
    if (!editor.dirty && !editor.saving && !identifying && !capture.active && !survey.dirty && !survey.saving) return;
    event.preventDefault();
    event.returnValue = true;
  });
  el('Top').onclick = () => view(false);
  el('3D').onclick = () => view(true);
  el('Identify').onclick = async () => {
    const index = editor.selected;
    if (index < 0 || el('Identify').disabled) return;
    identifying = true;
    el('Editor').inert = true;
    redraw();
    identifyHint.textContent = 'Identifying light ' + (index + 1) + '…';
    let problem;
    try {
      await api(base + '/identify', { revision, index });
    } catch (error) {
      problem = error.message;
    } finally {
      identifying = false;
      el('Editor').inert = false;
      redraw();
      if (problem) identifyHint.textContent = problem;
    }
  };

  return {
    openSpace: open,
    openDevice(current, next) {
      device = current;
      returnTo = next;
      open();
    },
    sync(devices) {
      if (!dialog.open || !device || loading || identifying || editor.saving) return;
      const current = devices.find(d => d.id === device.id);
      if (revision && current?.layout_revision && current.layout_revision !== revision) {
        capture.clear();
        refresh();
      }
    },
  };
}
