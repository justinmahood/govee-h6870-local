import { icon } from './icons.js';
import { looks, colors, artwork, sampler, clamp } from './looks.js';
import { Room, defaults, example, initialTree, syntheticTree } from './room.js';

const $ = (s) => document.querySelector(s);
const main = $('main'),
  sheet = $('#sheet');
const model = await fetch('geometry.json')
  .then((r) => r.json())
  .catch(() => ({}));
const tree = model.tree || syntheticTree();
const bridge = (model.hue || [...Array(8).fill([0, 0, 0.5]), [-0.8, 0.7, 0.35], [0.8, 0.7, 0.35]]).map(
  ([x, y, z]) => [x * 3, y * 2.1, z * 2.9],
);
const store = 'lighting-preview-v1';
const copy = (v) => JSON.parse(JSON.stringify(v));
const pages = {
  control: 'Control',
  spaces: 'Spaces',
  displays: 'Displays',
  designer: 'Designer',
  devices: 'Devices',
};
const targets = ['room', 'tree', 'hue'];
const motions = ['Wave', 'Rise', 'Orbit', 'Shimmer'];
const counts = { tree: 500, hue: 10 };
const defaultsForLight = () => ({
  on: true,
  brightness: 82,
  paused: false,
  look: looks[0],
  speed: 55,
  reverse: false,
});
function fresh() {
  return {
    tree: defaultsForLight(),
    hue: defaultsForLight(),
    names: { room: 'Living room', tree: 'Tree', hue: 'Hue lights' },
    layout: { tree: [...initialTree], hue: copy(example) },
    favorites: ['look0', 'look2', 'look5'],
    saved: [],
    still: matchMedia('(prefers-reduced-motion: reduce)').matches,
  };
}
let state = fresh();
try {
  const data = JSON.parse(localStorage.getItem(store));
  if (data?.layout?.hue?.length === 10 && data?.tree?.look) state = data;
} catch {}
function persist() {
  try {
    localStorage.setItem(store, JSON.stringify(state));
  } catch {
    notify('Changes will last until you close the page');
  }
}
const esc = (s) =>
  String(s).replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const label = (k) => esc(state.names[k]);
let toastTimer;
function notify(text) {
  const toast = $('#toast');
  toast.textContent = text;
  toast.classList.add('visible');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('visible'), 2400);
}
const canvas = document.createElement('canvas');
canvas.id = 'stage';
canvas.setAttribute('role', 'img');
const room = new Room(canvas, tree);
let page,
  panel = 'effects',
  target = 'room',
  display = 'tree',
  selected = 0,
  plan = false,
  expanded = false;
let draft,
  highlight = null,
  identTimer,
  dirty = true,
  priorLayout = null,
  drag = null;
const times = { tree: 0, hue: 0 },
  artCache = new Map();
const current = () => state[target === 'hue' ? 'hue' : 'tree'];
const chosen = () => (target === 'room' ? ['tree', 'hue'] : [target]);
const mix = () => target === 'room' && JSON.stringify(state.tree) !== JSON.stringify(state.hue);
const colorLook = (color) => ({ id: 'solid', name: 'Solid color', motion: 'Solid', colors: [color] });
const lampName = (i) => (i === 0 ? label('tree') : 'Hue light ' + i);
const lamp = () => (selected === 0 ? state.layout.tree : state.layout.hue[selected - 1]);
const totalLabel = (k) =>
  k === 'room' ? '2 displays · 510 lights' : k === 'tree' ? '2 strands · 500 lights' : '1 bridge · 10 lights';

const isFavorite = (id) => state.favorites.includes(id);
const allLooks = () => [...state.saved, ...looks];
const svgButton = (act, title, symbol, extra = '') =>
  '<button class="icon ' +
  extra +
  '" data-act="' +
  act +
  '" aria-label="' +
  title +
  '" title="' +
  title +
  '">' +
  icon(symbol) +
  '</button>';
