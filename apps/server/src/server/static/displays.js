'use strict';

function primaryDisplays(items) {
  return items.filter(d => d.primary).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
}

// Playback and the geometry editor use the engine's preferred displays. Keep
// alternatives addressable by ID, including independent maps of the same lights.
function displayOptions(items, option, spaces = []) {
  function group(label, options) {
    const section = document.createElement('optgroup');
    section.label = label;
    section.append(...options);
    return section;
  }
  const primary = primaryDisplays(items);
  const others = items.filter(d => !d.primary);
  return [
    group('Displays', primary.map(option)),
    group('Saved spaces', spaces.map(s => new Option(s.name + (s.issue ? ' · Needs attention' : ''), s.id))),
    group('More displays', others.map(option)),
  ].filter(section => section.childElementCount);
}

// The editor never selects a live control target. Even the effect clip is read-only.
function createDisplays({ relUrl, openPlayback }) {
  const el = name => document.getElementById('display' + name);
  const library = el('Library'), source = el('Source'), sample = el('Sample');
  const name = el('Name'), kind = el('Kind'), roster = el('Outputs');
  const xyz = ['X', 'Y', 'Z'].map(el);
  const stage = createDisplayStage(el('Canvas'));
  const root = './api/displays';
  const labels = new Map(), owners = new Map();
  let catalog, sources = [], samples = [], current = '', selected = 0;
  let busy = false, dirty = false, stale = false, incoming = null, clip = null;

  function message(text, problem = false) {
    el('Status').textContent = text;
    el('Status').classList.toggle('problem', problem);
  }

  function template() {
    return sources.find(s => s.id === source.value);
  }

  function previewId() {
    if (dirty || stale) return '';
    return current || template()?.id || '';
  }

  function draw() {
    const src = template();
    const points = samples.length ? samples.map(s => s.point) : src?.points || [];
    stage.set(points, samples.length ? kind.value : src?.kind, samples.length ? selected : -1);
  }

  function stop() {
    clip?.abort();
    clip = null;
    stage.stop();
    el('Play').textContent = 'Play preview';
  }

  function controls() {
    const missing = samples.filter(s => !labels.has(s.key)).length;
    const invalid = samples.some(s => !s.point.every(Number.isFinite));
    const pointError = kind.value === 'point' && samples.length > 1;
    const ready = catalog && !busy;
    el('Fields').disabled = !ready;
    el('Samples').disabled = !ready || !samples.length;
    library.disabled = el('New').disabled = !ready;
    el('Reload').disabled = busy;
    el('Save').disabled = !ready || stale || !dirty || !name.value.trim() || !samples.length ||
      !!missing || invalid || pointError;
    el('Delete').hidden = !current;
    el('Delete').disabled = busy || stale;
    el('Discard').disabled = busy || (!dirty && !stale);
    el('Clear').disabled = !samples.length;
    el('Earlier').disabled = selected <= 0;
    el('Later').disabled = selected >= samples.length - 1;
    el('Count').textContent = samples.length + ' selected';
    el('Title').textContent = samples.length ? 'Display preview' : 'Source layout';
    el('Play').disabled = !ready || !!missing || !previewId();
    el('Playback').hidden = el('Play').disabled;
    el('PreviewHint').textContent = previewId()
      ? 'Four seconds of simulated output. The physical lights stay unchanged.'
      : 'Save the display to preview an effect. The physical lights stay unchanged.';
    if (busy) return;
    if (stale) message('The catalog changed elsewhere. Reload to get the latest version.', true);
    else if (missing) message(missing + ' missing. Select each missing output under Display order and remove it before saving.', true);
    else if (pointError) message('Select just one light, or change the shape.', true);
    else if (invalid) message('Enter a number for each position.', true);
    else if (dirty) message('Unsaved changes');
    else if (!catalog?.devices.length) message('Add a device in 3D Map & Setup to get started.');
    else if (current) message('Saved in this engine.');
    else if (template()) message('This display follows its source layout. Choose lights to create a separate copy.');
  }

  function select(index) {
    selected = Math.max(0, Math.min(index, samples.length - 1));
    sample.selectedIndex = samples.length ? selected : -1;
    xyz.forEach((field, i) => {
      const value = samples[selected]?.point[i];
      field.value = Number.isFinite(value) ? value : '';
    });
    controls();
    draw();
  }

  function renderSelection() {
    const positions = new Map(samples.map((s, i) => [s.key, i + 1]));
    for (const label of roster.querySelectorAll('label')) {
      const tick = label.firstElementChild;
      const i = positions.get(tick.value);
      tick.checked = !!i;
      label.lastElementChild.textContent = tick.disabled ? 'In ' + owners.get(tick.value) : i ? '#' + i : '';
    }
    el('All').disabled = !roster.querySelector('input:not([disabled]):not(:checked)');
    const options = document.createDocumentFragment();
    samples.forEach(({ key }, i) => options.append(new Option((i + 1) + ' · ' + (labels.get(key) || 'Missing output'), key)));
    sample.replaceChildren(options);
    select(selected);
  }

  function edit() {
    stop();
    if (!current) library.value = '';
    dirty = true;
  }

  function remove(index) {
    edit();
    samples.splice(index, 1);
    selected = Math.min(selected, index);
    renderSelection();
  }

  function add(indices) {
    const src = template();
    if (!src || !indices.length) return;
    edit();
    selected = samples.length;
    for (const i of indices) samples.push({ key: src.outputs[i], point: [...src.points[i]] });
    renderSelection();
  }

  function renderSource() {
    stop();
    const src = template();
    const list = document.createDocumentFragment();
    if (!src?.outputs.length) {
      const empty = document.createElement('p');
      empty.textContent = src ? 'Use Setup to combine whole devices. Individual outputs are unavailable for this display.' : 'No sources available.';
      list.append(empty);
    } else {
      src.outputs.forEach((key, index) => {
        const label = document.createElement('label'), tick = document.createElement('input');
        tick.type = 'checkbox';
        tick.value = key;
        tick.disabled = owners.has(key);
        tick.onchange = () => tick.checked ? add([index]) : remove(samples.findIndex(s => s.key === key));
        label.append(tick, document.createTextNode(labels.get(key)), document.createElement('small'));
        list.append(label);
      });
    }
    roster.replaceChildren(list);
    renderSelection();
  }

  function openDisplay(id) {
    const row = catalog.displays.find(d => !d.assembly && d.id === id);
    const automatic = sources.find(d => d.id === id);
    current = row?.id || '';
    library.value = current || automatic?.id || '';
    if (automatic) source.value = automatic.id;
    name.value = row?.name || '';
    kind.value = row?.kind || 'cloud';
    samples = row ? row.outputs.map((key, i) => ({ key, point: [...row.points[i]] })) : [];
    selected = 0;
    dirty = false;
    owners.clear();
    for (const d of catalog.displays) {
      if (!d.assembly && d.id !== current) d.outputs.forEach(key => owners.set(key, d.name));
    }
    const match = catalog.displays.find(g => g.assembly && samples.length && g.outputs.length === samples.length &&
      g.outputs.every((key, i) => key === samples[i].key));
    const first = match || catalog.devices.find(d => d.outputs.includes(samples[0]?.key));
    if (first) source.value = first.id;
    else if (!automatic && !row && !template()?.outputs.some(k => !owners.has(k))) {
      const free = catalog.devices.find(d => d.outputs.some(k => !owners.has(k)));
      if (free) source.value = free.id;
    }
    renderSource();
  }

  function load(result, id, preferred) {
    const lastSource = preferred || source.value;
    const lastEffect = el('Effect').value;
    catalog = result;
    stale = false;
    labels.clear();
    for (const d of catalog.devices) {
      d.outputs.forEach((key, i) => labels.set(key, d.name + ' · ' + d.labels[i]));
    }
    sources = [...catalog.devices, ...catalog.displays.filter(d => d.assembly)];
    source.replaceChildren(...sources.map(s => new Option(
      (s.device_id ? '' : 'Display · ') + s.name + ' (' + s.points.length + ')', s.id)));
    if (sources.some(s => s.id === lastSource)) source.value = lastSource;
    library.replaceChildren(new Option('New display', ''),
      ...displayOptions(catalog.items, d => new Option(d.name + ' · ' +
        (d.missing ? 'Missing lights' : { assembly: 'Live display', device: 'Device', saved: 'Saved layout' }[d.source]), d.id)));
    el('Effect').replaceChildren(...catalog.preview_effects.map(effect => new Option(effect, effect)));
    if (catalog.preview_effects.includes(lastEffect)) el('Effect').value = lastEffect;
    openDisplay(preferred || id);
  }

  function changed(revision) {
    if (!catalog || (revision && catalog.revision === revision)) return;
    if (busy) {
      incoming = revision || true;
      return;
    }
    if (!dirty && document.getElementById('tab-displays').classList.contains('active')) request('GET');
    else { stale = true; stop(); controls(); }
  }

  async function request(method, preferred, targetId = library.value) {
    if (busy) return;
    stop();
    busy = true;
    incoming = null;
    controls();
    const read = method === 'GET', deleting = method === 'DELETE';
    const path = root + (!read && current ? '/' + encodeURIComponent(current) : '');
    const body = read ? null : { revision: catalog.revision };
    if (!read && !deleting) Object.assign(body, {
      name: name.value.trim(), kind: kind.value,
      outputs: samples.map(s => s.key), points: samples.map(s => s.point),
    });
    message(read ? 'Loading displays…' : 'Saving…');
    let status = 0;
    try {
      const opts = { method };
      if (body !== null) {
        opts.headers = { 'Content-Type': 'application/json' };
        opts.body = JSON.stringify(body);
      }
      const response = await fetch(relUrl(path), opts);
      status = response.status;
      const result = await response.json();
      if (!response.ok || result?.error) {
        throw new Error(result?.error || `Request failed (HTTP ${status})`);
      }
      const pending = incoming;
      incoming = null;
      busy = false;
      load(result, read ? targetId : deleting ? '' : result.display_id, preferred);
      if (deleting) message('Display deleted. Source layouts are unchanged.');
      if (pending && pending !== result.revision) {
        changed(typeof pending === 'string' ? pending : undefined);
      }
    } catch (err) {
      const pending = incoming;
      incoming = null;
      busy = false;
      if (status === 409 || (pending && pending !== catalog?.revision)) stale = true;
      controls();
      message(err.message, true);
    }
  }

  function discardOK() {
    return !dirty || window.confirm('Discard your unsaved display edits?');
  }

  library.onchange = () => {
    const fallback = current || (dirty ? '' : source.value);
    if (!discardOK()) library.value = fallback;
    else if (stale) {
      const next = library.value;
      library.value = fallback;
      request('GET', undefined, next);
    } else openDisplay(library.value);
  };
  el('New').onclick = () => {
    if (!discardOK()) return;
    if (stale) request('GET', undefined, '');
    else openDisplay('');
    name.focus();
  };
  el('Reload').onclick = () => { if (discardOK()) request('GET'); };
  el('Discard').onclick = () => stale ? request('GET') : openDisplay(current);
  el('Delete').onclick = () => {
    if (window.confirm('Delete this saved display and discard its edits? Source layouts stay unchanged.')) request('DELETE');
  };
  el('Save').onclick = () => request(current ? 'PUT' : 'POST');
  source.onchange = () => {
    if (!dirty && !current) library.value = source.value;
    renderSource();
  };
  el('Clear').onclick = () => { edit(); samples = []; renderSelection(); };
  el('All').onclick = () => {
    const indices = [];
    roster.querySelectorAll('input').forEach((tick, i) => { if (!tick.disabled && !tick.checked) indices.push(i); });
    add(indices);
  };
  name.oninput = () => { edit(); controls(); };
  kind.onchange = () => { edit(); controls(); draw(); };
  sample.onchange = () => select(sample.selectedIndex);
  xyz.forEach((field, i) => {
    field.oninput = () => {
      edit();
      samples[selected].point[i] = field.valueAsNumber;
      controls();
      draw();
    };
  });
  function shift(delta) {
    edit();
    const other = selected + delta;
    [samples[selected], samples[other]] = [samples[other], samples[selected]];
    selected = other;
    renderSelection();
  }
  el('Earlier').onclick = () => shift(-1);
  el('Later').onclick = () => shift(1);
  el('Remove').onclick = () => remove(selected);
  el('Effect').onchange = stop;
  el('Playback').onclick = () => openPlayback({ id: previewId(), effect: el('Effect').value });
  el('Play').onclick = async () => {
    if (clip) return stop();
    const controller = new AbortController();
    clip = controller;
    el('Play').textContent = 'Stop preview';
    try {
      const query = new URLSearchParams({ revision: catalog.revision, effect: el('Effect').value });
      const response = await fetch(relUrl(root + '/' + encodeURIComponent(previewId()) + '/preview?' + query),
                                   { signal: controller.signal });
      if (!response.ok) {
        if (response.status === 409) { stale = true; controls(); }
        throw new Error((await response.json()).error || 'Could not load preview');
      }
      const bytes = new Uint8Array(await response.arrayBuffer());
      if (clip !== controller) return;
      stage.play(bytes, catalog.preview_fps, stop);
    } catch (err) {
      if (clip !== controller) return;
      stop();
      message(err.message, true);
    }
  };
  return {
    open(target, displayId) {
      const sourceId = target && (target.startsWith('display:') ? target : 'device:' + target);
      if (!dirty) request('GET', displayId || sourceId);
    },
    changed,
    stop,
  };
}