const section = (name, extra = '') => '<div class="section"><h2>' + name + '</h2>' + extra + '</div>';
function buttons(items, active, act, extra = '') {
  return (
    '<div class="segments ' +
    extra +
    '">' +
    items
      .map(
        ([id, title]) =>
          '<button data-act="' +
          act +
          '" data-id="' +
          id +
          '" aria-pressed="' +
          (id === active) +
          '">' +
          title +
          '</button>',
      )
      .join('') +
    '</div>'
  );
}
const nearLabel = (pct) => pct < 43 || pct > 82;
function slider(id, title, v, min, max, unit = '', symbol = '', step = 1) {
  const pct = (100 * (v - min)) / (max - min);
  return (
    '<label class="bar ' +
    id +
    (nearLabel(pct) ? ' edge' : '') +
    '" style="--amount:' +
    pct +
    '%"><span>' +
    (symbol ? icon(symbol, 19) : '') +
    title +
    '</span><output>' +
    v +
    unit +
    '</output><input type="range" min="' +
    min +
    '" max="' +
    max +
    '" step="' +
    step +
    '" value="' +
    v +
    '" data-id="' +
    id +
    '" data-unit="' +
    unit +
    '" aria-label="' +
    title +
    '"></label>'
  );
}
function paintArt() {
  for (const c of document.querySelectorAll('[data-art]')) {
    const look = allLooks().find((l) => l.id === c.dataset.art);
    if (!look) continue;
    if (!artCache.has(look.id)) {
      const image = document.createElement('canvas');
      artwork(image, look);
      artCache.set(look.id, image);
    }
    const cached = artCache.get(look.id);
    c.width = cached.width;
    c.height = cached.height;
    c.getContext('2d').drawImage(cached, 0, 0);
  }
}
function nav() {
  $('nav').innerHTML = Object.entries(pages)
    .map(
      ([key, name]) =>
        '<a href="#' +
        key +
        '" ' +
        (page === key ? 'aria-current="page"' : '') +
        '>' +
        icon(key, 23) +
        '<span>' +
        name +
        '</span></a>',
    )
    .join('');
  $('.gear').innerHTML = icon('settings');
}
function heading(title, subtitle, action = '', extra = '') {
  const name = action
    ? '<button class="title" data-act="' + action + '">' + title + icon('down', 20) + '</button>'
    : title;
  return '<div class="heading"><div><h1>' + name + '</h1><p>' + subtitle + '</p></div>' + extra + '</div>';
}
function stageHTML() {
  const floor = page === 'spaces' && plan;
  return (
    '<div class="stage ' +
    (floor ? 'plan ' : '') +
    (expanded ? 'expanded' : '') +
    '"><div class="viewer"></div>' +
    '<div class="hud">' +
    (floor ? '' : svgButton('reset-camera', 'Reset view', 'reset')) +
    svgButton('expand', expanded ? 'Close full view' : 'Full view', expanded ? 'shrink' : 'expand') +
    '</div>' +
    '<div class="stage-foot">' +
    (floor ? 'Drag a marker to move it' : icon('orbit', 15) + ' Drag to rotate') +
    '</div>' +
    (expanded
      ? '<div class="stage-title">' +
        label(page === 'displays' ? display : page === 'spaces' ? 'room' : target) +
        '</div>'
      : '') +
    '</div>'
  );
}
function nowPlaying() {
  const d = current(),
    look = d.look,
    solid = look.id === 'solid',
    mixed = mix();
  const canPlay = d.paused || !d.on || state.still;
  return (
    '<div class="now"><div class="playing ' +
    (!d.paused && d.on && !state.still && !solid ? 'moving' : '') +
    '">' +
    look.colors.map((color, i) => '<i style="--n:' + i + ';--c:' + color + '"></i>').join('') +
    '</div>' +
    '<div class="now-info"><strong>' +
    (mix() ? 'Mixed settings' : esc(look.name)) +
    '</strong><small>' +
    (mixed
      ? 'Choose a look for both displays'
      : !d.on
        ? 'Switched off'
        : solid
          ? look.colors[0].toUpperCase()
          : d.paused
            ? 'Paused'
            : state.still
              ? 'Still preview'
              : look.motion + ' · ' + d.speed + '% speed') +
    '</small></div>' +
    (!solid ? svgButton('pause', canPlay ? 'Play' : 'Pause', canPlay ? 'play' : 'pause', 'raised') : '') +
    svgButton('tune', 'Edit look in Designer', 'control', 'raised') +
    '</div>'
  );
}
function control() {
  const d = current(),
    power = chosen().some((k) => state[k].on);
  const sw =
    '<button data-act="power" class="power" aria-label="Power" aria-pressed="' +
    power +
    '">' +
    icon('power', 24) +
    '</button>';
  return (
    heading(label(target), totalLabel(target), 'targets', sw) +
    '<div class="work"><div class="visual">' +
    stageHTML() +
    '<div class="under">' +
    nowPlaying() +
    slider('brightness', 'Brightness', d.brightness, 0, 100, '%', 'sun') +
    '</div></div>' +
    '<div class="menu"><div class="tabs">' +
    buttons(
      [
        ['effects', 'Effects'],
        ['color', 'Color'],
        ['saved', icon('heart', 15) + ' Saved'],
      ],
      panel,
      'panel',
    ) +
    '</div>' +
    '<div id="collection">' +
    collection() +
    '</div></div></div>'
  );
}
function collection() {
  if (panel === 'color') {
    const value = current().look.colors[0];
    const solid = current().look.id === 'solid' && !mix();
    return (
      '<div class="swatches">' +
      colors
        .map(
          (col) =>
            '<button class="coin" style="background:' +
            col +
            '" aria-label="Color ' +
            col +
            '" data-act="color" data-id="' +
            col +
            '" aria-pressed="' +
            (value === col && solid) +
            '">' +
            (value === col && solid ? icon('check', 18) : '') +
            '</button>',
        )
        .join('') +
      '</div><label class="row custom">' +
      icon('palette') +
      'Custom color<input type="color" data-id="solid" value="' +
      value +
      '"></label>'
    );
  }
  const list = allLooks().filter((l) => panel === 'effects' || isFavorite(l.id));
  if (!list.length)
    return (
      '<div class="blank">' +
      icon('heart', 30) +
      '<h3>Save a favorite</h3><p>Tap the heart on an effect to find it here.</p></div>'
    );
  return (
    '<div class="gallery">' +
    list
      .map((look) => {
        const active = !mix() && current().look.id === look.id;
        return (
          '<div class="tile ' +
          (active ? 'selected' : '') +
          '"><button data-act="look" data-id="' +
          look.id +
          '" class="art" aria-pressed="' +
          active +
          '">' +
          '<canvas data-art="' +
          look.id +
          '"></canvas><span>' +
          esc(look.name) +
          '</span></button>' +
          '<button class="heart" data-act="fav" data-id="' +
          look.id +
          '" aria-label="Favorite ' +
          esc(look.name) +
          '" aria-pressed="' +
          isFavorite(look.id) +
          '">' +
          icon('heart', 16, isFavorite(look.id)) +
          '</button>' +
          (active ? '<i class="picked">' + icon('check', 12) + '</i>' : '') +
          '</div>'
        );
      })
      .join('') +
    '</div>'
  );
}
function placement() {
  const p = lamp(),
    v = p.map((n) => Number(n.toFixed(2)));
  const same = selected ? state.layout.hue.filter((x) => x.every((n, i) => n === p[i])).length : 0;
  return (
    section(
      'Placement',
      '<button data-act="undo" class="text" ' + (!priorLayout ? 'disabled' : '') + '>Undo move</button>',
    ) +
    '<button class="row choose" data-act="fixtures">' +
    icon(selected ? 'devices' : 'tree') +
    '<strong>' +
    lampName(selected) +
    '</strong>' +
    icon('down', 19) +
    '</button>' +
    (same > 1
      ? '<p class="tip">' +
        same +
        ' lights share this position. Select one and drag its marker in Floor plan.</p>'
      : '') +
    '<div class="ranges">' +
    slider('x', 'Left / right', v[0], -3.1, 3.1, ' m', '', 0.01) +
    slider('y', 'Back / front', v[1], -2.2, 2.2, ' m', '', 0.01) +
    slider('z', 'Height', v[2], 0, selected ? 2.9 : 0.35, ' m', '', 0.01) +
    '</div>' +
    section('Starting positions') +
    '<div class="pair"><button data-act="example">Example room</button><button data-act="bridge">Bridge layout</button></div>' +
    '<p class="note">The room is an example. Bridge layout uses the original Hue coordinates, including shared positions. Edits stay on this browser.</p>'
  );
}
function spaces() {
  return (
    heading('Living room', '6.4 × 4.6 m · Example space') +
    '<div class="work"><div class="visual">' +
    buttons(
      [
        ['orbit', icon('spaces', 18) + ' Orbit'],
        ['floor', icon('move', 18) + ' Floor plan'],
      ],
      plan ? 'floor' : 'orbit',
      'view',
    ) +
    stageHTML() +
    '<div class="caption"><span class="tree-dot">T</span> ' +
    label('tree') +
    ' <span class="hue-dot">1–10</span> ' +
    label('hue') +
    '</div></div>' +
    '<div class="menu" id="placement">' +
    placement() +
    '</div></div>'
  );
}
function displays() {
  const t = display === 'tree';
  return (
    heading('Displays', '2 displays · 510 lights') +
    '<div class="work"><div class="visual">' +
    buttons(
      [
        ['tree', icon('tree', 18) + label('tree')],
        ['hue', icon('devices', 18) + label('hue')],
      ],
      display,
      'display',
    ) +
    stageHTML() +
    '<div class="caption">' +
    (t
      ? model.tree
        ? '500 scanned positions'
        : '500 simulated positions'
      : '10 channels · ' + new Set(state.layout.hue.map((a) => a.join())).size + ' positions') +
    '</div></div>' +
    '<div class="menu">' +
    section(label(display), '<button class="text" data-act="rename">Rename</button>') +
    '<div class="card">' +
    fact('Geometry', t ? 'Point cloud' : 'Light fixtures') +
    fact('Source', t ? (model.tree ? 'Joint scan' : 'Example scan') : 'Entertainment area') +
    fact('Lights', counts[display]) +
    fact('Current look', esc(state[display].look.name)) +
    '</div>' +
    section('Connected devices') +
    deviceRows(t ? [0, 1] : [2]) +
    '<div class="pair actions"><button data-act="arrange">Place in room</button><button class="primary" data-act="control-display">Control display</button></div></div></div>'
  );
}
function designer() {
  return (
    heading(
      'Designer',
      'Audition a look before applying it',
      '',
      '<button data-act="save-look" class="text">Save as…</button>',
    ) +
    '<div class="work"><div class="visual">' +
    stageHTML() +
    '<div class="under"><button class="row choose" data-act="targets">' +
    icon('spaces') +
    '<span>Apply to</span><strong>' +
    label(target) +
    '</strong>' +
    icon('down', 18) +
    '</button></div></div>' +
    '<div class="menu">' +
    section(
      'Motion',
      '<button data-act="reverse" class="text" aria-pressed="' +
        draft.reverse +
        '">' +
        icon('reset', 16) +
        ' Reverse</button>',
    ) +
    '<div class="pairs">' +
    motions
      .map(
        (m) =>
          '<button data-act="motion" data-id="' +
          m +
          '" aria-pressed="' +
          (draft.look.motion === m) +
          '">' +
          m +
          '</button>',
      )
      .join('') +
    '</div>' +
    '<div class="ranges">' +
    slider('speed', 'Speed', draft.speed, 1, 100, '%', 'speed') +
    '</div>' +
    section('Palette', '<button data-act="cycle" class="text">Next palette ' + icon('right', 16) + '</button>') +
    '<div class="palette">' +
    draft.look.colors
      .map(
        (c, i) =>
          '<label class="paint" style="background:' +
          c +
          '"><input aria-label="Palette color ' +
          (i + 1) +
          '" type="color" value="' +
          c +
          '" data-id="paint' +
          i +
          '"></label>',
      )
      .join('') +
    '</div>' +
    '<p class="note">Tap a swatch to change its color. Adjustments stay in the preview until you apply them.</p>' +
    '<div class="pair actions"><button data-act="revert">Revert</button><button data-act="apply" class="primary">Apply look</button></div></div></div>'
  );
}
const devices = [
  ['Strand 1', 'Govee H6870', '250 lights', 'tree'],
  ['Strand 2', 'Govee H6870', '250 lights', 'tree'],
  ['Hue Bridge', 'Philips Hue', '10 channels', 'hue'],
];
function fact(key, value) {
  return '<div class="row fact"><span>' + key + '</span><strong>' + value + '</strong></div>';
}
function deviceRows(ids) {
  return (
    '<div class="card">' +
    ids
      .map((i) => {
        const d = devices[i];
        return (
          '<button class="row device" data-act="device" data-id="' +
          i +
          '"><span class="mini">' +
          icon(i === 2 ? 'bridge' : 'tree', 22) +
          '</span>' +
          '<span><strong>' +
          d[0] +
          '</strong><small>' +
          d[1] +
          '</small></span><span class="count">' +
          d[2] +
          '</span>' +
          icon('right', 18) +
          '</button>'
        );
      })
      .join('') +
    '</div>'
  );
}
function equipment() {
  return (
    heading('Devices', '3 devices · Simulated connections') +
    '<div class="work"><div class="visual">' +
    stageHTML() +
    '<p class="caption">Choose a device to locate it in the room.</p></div><div class="menu">' +
    section('Govee LAN') +
    deviceRows([0, 1]) +
    section('Philips Hue') +
    deviceRows([2]) +
    '<p class="note">This prototype uses a snapshot of the lights. No device pairing or hardware commands are available.</p></div></div>'
  );
}
function refresh() {
  main.innerHTML = { control, spaces, displays, designer, devices: equipment }[page]();
  $('.viewer').append(canvas);
  canvas.setAttribute(
    'aria-label',
    page === 'displays' ? state.names[display] + ' model' : '3D preview of the living room',
  );
  paintArt();
  dirty = true;
}
function designFromTarget() {
  const d = copy(current());
  paletteIndex = Math.max(
    0,
    looks.findIndex((l) => l.colors.join() === d.look.colors.join()),
  );
  if (d.look.motion === 'Solid')
    d.look = { ...looks[0], colors: [d.look.colors[0], ...looks[0].colors.slice(1)] };
  return d;
}
function navigate() {
  if (sheet.open) sheet.close();
  expanded = false;
  document.body.classList.remove('fullscreen');
  page = Object.hasOwn(pages, location.hash.slice(1)) ? location.hash.slice(1) : 'control';
  if (page === 'designer') draft = designFromTarget();
  room.view = defaults();
  drag = null;
  highlight = null;
  nav();
  refresh();
  window.scrollTo(0, 0);
}
function go(key) {
  if (page === key) navigate();
  else location.hash = key;
}
function modal(title, body) {
  sheet.innerHTML =
    '<div class="handle"></div><div class="section"><h2 id="sheet-title">' +
    title +
    '</h2>' +
    svgButton('close', 'Close', 'close') +
    '</div>' +
    body;
  if (!sheet.open) sheet.showModal();
  sheet.scrollTop = 0;
}
function option(act, key, symbol, title, sub, active) {
  return (
    '<button data-act="' +
    act +
    '" data-id="' +
    key +
    '" class="row option" aria-pressed="' +
    active +
    '">' +
    icon(symbol, 21) +
    '<span><strong>' +
    title +
    '</strong>' +
    (sub ? '<small>' + sub + '</small>' : '') +
    '</span>' +
    (active ? icon('check', 20) : '') +
    '</button>'
  );
}
function settings() {
  modal(
    'Preview settings',
    '<div class="card">' +
      fact('Room', 'Illustrative layout') +
      fact('Tree', model.tree ? '500 scanned points' : 'Simulated') +
      fact('Hue', model.hue ? '10 mapped channels' : 'Simulated') +
      '<button class="row fact" data-act="still" aria-pressed="' +
      state.still +
      '"><span>Reduce motion</span><i class="switch"></i></button></div>' +
      '<p class="note">Try the controls freely. All changes stay in this browser. Nothing connects to Home Assistant or the lights.</p>' +
      '<button class="wide" data-act="reset">Reset this preview</button>',
  );
}
function setLight(changes) {
  for (const k of chosen()) {
    Object.assign(state[k], copy(changes));
    if (state[k].on && !state[k].brightness) state[k].brightness = 82;
  }
  persist();
  dirty = true;
}
function setLook(look) {
  setLight({ look, on: true, paused: false, speed: look.speed ?? 55, reverse: look.reverse ?? false });
  for (const k of chosen()) times[k] = 0;
}
let paletteIndex = 0;
function toggleFull() {
  expanded = !expanded;
  document.body.classList.toggle('fullscreen', expanded);
  refresh();
}
function layoutChange() {
  priorLayout = copy(state.layout);
}
function updatedPlacement() {
  $('#placement').innerHTML = placement();
  dirty = true;
  persist();
}
function designValue() {
  return { ...copy(draft.look), id: 'custom', name: 'Custom look', speed: draft.speed, reverse: draft.reverse };
}