// Orthographic view keeps the same scale on each axis, including imported camera data.
function createDisplayStage(canvas) {
  const ctx = canvas.getContext('2d');
  const w = canvas.width, h = canvas.height;
  let points = [], kind, selected, projected = [], grid = [];
  let locations = new Map();
  let yaw = -0.48, pitch = 0.42, drag;
  let cancelFrames, frame = null;

  function project() {
    const sy = Math.sin(yaw), cy = Math.cos(yaw), sp = Math.sin(pitch), cp = Math.cos(pitch);
    const extents = [1, 1, 0.5];
    const valid = points.map(p => p.every(Number.isFinite) ? p : null);
    for (const p of valid) {
      if (!p) continue;
      p.forEach((v, i) => { extents[i] = Math.max(extents[i], Math.abs(v - (i === 2 ? 0.5 : 0))); });
    }
    const scale = Math.min(w * 0.43 / (extents[0] * Math.abs(cy) + extents[1] * Math.abs(sy)),
      h * 0.42 / (extents[2] * cp + (extents[0] * Math.abs(sy) + extents[1] * Math.abs(cy)) * Math.abs(sp)));
    function view([x, y, z]) {
      const depth = x * sy + y * cy;
      return [w / 2 + (x * cy - y * sy) * scale, h / 2 - ((z - 0.5) * cp - depth * sp) * scale];
    }
    grid = [];
    for (let i = -4; i <= 4; i++) {
      grid.push([view([-1, i / 4, 0]), view([1, i / 4, 0])],
                [view([i / 4, -1, 0]), view([i / 4, 1, 0])]);
    }
    projected = valid.map(p => p && view(p));
    paint();
  }

  function paint() {
    ctx.clearRect(0, 0, w, h);
    ctx.lineWidth = 1;
    ctx.strokeStyle = '#91a6cc38';
    ctx.beginPath();
    grid.forEach(([a, b]) => { ctx.moveTo(...a); ctx.lineTo(...b); });
    ctx.stroke();
    if (kind === 'strip') {
      ctx.beginPath();
      projected.forEach((p, i) => {
        if (!p) return;
        if (!projected[i - 1]) ctx.moveTo(...p);
        else ctx.lineTo(...p);
      });
      ctx.strokeStyle = '#9ac6ff80';
      ctx.lineWidth = 2;
      ctx.stroke();
    }
    const r = projected.length < 30 ? 10 : projected.length < 700 ? 4.3 : 2.6;
    projected.forEach((p, i) => {
      if (!p) return;
      const j = i * 3;
      ctx.fillStyle = frame ? 'rgb(' + frame[j] + ',' + frame[j + 1] + ',' + frame[j + 2] + ')'
        : 'hsl(' + (178 + 122 * i / projected.length) + ',90%,67%)';
      ctx.beginPath();
      ctx.arc(...p, r, 0, 2 * Math.PI);
      ctx.fill();
    });
    const active = projected[selected];
    if (active) {
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(...active, r + 6, 0, 2 * Math.PI);
      ctx.stroke();
    }
    ctx.font = '600 19px system-ui';
    ctx.fillStyle = '#eef2f9';
    for (const { index, count } of locations.values()) {
      if (count > 1) {
        const [x, y] = projected[index];
        ctx.fillText('×' + count, x + 19, y - 9);
      }
    }
    ctx.font = '500 18px system-ui';
    ctx.fillStyle = '#c0cde5';
    ctx.fillText(points.length + (points.length === 1 ? ' light' : ' lights') +
      (selected >= 0 ? '   /   Selected #' + (selected + 1) : ''), 18, h - 18);
  }

  canvas.onpointerdown = e => {
    if (!e.isPrimary || e.button !== 0) return;
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, yaw, pitch };
    canvas.setPointerCapture(e.pointerId);
  };
  canvas.onpointermove = e => {
    if (drag?.id !== e.pointerId) return;
    yaw = drag.yaw + (e.clientX - drag.x) * 0.012;
    pitch = Math.max(-1.55, Math.min(1.55, drag.pitch + (e.clientY - drag.y) * 0.012));
    project();
  };
  canvas.onlostpointercapture = () => { drag = null; };
  return {
    set(positions, shape, index) {
      points = positions;
      kind = shape;
      selected = index;
      locations = new Map();
      points.forEach((p, i) => {
        if (!p.every(Number.isFinite)) return;
        const key = p.join(',');
        const entry = locations.get(key);
        if (entry) entry.count++;
        else locations.set(key, { index: i, count: 1 });
      });
      project();
    },
    stop() {
      cancelFrames?.();
      if (frame) { frame = null; paint(); }
    },
    play(bytes, fps, end) {
      cancelFrames = playDisplayClip(bytes, fps, points.length, rgb => { frame = rgb; paint(); }, end);
    },
  };
}

// Both workspaces consume the same packed RGB frames from the engine.
function playDisplayClip(bytes, fps, count, paint, end) {
  const stride = count * 3;
  if (!stride || !bytes.length || bytes.length % stride) throw new Error('Unexpected preview size');
  const start = performance.now();
  let previous = -1, animation;
  function next(now) {
    const offset = Math.floor(Math.max(0, now - start) / 1000 * fps) * stride;
    if (offset >= bytes.length) return end();
    if (offset !== previous) {
      previous = offset;
      paint(bytes.subarray(offset, offset + stride));
    }
    animation = requestAnimationFrame(next);
  }
  next(start);
  return () => cancelAnimationFrame(animation);
}