function nameSheet(title, value, action, button) {
  modal(
    title,
    '<form><input class="name" value="' +
      esc(value) +
      '" aria-label="Name" maxlength="24" required>' +
      '<button type="submit" class="primary wide" data-act="' +
      action +
      '">' +
      button +
      '</button></form>',
  );
  $('.name').select();
}
function identify(key) {
  sheet.close();
  highlight = key;
  clearTimeout(identTimer);
  identTimer = setTimeout(() => {
    highlight = null;
    dirty = true;
  }, 3000);
  notify('Highlighting ' + state.names[key] + ' in the preview');
  dirty = true;
}
function showDevice(i) {
  const [name, manufacturer, count, k] = devices[i];
  modal(
    name,
    '<div class="card">' +
      fact('Hardware', manufacturer) +
      fact('Display', label(k)) +
      fact('Output', count) +
      fact('Connection', 'Simulated') +
      '</div><button data-act="identify" data-id="' +
      k +
      '" class="primary wide">Highlight ' +
      label(k) +
      '</button>',
  );
}
function usePositions(v) {
  layoutChange();
  state.layout.hue = copy(v);
  selected = 1;
  updatedPlacement();
  window.scrollTo(0, 0);
  notify(v === example ? 'Example positions loaded' : 'Bridge positions loaded');
}
const actions = {
  close: () => sheet.close(),
  settings,
  still() {
    state.still = !state.still;
    persist();
    settings();
    refresh();
  },
  reset() {
    modal(
      'Reset this preview?',
      '<p class="note">This removes your saved looks, names and placements on this browser.</p>' +
        '<div class="pair actions"><button data-act="close">Cancel</button><button class="primary" data-act="clear">Reset</button></div>',
    );
  },
  clear() {
    clearTimeout(toastTimer);
    $('#toast').classList.remove('visible');
    state = fresh();
    priorLayout = null;
    selected = 0;
    display = 'tree';
    target = 'room';
    panel = 'effects';
    plan = false;
    paletteIndex = 0;
    times.tree = times.hue = 0;
    artCache.clear();
    persist();
    go('control');
  },
  targets() {
    modal(
      'Choose a target',
      targets
        .map((k, i) =>
          option('target', k, ['spaces', 'tree', 'devices'][i], label(k), totalLabel(k), target === k),
        )
        .join(''),
    );
  },
  target(k) {
    target = k;
    sheet.close();
    refresh();
  },
  power() {
    const on = !chosen().some((k) => state[k].on);
    for (const k of chosen()) {
      state[k].on = on;
      if (on && !state[k].brightness) state[k].brightness = 82;
    }
    persist();
    refresh();
  },
  pause() {
    const paused = !current().paused && !state.still && current().on;
    if (!paused && state.still) {
      state.still = false;
      notify('Motion enabled in preview settings');
    }
    setLight({ paused, on: true });
    refresh();
  },
  tune: () => go('designer'),
  panel(id) {
    panel = id;
    refresh();
  },
  color(id) {
    setLook(colorLook(id));
    refresh();
  },
  look(id) {
    setLook(allLooks().find((l) => l.id === id));
    refresh();
  },
  fav(id) {
    if (isFavorite(id)) state.favorites = state.favorites.filter((item) => item !== id);
    else {
      state.favorites.push(id);
      notify('Added to Saved');
    }
    persist();
    refresh();
  },
  view(id) {
    plan = id === 'floor';
    refresh();
  },
  fixtures() {
    modal(
      'Choose a fixture',
      [state.layout.tree, ...state.layout.hue]
        .map((pos, i) =>
          option(
            'fixture',
            i,
            i ? 'devices' : 'tree',
            lampName(i),
            pos.map((n) => n.toFixed(2)).join(' · ') + ' m',
            selected === i,
          ),
        )
        .join(''),
    );
  },
  fixture(i) {
    selected = Number(i);
    sheet.close();
    updatedPlacement();
  },
  example: () => usePositions(example),
  bridge: () => usePositions(bridge),
  undo() {
    if (priorLayout) {
      state.layout = priorLayout;
      priorLayout = null;
      updatedPlacement();
    }
  },
  'reset-camera'() {
    room.view = defaults();
    dirty = true;
  },
  expand: toggleFull,
  display(id) {
    display = id;
    room.view = defaults();
    refresh();
  },
  arrange() {
    selected = display === 'tree' ? 0 : 1;
    plan = true;
    go('spaces');
  },
  'control-display'() {
    target = display;
    go('control');
  },
  rename: () => nameSheet('Rename display', state.names[display], 'confirm-rename', 'Rename'),
  'confirm-rename'() {
    const name = $('.name').value.trim();
    if (!name) {
      $('.name').value = '';
      $('.name').reportValidity();
      return;
    }
    state.names[display] = name;
    persist();
    sheet.close();
    refresh();
  },
  device: showDevice,
  identify,
  motion(id) {
    draft.look.motion = id;
    refresh();
  },
  reverse() {
    draft.reverse = !draft.reverse;
    refresh();
  },
  cycle() {
    paletteIndex = (paletteIndex + 1) % looks.length;
    draft.look.colors = [...looks[paletteIndex].colors];
    refresh();
  },
  revert() {
    draft = designFromTarget();
    refresh();
  },
  apply() {
    setLook(designValue());
    go('control');
  },
  'save-look': () =>
    nameSheet('Save look', 'My look ' + (state.saved.length + 1), 'confirm-save', 'Save and apply'),
  'confirm-save'() {
    const name = $('.name').value.trim();
    if (!name) {
      $('.name').value = '';
      $('.name').reportValidity();
      return;
    }
    const look = { ...designValue(), name, id: 'saved' + Date.now() };
    state.saved.unshift(look);
    state.favorites.push(look.id);
    setLook(look);
    panel = 'saved';
    sheet.close();
    go('control');
    notify('Look saved in this browser');
  },
};
document.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-act]');
  if (btn) {
    event.preventDefault();
    actions[btn.dataset.act](btn.dataset.id);
  } else if (event.target === sheet) {
    const rect = sheet.getBoundingClientRect();
    if (
      event.clientY < rect.top ||
      event.clientY > rect.bottom ||
      event.clientX < rect.left ||
      event.clientX > rect.right
    )
      sheet.close();
  }
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && expanded && !sheet.open) toggleFull();
});

let adjusting = null;
document.addEventListener('input', ({ target: input }) => {
  const { id, unit } = input.dataset;
  if (!id) return;
  if (input.type === 'color') {
    if (id === 'solid') setLook(colorLook(input.value));
    else {
      draft.look.colors[+id.slice(-1)] = input.value;
      input.parentElement.style.background = input.value;
    }
  } else if (input.type === 'range') {
    const value = input.valueAsNumber,
      bar = input.parentElement;
    bar.style.setProperty('--amount', (100 * (value - input.min)) / (input.max - input.min) + '%');
    bar.querySelector('output').textContent = input.value + unit;
    if (id === 'brightness') {
      bar.classList.toggle('edge', nearLabel(value));
      setLight({ brightness: value, on: value > 0 });
      $('.power').setAttribute('aria-pressed', String(value > 0));
      $('.now').outerHTML = nowPlaying();
    } else if (id === 'speed') draft.speed = value;
    else {
      if (adjusting !== input) layoutChange();
      adjusting = input;
      lamp()['xyz'.indexOf(id)] = value;
      persist();
      $('[data-act="undo"]').disabled = false;
    }
  }
  dirty = true;
});
document.addEventListener('change', ({ target: input }) => {
  if (input.dataset.id === 'solid') refresh();
  if (input === adjusting) {
    adjusting = null;
    const tip = $('.tip');
    if (tip) tip.remove();
  }
});

function near(x, y) {
  let found = -1,
    distance = 23;
  room.handles.forEach(([u, v], i) => {
    const d = Math.hypot(u - x, v - y);
    if (d < distance || (d === distance && i === selected)) {
      found = i;
      distance = d;
    }
  });
  return found;
}
canvas.onpointerdown = (e) => {
  if (!e.isPrimary || e.button !== 0 || !room.handles) return;
  const x = e.offsetX,
    y = e.offsetY,
    hit = page === 'spaces' ? near(x, y) : -1;
  drag = { id: e.pointerId, x, y, hit, ...room.view, plan: page === 'spaces' && plan, moved: false };
  if (drag.plan && hit >= 0) {
    selected = hit;
    drag.origin = room.handles[hit];
    dirty = true;
  }
  canvas.setPointerCapture(e.pointerId);
};
canvas.onpointermove = (e) => {
  if (!drag || e.pointerId !== drag.id) return;
  const dx = e.offsetX - drag.x,
    dy = e.offsetY - drag.y;
  if (!drag.moved && Math.hypot(dx, dy) < 4) return;
  if (drag.plan) {
    if (drag.hit < 0) return;
    if (!drag.moved) layoutChange();
    const [x, y] = room.cam.ground(drag.origin[0] + dx, drag.origin[1] + dy, lamp()[2]);
    lamp()[0] = x;
    lamp()[1] = y;
  } else {
    const yaw = drag.yaw - dx * 0.008;
    room.view.yaw = page === 'displays' ? yaw : clamp(yaw, 0.06, 1.49);
    room.view.pitch = clamp(drag.pitch + dy * 0.007, 0.13, 1.28);
  }
  drag.moved = true;
  dirty = true;
};
canvas.onlostpointercapture = (e) => {
  if (!drag || drag.id !== e.pointerId) return;
  if (drag.hit >= 0 && (!drag.moved || drag.plan)) {
    selected = drag.hit;
    updatedPlacement();
  }
  drag = null;
};

let last = 0;
function frame(now) {
  requestAnimationFrame(frame);
  if (document.hidden || (!dirty && now - last < 32)) return;
  const dt = Math.min(0.08, (now - last) / 1000);
  last = now;
  const lights = {},
    scope = page === 'displays' ? display : 'room';
  let animate = false;
  for (const k of ['tree', 'hue']) {
    const audition = page === 'designer' && chosen().includes(k);
    const d = audition ? draft : state[k];
    const brightness = audition ? Math.max(0.7, d.brightness / 100) : d.on ? d.brightness / 100 : 0;
    if (!state.still && brightness && (audition || !d.paused) && d.look.motion !== 'Solid') {
      times[k] += dt * (0.12 + d.speed * 0.017) * (d.reverse ? -1 : 1);
      if (scope === 'room' || scope === k) animate = true;
    }
    lights[k] = { look: d.look, brightness };
  }
  if (!dirty && !animate) return;
  room.render({
    scope,
    plan: page === 'spaces' && plan,
    layout: state.layout,
    selection: selected,
    focus: page === 'control' || page === 'designer' ? target : 'room',
    markers: page === 'spaces',
    highlight,
    sample: (k) => sampler(lights[k].look, times[k], lights[k].brightness),
  });
  dirty = false;
}
new ResizeObserver(() => {
  dirty = true;
}).observe(canvas);
window.addEventListener('hashchange', navigate);
navigate();
requestAnimationFrame(frame);
