import {
  clone,
  installation,
  restorePreview,
  storedPreview,
  fixtures,
  available,
  addFixtures,
  selection,
  members,
  portsFor,
  saveSpace,
  combine,
  separate,
  putAway,
  endHolds,
  isStrand,
  isTree,
  positionOf,
} from './installation.js';
import { icon } from './icons.js';
import { looks, colors, artwork, sampler, clamp } from './looks.js';
import { Scene, defaults, example, initialTree, syntheticTree } from './room.js';
import { PreviewPlayer, musicDefaults, modes, tracks, musicSampler, visualizerArt } from './music.js';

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
const store = 'lighting-preview-v2';
const copy = clone;
const pages = { control: 'Control', music: 'Music', designer: 'Create', setup: 'Setup' };
const secondary = ['spaces', 'displays', 'devices'];
const motions = ['Wave', 'Rise', 'Orbit', 'Shimmer'];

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
    ...installation(defaultsForLight()),
    music: musicDefaults(),

    layout: { tree: [...initialTree], hue: copy(example) },
    favorites: ['look0', 'look2', 'look5'],
    saved: [],
    still: matchMedia('(prefers-reduced-motion: reduce)').matches,
  };
}
let state = fresh();
try {
  const saved = JSON.parse(localStorage.getItem(store) ?? localStorage.getItem('lighting-preview-v1'));
  if (saved?.layout?.hue?.length === 10) {
    const data = restorePreview(saved);
    if (!data.displays && data.tree?.look) {
      Object.assign(data, installation(data.tree, data.hue, data.names));
      delete data.names;
      delete data.tree;
      delete data.hue;
    }
    if (data.displays?.[data.home] || data.spaces?.[data.home]) state = data;
    state.music = { ...musicDefaults(), ...state.music };
  }
} catch {}
const player = new PreviewPlayer();
let musicTarget = state.home,
  loadingFile = false;
const followsMusic = (k) => player.playing && chosen(musicTarget).includes(k);
const sourceName = () =>
  ({ sendspin: 'Music Assistant', wled: 'WLED AudioSync', file: 'Local file' })[player.source];
function persist() {
  try {
    localStorage.setItem(store, JSON.stringify(storedPreview(state)));
  } catch {
    notify('Changes will last until you close the page');
  }
}
const esc = (s) =>
  String(s).replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );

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
const scene = new Scene(canvas, tree);
let page,
  panel = 'effects',
  target = state.home,
  display = members(state, state.home)[0],
  arranging = null,
  selected = 0,
  plan = false,
  expanded = false;
let draft,
  highlight = null,
  identTimer,
  dirty = true,
  priorLayout = null,
  drag = null;
const times = {},
  artCache = new Map();
const ids = () => Object.keys(state.displays);
const chosen = (value = target) => members(state, value);
const ports = (value) => portsFor(state, value);
const light = (k) => state.displays[k].light;
const current = () => light(chosen()[0]);
const mix = () =>
  chosen().some((k) => {
    const { brightness, ...one } = light(k);
    const { brightness: other, ...two } = current();
    return JSON.stringify(one) !== JSON.stringify(two);
  });
const shortList = (value) => {
  const list = chosen(value);
  return list.slice(0, 2).map(label).join(' · ') + (list.length > 2 ? ' + ' + (list.length - 2) + ' more' : '');
};
const label = (value) =>
  Array.isArray(value) ? value.length + ' displays' : esc((state.spaces[value] || state.displays[value]).name);
const symbol = (value) =>
  Array.isArray(value)
    ? 'displays'
    : state.spaces[value]
      ? 'spaces'
      : isTree(ports(value))
        ? 'tree'
        : ports(value).length === 1
          ? 'lamp'
          : 'devices';
const activeTarget = () =>
  page === 'music'
    ? musicTarget
    : page === 'displays'
      ? display
      : page === 'spaces'
        ? (arranging ?? ids())
        : page === 'devices'
          ? ids()
          : target;
const layoutIndices = () => [...new Set(ports(arranging ?? ids()).map(positionOf))];
const lampName = (i) => (i === 0 ? label(ids().find((k) => ports(k).some(isStrand))) : holdTitle(i));
const lamp = () => (selected === 0 ? state.layout.tree : state.layout.hue[selected - 1]);
const colorLook = (color) => ({ id: 'solid', name: 'Solid color', motion: 'Solid', colors: [color] });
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
          '<button type="button" data-act="' +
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
    if (c.dataset.art.startsWith('viz-')) {
      visualizerArt(c, c.dataset.art.slice(4));
      continue;
    }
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
        ((secondary.includes(page) ? 'setup' : page) === key ? 'aria-current="page"' : '') +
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
function tappableLights() {
  if (!['control', 'music'].includes(page)) return [];
  const all = ports(activeTarget());
  return all.length > 1 ? all.filter((p) => !isStrand(p)) : [];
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
    (page === 'music' ? spectrum() : '') +
    '<div class="stage-foot">' +
    (floor
      ? 'Drag a marker to move it'
      : icon('orbit', 15) + (tappableLights().length ? ' Drag to rotate · Tap a light' : ' Drag to rotate')) +
    '</div>' +
    (expanded ? '<div class="stage-title">' + label(activeTarget()) + '</div>' : '') +
    '</div>'
  );
}
function clock(seconds) {
  return Math.floor(seconds / 60) + ':' + String(Math.floor(seconds % 60)).padStart(2, '0');
}
function transport() {
  return svgButton(
    'listen',
    player.playing ? 'Pause audio' : 'Play audio',
    player.playing ? 'pause' : 'play',
    'listen primary',
  );
}
function songCard(compact = false) {
  const { name, bpm, art } = player.track;
  const nameText = esc(name);
  const sub = player.source === 'file' ? 'On this device' : bpm + ' BPM · Demo loop';
  return `<div class="record ${compact ? 'compact' : ''}">
    <div class="song">
    <canvas class="cover" data-art="${art}" aria-hidden="true"></canvas>
    <button class="metadata" data-act="${compact ? 'open-music' : 'sources'}">
      <strong>${nameText}</strong>
      <small>${compact ? label(musicTarget) + ' · ' + modes[state.music.mode] : sub}</small>
    </button>
    ${compact ? '' : svgButton('mute', player.muted ? 'Unmute audio' : 'Mute audio', player.muted ? 'muted' : 'volume')}
    ${transport()}
    ${compact || player.source === 'file' ? '' : svgButton('next', 'Next demo track', 'next')}
    </div>
    ${
      compact
        ? ''
        : `<label class="timeline"><span id="elapsed">${clock(player.time)}</span>
      <input type="range" id="seek" aria-label="Playback position" value="${player.time}" min="0" step=".01" max="${player.duration}" style="--played:${(100 * player.time) / player.duration}%">
      <span>${clock(player.duration)}</span></label>`
    }
  </div>`;
}
function spectrum() {
  return (
    '<div class="equalizer" aria-hidden="true">' +
    Array.from({ length: 16 }, (_, i) => `<i style="--level:.1;--band:${i}"></i>`).join('') +
    '</div>'
  );
}
function updatePlayer(audio) {
  const seek = $('#seek');
  if (seek && !seeking) {
    seek.value = player.time;
    seek.style.setProperty('--played', (100 * player.time) / player.duration + '%');
    $('#elapsed').textContent = clock(player.time);
  }
  if (!state.still) {
    const bars = document.querySelectorAll('.equalizer i');
    bars.forEach((el, i) => el.style.setProperty('--level', 0.1 + audio.bins[i % 16] * 0.9));
  }
}
function music() {
  const s = state.music;
  const route = `<button class="route" data-act="routes">${icon(symbol(musicTarget), 17)}<span>${label(musicTarget)}</span>${icon('down', 16)}</button>`;
  const source =
    sourceName() +
    (player.source === 'sendspin'
      ? ' · Sendspin demo'
      : player.source === 'wled'
        ? ' · Demo'
        : ' · Private playback');
  const visualizers = Object.entries(modes)
    .map(([key, name]) => {
      const art =
        key === 'pulse'
          ? player.track.art
          : key === 'look'
            ? light(chosen(musicTarget)[0]).look.id
            : 'viz-' + key;
      const selected = key === s.mode;
      return `<div class="tile ${selected ? 'selected' : ''}">
      <button data-act="visualizer" data-id="${key}" class="art" aria-pressed="${selected}">
        <canvas data-art="${art.startsWith('viz-') || allLooks().some((l) => l.id === art) ? art : 'look5'}"></canvas>
        <span>${name}</span></button>
      ${selected ? '<i class="picked">' + icon('check', 12) + '</i>' : ''}</div>`;
    })
    .join('');
  const response = {
    scroll: 'Waves of sound travel upward from the ground.',
    spectrum: 'Sixteen frequency bands spread across the scene.',
    ripples: 'Bass hits send ripples up through the lights.',
    vu: 'Bass and volume raise the light level from the ground.',
    pulse: 'Bass, mids and highs brighten different heights.',
    look: 'Follows the full mix by default. Choose a band or turn response off in Create.',
  };
  const keys = chosen(musicTarget);
  const off = keys.filter((k) => !light(k).on);
  return (
    heading('Music', '', '', route) +
    `<div class="work music-work"><div class="visual">
      ${stageHTML()}
      ${songCard()}
      ${quickActions(musicTarget)}
      <button class="audio-source" data-act="sources">${icon('audio', 19)}<span>${source}</span>${icon('down', 17)}</button>
      ${off.length ? `<button class="wide" data-act="wake">Turn on ${off.map(label).join(' and ')}</button>` : ''}
      ${state.still ? '<button class="wide" data-act="settings">Motion reduced · Preview settings</button>' : ''}
    </div><div class="menu">
      ${section('Visualizer', '<button data-act="tuning" class="text">' + icon('control', 17) + ' Tune</button>')}
      <div class="gallery viz">${visualizers}</div>
      <p class="note">${response[s.mode]}</p>
      ${s.mode === 'look' ? '<button class="wide" data-act="music-designer">Edit audio response</button>' : ''}
      ${
        player.source === 'sendspin' && s.mode !== 'look'
          ? `<button class="row album" data-act="album" aria-pressed="${s.album}">
         <span class="chips">${looks
           .find((l) => l.id === player.track.art)
           .colors.map((c) => `<i style="background:${c}"></i>`)
           .join('')}</span>Album colors<i class="switch"></i></button>`
          : ''
      }
      <p class="note">Playback stays on this device. The bridge inputs are simulated.</p>
    </div></div>`
  );
}

function sources() {
  modal(
    'Audio source',
    option(
      'source',
      'sendspin',
      'music',
      'Music Assistant',
      'Sendspin demo · Clock and album colors',
      player.source === 'sendspin',
    ) +
      option(
        'source',
        'wled',
        'audio',
        'WLED AudioSync',
        'Demo · Audio bands without album art',
        player.source === 'wled',
      ) +
      option(
        'file',
        'local',
        'file',
        'Choose an audio file',
        'Play a file from this device',
        player.source === 'file',
      ) +
      '<p class="note">Demo loops play here only. Files are decoded in this browser and never uploaded. Choose a short track up to 24 MB.</p>',
  );
}
function tuning() {
  const s = state.music;
  modal(
    'Tune response',
    `<div class="monitor"><span>Input levels</span>${spectrum()}</div><div class="ranges">
    ${slider('sensitivity', 'Sensitivity', s.sensitivity, 10, 300, '%', '', 5)}
    ${slider('smoothing', 'Smoothing', s.smoothing, 0, 95, '%', '', 5)}
    ${player.source === 'sendspin' ? slider('offset', 'Sync offset', s.offset, -500, 2000, ' ms', '', 25) : ''}
    </div>
    <p class="note">Higher sensitivity brings out quieter sounds. Smoothing gives each hit a longer fade.</p>
    ${player.source === 'sendspin' ? '<p class="note">Negative offset makes the lights react earlier. Positive offset delays them.</p>' : ''}
    <div class="pair actions"><button data-act="neutral">Reset tuning</button><button class="primary" data-act="close">Done</button></div>`,
  );
}
function audioDesigner() {
  const response = draft.look.response || 'off';
  return (
    section('Audio response', transport()) +
    buttons(
      [
        ['off', 'Off'],
        ['level', 'Mix'],
        ['bass', 'Bass'],
        ['mids', 'Mids'],
        ['highs', 'Highs'],
      ],
      response,
      'response',
    ) +
    '<p class="note">Choose a band and press play to try it. Saved looks use this setting in Music under My look.</p>'
  );
}
const filePicker = $('#audio-file');
filePicker.onchange = async () => {
  const [file] = filePicker.files;
  if (!file) return;
  filePicker.value = '';
  sheet.close();
  if (file.size > 24 * 1024 * 1024) return notify('Choose a shorter track under 24 MB');
  loadingFile = true;
  notify('Opening audio on this device…');
  try {
    await player.open(file);
    if (loadingFile) notify('Audio file ready');
  } catch {
    notify('Could not open the file. Try an MP3 or WAV.');
  } finally {
    loadingFile = false;
    refresh();
  }
};
let seeking = false;
async function audioAction(task) {
  try {
    await task();
  } catch {
    player.pause();
    notify('Playback unavailable. Try again in Safari or Chrome.');
  }
  refresh();
}
function routeLook(look) {
  if (look.response && look.response !== 'off') {
    state.music.mode = 'look';
    musicTarget = target;
    return;
  }
  if (!player.playing) return;
  const remaining = chosen(musicTarget).filter((id) => !chosen().includes(id));
  if (!remaining.length) player.pause();
  else if (remaining.length !== chosen(musicTarget).length) musicTarget = selection(remaining);
}
const musicActions = {
  'open-music': () => go('music'),
  'music-designer'() {
    target = musicTarget;
    go('designer');
  },
  sources,
  tuning,
  source(id) {
    loadingFile = false;
    player.select(id, id === 'wled' ? 1 : 0);
    sheet.close();
    refresh();
  },
  file() {
    sheet.close();
    filePicker.click();
  },
  wake() {
    for (const k of chosen(musicTarget)) {
      light(k).on = true;
      light(k).brightness ||= 82;
    }
    persist();
    refresh();
  },
  listen() {
    if (loadingFile) return notify('Opening audio…');
    $('#toast').classList.remove('visible');
    if (page === 'designer' && !player.playing) musicTarget = target;
    player.offset = state.music.offset;
    audioAction(() => (player.playing ? player.pause() : player.play()));
  },
  next() {
    if (loadingFile) return;
    const resume = player.playing;
    player.select(player.source, (player.index + 1) % tracks.length);
    audioAction(() => resume && player.play());
  },
  mute() {
    player.volume(!player.muted);
    refresh();
  },
  visualizer(id) {
    if (player.playing && state.music.mode !== id) endHolds(holds, ports(musicTarget));
    state.music.mode = id;
    persist();
    refresh();
  },
  album() {
    state.music.album = !state.music.album;
    persist();
    refresh();
  },
  neutral() {
    const { sensitivity, smoothing, offset } = musicDefaults();
    Object.assign(state.music, { sensitivity, smoothing, offset });
    player.align(offset);
    persist();
    tuning();
    dirty = true;
  },
  response(id) {
    draft.look.response = id;
    refresh();
  },
};

function nowPlaying() {
  if (player.playing && chosen().some(followsMusic)) return songCard(true);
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
      ? 'Choose a look to play together'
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
    svgButton('tune', 'Edit look in Create', 'control', 'raised') +
    '</div>'
  );
}
function control() {
  const levels = chosen().map((k) => light(k).brightness);
  const avg = Math.round(levels.reduce((sum, n) => sum + n, 0) / levels.length);
  const power = chosen().some((k) => light(k).on);
  const sw =
    '<button data-act="power" class="power" aria-label="Power" aria-pressed="' +
    power +
    '">' +
    icon('power', 24) +
    '</button>';
  return (
    heading(
      label(target),
      Array.isArray(target) || state.spaces[target] ? shortList(target) : '',
      ids().length > 1 ? 'targets' : '',
      sw,
    ) +
    '<div class="work"><div class="visual">' +
    stageHTML() +
    '<div class="under">' +
    nowPlaying() +
    slider('brightness', new Set(levels).size > 1 ? 'Avg. brightness' : 'Brightness', avg, 0, 100, '%', 'sun') +
    quickActions(target) +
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
  const same = selected
    ? layoutIndices().filter((j) => j && state.layout.hue[j - 1].every((n, i) => n === p[i])).length
    : 0;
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
      ? '<p class="tip">' + same + ' lights share this position. Select one and drag its marker in Top view.</p>'
      : '') +
    '<div class="ranges">' +
    slider('x', 'Left / right', v[0], -3.1, 3.1, ' m', '', 0.01) +
    slider('y', 'Back / front', v[1], -2.2, 2.2, ' m', '', 0.01) +
    slider('z', 'Height', v[2], 0, selected ? 2.9 : 0.35, ' m', '', 0.01) +
    '</div>' +
    (layoutIndices().some((p) => p > 0)
      ? section('Starting positions') +
        '<div class="pair"><button data-act="example">Example layout</button><button data-act="bridge">Bridge layout</button></div>' +
        '<p class="note">Bridge layout uses the original Hue coordinates, including shared positions. Edits stay on this browser.</p>'
      : '')
  );
}
function spatialLayout() {
  return (
    back() +
    heading(arranging ? label(arranging) : 'Spatial layout', 'Shared positions · Preview only') +
    '<div class="work"><div class="visual">' +
    buttons(
      [
        ['orbit', icon('spaces', 18) + ' Orbit'],
        ['floor', icon('move', 18) + ' Top view'],
      ],
      plan ? 'floor' : 'orbit',
      'view',
    ) +
    stageHTML() +
    '<div class="caption">Tap a marker to select a light</div></div>' +
    '<div class="menu" id="placement">' +
    placement() +
    '</div></div>'
  );
}
const back = () => `<button class="text back" data-act="setup">${icon('right', 16)}Setup</button>`;
function setup() {
  const free = available(state);
  const spaces = Object.keys(state.spaces);
  const several = ids().length > 1;
  return (
    heading(
      'Setup',
      '',
      '',
      free.length ? `<button class="route" data-act="add">${icon('plus', 17)}Add lights</button>` : '',
    ) +
    `<div class="work setup-work"><div>
    ${section('Your displays')}
    <div class="card setup-list">${ids()
      .map((id) => item(id, 'details'))
      .join('')}</div>
    ${
      several
        ? `<button class="wide" data-act="combine">${icon('displays', 18)}Combine into one display</button>`
        : free.includes(7)
          ? `${section('Nearby lights')}<div class="card discover">
      <div class="row"><span class="mini">${icon('lamp')}</span><span><strong>Reading lamp</strong><small>Hue · Simulated</small></span>
      <button class="route" data-act="quick-add">${icon('plus', 16)}Add</button></div></div>`
          : ''
    }
    </div><div>
    ${
      several
        ? section(
            'Spaces',
            '<button class="text" data-act="new-space">' + icon('plus', 16) + 'New space</button>',
          ) +
          (spaces.length
            ? `<div class="card setup-list">${spaces.map((id) => item(id, 'manage-space')).join('')}</div>`
            : `<button class="empty-space" data-act="new-space">${icon('spaces', 26)}<span><strong>Save a group you use often</strong><small>Group displays for a patio, front yard or holiday show.</small></span>${icon('right', 17)}</button>`)
        : ''
    }
    ${section('More options')}
    <div class="card setup-list">
    ${option('arrange', 'all', 'move', 'Spatial layout', 'Place lights in 3D', false)}
    ${option('hardware', '', 'bridge', 'Devices', 'View hardware connections', false)}
    ${option('settings', '', 'settings', 'Preview settings', 'Motion and reset', false)}
    </div></div></div>`
  );
}
function displays() {
  const d = state.displays[display],
    tree = isTree(d.ports);
  const count = d.ports.reduce((n, p) => n + (isStrand(p) ? 250 : 1), 0);
  return (
    back() +
    heading(label(display), '', '', '<button class="text" data-act="rename">Rename</button>') +
    `<div class="work"><div class="visual">${stageHTML()}
    <button class="wide primary" data-act="control-display">Control display</button></div>
    <div class="menu">${section('Display details')}
    <div class="card">${fact('Lights', count)}${fact('Current look', esc(d.light.look.name))}
    ${fact('Geometry', tree ? (model.tree ? '3D scan' : 'Sample tree') : d.ports.length === 1 ? 'Single light' : 'Light group')}</div>
    ${section('Connected lights')}
    <div class="card">${d.ports.map((p) => fact(fixtures[p], isStrand(p) ? 'Govee H6870' : 'Hue Bridge')).join('')}</div>
    ${d.ports.length > 1 ? '<button class="wide" data-act="split">Separate lights</button>' : ''}
    ${ids().length > 1 ? '<button class="wide" data-act="remove">Remove from preview</button>' : ''}
    </div></div>`
  );
}
function equipment() {
  const hardware = [
    ['Strand 1', 'Govee H6870', [0]],
    ['Strand 2', 'Govee H6870', [11]],
    ['Hue Bridge', 'Philips Hue', Array.from({ length: 10 }, (_, i) => i + 1)],
  ];
  return (
    back() +
    heading('Devices', 'Simulated connections') +
    `<div class="work"><div class="visual">${stageHTML()}<p class="caption">Tap a device to locate it in the preview.</p></div>
    <div class="menu">${section('Hardware')}<div class="card setup-list">
    ${hardware
      .map(([name, brand, list], i) => {
        const owners = ids().filter((k) => ports(k).some((p) => list.includes(p)));
        return owners.length
          ? option(
              'device',
              i,
              i === 2 ? 'bridge' : 'tree',
              name,
              brand + ' · ' + owners.map(label).join(', '),
              false,
            )
          : '';
      })
      .join('')}</div>
    <p class="note">The preview uses example connections and never sends commands to hardware.</p></div></div>`
  );
}
function designer() {
  return (
    heading(
      'Create',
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
    audioDesigner() +
    '<div class="pair actions"><button data-act="revert">Revert</button><button data-act="apply" class="primary">Apply look</button></div></div></div>'
  );
}
function fact(key, value) {
  return '<div class="row fact"><span>' + key + '</span><strong>' + value + '</strong></div>';
}
// The same chooser serves Control, Music and Create. Edits stay in the sheet
// until the user commits, even if the sheet is dismissed with a swipe or Esc.
let pickingMusic = false,
  picks = [],
  purpose,
  editingSpace = null;
function choose(value, forMusic = false) {
  $('#toast').classList.remove('visible');
  if (forMusic) {
    musicTarget = value;
  } else {
    target = value;
    if (!player.playing) musicTarget = value;
    if (!Array.isArray(value)) {
      state.home = value;
      persist();
    }
  }
  sheet.close();
  scene.view = defaults();
  refresh();
}
function summary(id) {
  if (state.spaces[id]) return shortList(id);
  const d = light(id);
  return followsMusic(id)
    ? 'Music · ' + modes[state.music.mode]
    : d.on
      ? esc(d.look.name) + ' · ' + d.brightness + '%'
      : 'Off';
}
const item = (id, action, active = false) => option(action, id, symbol(id), label(id), summary(id), active);
function picker(forMusic = false) {
  pickingMusic = forMusic;
  const value = forMusic ? musicTarget : target;
  const spaces = Object.keys(state.spaces);
  modal(
    forMusic ? 'Sync music to' : 'Control',
    (ids().length > 1
      ? `<button class="wide pick-many" data-act="multi">${icon('displays', 19)}Choose several</button>`
      : '') +
      (spaces.length
        ? section('Spaces') + spaces.map((id) => item(id, 'pick', id === value)).join('') + section('Displays')
        : '') +
      ids()
        .map((id) => item(id, 'pick', id === value))
        .join('') +
      (available(state).length
        ? '<button class="wide" data-act="add">' + icon('plus', 18) + ' Add lights</button>'
        : ''),
  );
}
function selectMany(mode, initial = [], id = null) {
  picks = [...initial];
  purpose = mode;
  editingSpace = id;
  const [title, tip, button] = {
    music: ['Sync together', 'Pick the displays that should follow the music.', 'Sync selection'],
    control: [
      'Control together',
      'Control these together for now. Save them as a space anytime.',
      'Use selection',
    ],
    space: ['Displays in this space', 'Choose at least two displays. You can arrange them later.', 'Next'],
    combine: [
      'Combine displays',
      'Choose parts of one object. They will share a name and use the first selection’s look.',
      'Next',
    ],
    add: ['Add lights', 'Each light starts with its own controls. These are simulated devices.', 'Add selected'],
  }[mode];
  const availableRows =
    mode === 'add'
      ? available(state)
          .sort((a, b) => Number(b === 7) - Number(a === 7))
          .map((p) =>
            option(
              'tick',
              p,
              isStrand(p) ? 'tree' : p === 7 || p === 6 ? 'lamp' : 'devices',
              fixtures[p],
              isStrand(p) ? 'Govee · 250 lights' : 'Hue · Color light',
              false,
            ),
          )
          .join('')
      : ids()
          .map((k) => item(k, 'tick', picks.includes(k)))
          .join('');
  modal(
    title,
    `<p class="note">${tip}</p><div class="pick-list">${availableRows}</div>
    <div class="pick-footer"><button class="text" data-act="all">Select all</button>
    <button class="primary" id="accept-picks" data-act="use-picks">${button}</button></div>`,
  );
  checkPicks();
}
function checkPicks() {
  const rows = sheet.querySelectorAll('[data-act="tick"]');
  const btn = $('#accept-picks');
  btn.dataset.text ??= btn.textContent;
  btn.textContent = btn.dataset.text + (picks.length ? ' (' + picks.length + ')' : '');
  for (const row of rows) row.setAttribute('aria-pressed', picks.includes(row.dataset.id));
  $('#accept-picks').disabled = picks.length < (['space', 'combine'].includes(purpose) ? 2 : 1);
  $('[data-act="all"]').textContent = rows.length === picks.length ? 'Clear all' : 'Select all';
}
function spaceName() {
  const existing = state.spaces[editingSpace];
  const names = new Set(Object.values(state.spaces).map((space) => space.name));
  let number = 1;
  while (names.has('Space ' + number)) number++;
  nameSheet(
    'Name your space',
    existing?.name ?? 'Space ' + number,
    'save-space',
    existing ? 'Save changes' : 'Save space',
    `<div class="backdrop-choice" role="group" aria-label="Preview backdrop">
      Preview backdrop
      ${buttons(
        [
          ['indoor', icon('spaces', 17) + ' Indoor'],
          ['outdoor', icon('tree', 17) + ' Outdoor'],
        ],
        existing?.backdrop ?? 'indoor',
        'backdrop',
      )}
    </div>`,
  );
}
function enteredName() {
  const value = $('.name').value.trim();
  if (!value) {
    $('.name').value = '';
    $('.name').reportValidity();
  }
  return value;
}
function afterStructureChange(value) {
  // Membership can change while music is playing. Restore the same physical
  // outputs on the new displays wherever possible.
  const active = ids().filter((id) => state.displays[id].ports.some((p) => priorMusic.includes(p)));
  if (!active.length) player.pause();
  musicTarget = active.length ? selection(active) : value;
  display = chosen(value)[0];
  state.home = Array.isArray(value) ? display : value;
  persist();
  choose(value);
  go('setup');
}
let priorMusic = [];
function rememberMusic() {
  priorMusic = ports(musicTarget);
}
function changeSpace(id) {
  pickingMusic = false;
  selectMany('space', id ? chosen(id) : [], id);
}
function editSpace(id) {
  modal(
    label(id),
    `<p class="note">${summary(id)}</p>
    <button class="wide primary" data-act="open-space" data-id="${id}">Control space</button>
    <button class="wide" data-act="arrange" data-id="${id}">${icon('spaces', 18)} Arrange in 3D</button>
    <button class="wide" data-act="members" data-id="${id}">Edit space</button>
    <button class="wide" data-act="remove-space" data-id="${id}">Remove space</button>`,
  );
}
function confirmChange(title, note, action, id, text) {
  modal(
    title,
    `<p class="note">${note}</p><div class="pair actions"><button data-act="close">Cancel</button>
      <button class="primary" data-act="${action}" data-id="${id}">${text}</button></div>`,
  );
}
const organization = {
  targets() {
    picker();
  },
  routes() {
    picker(true);
  },
  pick(id) {
    choose(id, pickingMusic);
  },
  multi() {
    selectMany(pickingMusic ? 'music' : 'control', chosen(pickingMusic ? musicTarget : target));
  },
  tick(id) {
    picks = picks.includes(id) ? picks.filter((p) => p !== id) : [...picks, id];
    checkPicks();
  },
  all() {
    const list = Array.from(sheet.querySelectorAll('[data-act="tick"]'), (b) => b.dataset.id);
    picks = list.length === picks.length ? [] : list;
    checkPicks();
  },
  'use-picks'() {
    if (purpose === 'add') {
      const added = addFixtures(state, picks.map(Number), defaultsForLight());
      persist();
      if (page === 'setup') {
        sheet.close();
        refresh();
        notify(added.length === 1 ? 'Light added' : added.length + ' lights added');
      } else choose(selection(added), pickingMusic);
    } else if (purpose === 'combine') {
      nameSheet('Name this display', '', 'confirm-combine', 'Combine');
      sheet
        .querySelector('form')
        .insertAdjacentHTML(
          'beforebegin',
          '<p class="note caution">This replaces ' +
            picks.map(label).join(', ') +
            ' in all spaces. Spaces left with one display will be removed.</p>',
        );
    } else if (purpose === 'space') spaceName();
    else choose(selection(picks), purpose === 'music');
  },
  remember() {
    pickingMusic = page === 'music';
    picks = [...chosen(pickingMusic ? musicTarget : target)];
    editingSpace = null;
    spaceName();
  },
  backdrop(id) {
    for (const button of sheet.querySelectorAll('[data-act="backdrop"]'))
      button.setAttribute('aria-pressed', button.dataset.id === id);
  },
  'save-space'() {
    const name = enteredName();
    if (!name) return;
    const backdrop = sheet.querySelector('[data-act="backdrop"][aria-pressed="true"]').dataset.id;
    const spaceId = saveSpace(state, picks, name, editingSpace ?? undefined, backdrop);
    persist();
    if (page === 'setup') {
      sheet.close();
      refresh();
    } else choose(spaceId, pickingMusic);
    notify('Space saved');
  },
  'new-space'() {
    changeSpace();
  },
  members: changeSpace,
  'manage-space': editSpace,
  'open-space'(id) {
    choose(id);
    go('control');
  },
  'remove-space'(id) {
    confirmChange(
      'Remove space?',
      'Your displays and their settings will stay available.',
      'confirm-remove',
      id,
      'Remove',
    );
  },
  'confirm-remove'(id) {
    if (target === id) target = chosen(id)[0];
    if (musicTarget === id) musicTarget = [...chosen(id)];
    delete state.spaces[id];
    if (state.home === id) state.home = chosen()[0];
    persist();
    sheet.close();
    refresh();
  },
  add() {
    selectMany('add');
  },
  'quick-add'() {
    addFixtures(state, [7], defaultsForLight());
    persist();
    refresh();
    notify('Reading lamp added');
  },
  combine() {
    selectMany('combine');
  },
  'confirm-combine'() {
    const name = enteredName();
    if (!name) return;
    rememberMusic();
    afterStructureChange(combine(state, picks, name));
    notify('Displays combined');
  },
  split() {
    confirmChange(
      'Separate this display?',
      'Each light will keep its current look and get its own controls.',
      'confirm-split',
      display,
      'Separate',
    );
  },
  'confirm-split'(id) {
    rememberMusic();
    afterStructureChange(selection(separate(state, id)));
    notify('Lights separated');
  },
  remove() {
    confirmChange(
      'Remove from preview?',
      'You can add these lights again. Their lighting settings will reset. Spaces left with one display will be removed.',
      'confirm-away',
      display,
      'Remove',
    );
  },
  'confirm-away'(id) {
    rememberMusic();
    for (const p of ports(id)) delete holds[p];
    scheduleHolds();
    putAway(state, id);
    afterStructureChange(state.home);
  },
  setup() {
    go('setup');
  },
  details(id) {
    display = id;
    go('displays');
  },
  'control-display'() {
    choose(display);
    go('control');
  },
  arrange(id) {
    arranging = state.spaces[id] ? id : null;
    selected = layoutIndices()[0];
    priorLayout = null;
    plan = true;
    go('spaces');
  },
  rename: () => nameSheet('Rename display', state.displays[display].name, 'confirm-rename', 'Rename'),
  'confirm-rename'() {
    const name = enteredName();
    if (!name) return;
    state.displays[display].name = name;
    persist();
    sheet.close();
    refresh();
  },
};
// Temporary changes sit on top of the running effect. Never replace the
// underlying look, its phase, or the set of displays following music.
let holds = state.holds ?? {},
  holdPort,
  editingHold,
  holdTimer;
endHolds(holds, []);
function holdTitle(port) {
  const owner = ids().find((id) => ports(id).includes(port));
  return owner && ports(owner).length === 1 ? label(owner) : esc(fixtures[port]);
}
function quickActions(value) {
  const list = ports(value).filter((p) => !isStrand(p));
  const active = list.filter((p) => holds[p]);
  if (!active.length && ports(value).length === 1 && page !== 'music') return '';
  if (!list.length && !Array.isArray(value)) return '';
  return (
    `<div class="quick-actions">
    ${Array.isArray(value) ? `<button data-act="remember">${icon('spaces', 16)}Save as a space</button>` : ''}
    ${list.length ? `<button data-act="override">${icon('devices', 16)}${active.length ? 'Adjust again' : 'Adjust one light'}</button>` : ''}
    </div>` +
    active
      .map(
        (p) => `<div class="hold-row">
      <button data-act="hold-light" data-id="${p}"><i style="background:${holds[p].color}"></i>
        <span><strong>${holdTitle(p)}</strong><small>${durationLabel(holds[p])}</small></span></button>
      <button class="text" data-act="rejoin" data-id="${p}">Rejoin</button>
    </div>`,
      )
      .join('')
  );
}
function durationLabel(hold) {
  if (hold.duration === 'effect') return 'Until the effect changes';
  if (hold.until)
    return 'Until ' + new Date(hold.until).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  return 'Until you rejoin';
}
function showHold() {
  const h = editingHold;
  const swatches = ['#ffce94', '#fff5df', '#e3ecff', '#ff7061', '#8f80ff', '#37dbbc'];
  modal(
    holdTitle(holdPort),
    `<p class="note">Set this light temporarily while the effect keeps running.</p>
    <div class="swatches hold-colors">${swatches.map((c, i) => `<button class="coin" style="background:${c}" aria-label="${['Warm white', 'Soft white', 'Cool white', 'Coral', 'Violet', 'Mint'][i]}" data-act="hold-color" data-id="${c}" aria-pressed="${h.color === c}">${h.color === c ? icon('check', 18) : ''}</button>`).join('')}</div>
    ${slider('hold-level', 'Brightness', h.brightness, 0, 100, '%', 'sun')}
    ${section('Rejoin the effect')}
    <div class="pairs">${[
      ['effect', 'On effect change'],
      ['15', 'In 15 minutes'],
      ['60', 'In one hour'],
      ['manual', 'Manually'],
    ]
      .map(
        ([k, v]) => `<button data-act="duration" data-id="${k}" aria-pressed="${h.duration === k}">${v}</button>`,
      )
      .join('')}</div>
    <button class="wide primary" data-act="hold-apply">Apply to this light</button>
    ${holds[holdPort] ? `<button class="wide" data-act="rejoin" data-id="${holdPort}">Rejoin now</button>` : ''}`,
  );
}
function scheduleHolds() {
  clearTimeout(holdTimer);
  state.holds = Object.fromEntries(Object.entries(holds).filter(([, h]) => h.duration !== 'effect'));
  persist();
  const expiry = Math.min(...Object.values(holds).map((h) => h.until || Infinity));
  if (Number.isFinite(expiry))
    holdTimer = setTimeout(
      () => {
        endHolds(holds, []);
        scheduleHolds();
        refresh();
      },
      Math.max(0, expiry - Date.now()),
    );
}
function pickOverride(list) {
  if (list.length === 1) return overrideActions['hold-light'](list[0]);
  modal(
    'Adjust one light',
    list
      .map((p) =>
        option(
          'hold-light',
          p,
          'devices',
          holdTitle(p),
          holds[p] ? durationLabel(holds[p]) : 'Following the display',
          !!holds[p],
        ),
      )
      .join(''),
  );
}
const overrideActions = {
  override() {
    pickOverride(ports(activeTarget()).filter((p) => !isStrand(p)));
  },
  'hold-light'(port) {
    holdPort = Number(port);
    editingHold = copy(holds[holdPort] ?? { brightness: 85, color: '#ffce94', duration: 'effect' });
    showHold();
  },
  'hold-color'(c) {
    editingHold.color = c;
    showHold();
  },
  duration(id) {
    editingHold.duration = id;
    showHold();
  },
  'hold-apply'() {
    const minutes = Number(editingHold.duration);
    holds[holdPort] = { ...editingHold, until: minutes ? Date.now() + minutes * 60000 : null };
    const owner = light(ids().find((id) => ports(id).includes(holdPort)));
    owner.on = true;
    owner.brightness ||= 82;
    scheduleHolds();
    sheet.close();
    refresh();
  },
  rejoin(id) {
    delete holds[id];
    scheduleHolds();
    sheet.close();
    refresh();
    notify('Light rejoined');
  },
};
function refresh() {
  seeking = false;
  main.innerHTML = { control, music, spaces: spatialLayout, displays, designer, setup, devices: equipment }[
    page
  ]();
  $('.viewer')?.append(canvas);
  canvas.setAttribute('aria-label', 'Lighting preview');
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
  $('#toast').classList.remove('visible');
  if (sheet.open) sheet.close();
  expanded = false;
  document.body.classList.remove('fullscreen');
  let key = location.hash.slice(1);
  if (key === 'create') key = 'designer';
  page = Object.hasOwn(pages, key) || secondary.includes(key) ? key : 'control';
  if (arranging && !state.spaces[arranging]) arranging = null;
  if (page === 'spaces' && !layoutIndices().includes(selected)) selected = layoutIndices()[0];
  if (page !== 'spaces') priorLayout = null;
  if (page === 'designer') draft = designFromTarget();
  scene.view = defaults();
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
      fact('Space', 'Illustrative layout') +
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
    Object.assign(light(k), copy(changes));
    if (light(k).on && !light(k).brightness) light(k).brightness = 82;
  }
  persist();
  dirty = true;
}
function setLook(look) {
  endHolds(holds, ports(target));
  routeLook(look);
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

function nameSheet(title, value, action, button, options = '') {
  modal(
    title,
    '<form><input class="name" value="' +
      esc(value) +
      '" aria-label="Name" maxlength="24" required>' +
      options +
      '<button type="submit" class="primary wide" data-act="' +
      action +
      '">' +
      button +
      '</button></form>',
  );
  $('.name').select();
}
function identify(index) {
  highlight = Number(index);
  dirty = true;
  clearTimeout(identTimer);
  identTimer = setTimeout(() => {
    highlight = null;
    dirty = true;
  }, 3000);
  notify('Highlighted in the preview');
}
function usePositions(v) {
  layoutChange();
  for (const p of layoutIndices()) if (p) state.layout.hue[p - 1] = copy(v[p - 1]);
  selected = layoutIndices().find((p) => p > 0) ?? 0;
  updatedPlacement();
  window.scrollTo(0, 0);
  notify(v === example ? 'Example positions loaded' : 'Bridge positions loaded');
}
const actions = {
  ...musicActions,
  ...organization,
  ...overrideActions,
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
      '<p class="note">Return to just the tree and clear saved looks, spaces and placements on this browser.</p>' +
        '<div class="pair actions"><button data-act="close">Cancel</button><button class="primary" data-act="clear">Reset</button></div>',
    );
  },
  clear() {
    clearTimeout(toastTimer);
    $('#toast').classList.remove('visible');
    player.select('sendspin');
    player.volume(false);
    holds = {};
    clearTimeout(holdTimer);
    arranging = null;
    loadingFile = false;
    state = fresh();
    priorLayout = null;
    selected = 0;
    display = 'tree';
    target = musicTarget = state.home;
    panel = 'effects';
    plan = false;
    paletteIndex = 0;
    for (const key of Object.keys(times)) delete times[key];
    artCache.clear();
    persist();
    go('control');
  },
  power() {
    const on = !chosen().some((k) => light(k).on);
    for (const k of chosen()) {
      light(k).on = on;
      if (on && !light(k).brightness) light(k).brightness = 82;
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
      layoutIndices()
        .map((i) => {
          const pos = i ? state.layout.hue[i - 1] : state.layout.tree;
          return option(
            'fixture',
            i,
            i ? 'devices' : 'tree',
            lampName(i),
            pos.map((n) => n.toFixed(2)).join(' · ') + ' m',
            selected === i,
          );
        })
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
    scene.view = defaults();
    dirty = true;
  },
  expand: toggleFull,
  hardware: () => go('devices'),
  device: identify,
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
    go(draft.look.response && draft.look.response !== 'off' ? 'music' : 'control');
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
    notify(look.response && look.response !== 'off' ? 'Saved to My look in Music' : 'Look saved in this browser');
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
  if (input.id === 'seek') {
    seeking = true;
    input.style.setProperty('--played', (100 * input.value) / player.duration + '%');
    $('#elapsed').textContent = clock(input.valueAsNumber);
    return;
  }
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
      bar.querySelector('span').lastChild.textContent = 'Brightness';
      setLight({ brightness: value, on: value > 0 });
      $('.power').setAttribute('aria-pressed', String(value > 0));
      if ($('.now')) $('.now').outerHTML = nowPlaying();
    } else if (id === 'hold-level') editingHold.brightness = value;
    else if (id === 'speed') draft.speed = value;
    else if (['sensitivity', 'smoothing', 'offset'].includes(id)) {
      state.music[id] = value;
      persist();
    } else {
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
  if (input.id === 'seek') {
    seeking = false;
    audioAction(() => player.seek(input.valueAsNumber));
  }
  if (input.dataset.id === 'offset') player.align(state.music.offset);
  if (input.dataset.id === 'solid') refresh();
  if (input === adjusting) {
    adjusting = null;
    const tip = $('.tip');
    if (tip) tip.remove();
  }
});

function near(x, y, candidates) {
  let found = -1,
    distance = 23;
  scene.handles.forEach(([u, v], i) => {
    if (!candidates.includes(i)) return;
    const d = Math.hypot(u - x, v - y);
    if (d < distance || (d === distance && i === selected)) {
      found = i;
      distance = d;
    }
  });
  return found;
}
let tapped = -1;
canvas.onpointerdown = (e) => {
  tapped = -1;
  if (!e.isPrimary || e.button !== 0 || !scene.handles) return;
  const x = e.offsetX,
    y = e.offsetY,
    hit = near(x, y, page === 'spaces' ? layoutIndices() : tappableLights());
  drag = { id: e.pointerId, x, y, hit, ...scene.view, plan: page === 'spaces' && plan, moved: false };
  if (drag.plan && hit >= 0) {
    selected = hit;
    drag.origin = scene.handles[hit];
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
    const [x, y] = scene.cam.ground(drag.origin[0] + dx, drag.origin[1] + dy, lamp()[2]);
    lamp()[0] = x;
    lamp()[1] = y;
  } else {
    const yaw = drag.yaw - dx * 0.008;
    scene.view.yaw = page === 'displays' ? yaw : clamp(yaw, 0.06, 1.49);
    scene.view.pitch = clamp(drag.pitch + dy * 0.007, 0.13, 1.28);
  }
  drag.moved = true;
  dirty = true;
};
// Open the sheet on click, after the browser has finished dispatching the tap.
// Opening on pointer release can send the same tap to the new backdrop.
canvas.onpointerup = (e) => {
  if (drag?.id === e.pointerId && !drag.moved && page !== 'spaces') tapped = drag.hit;
};
canvas.onclick = () => {
  if (tapped < 1) return;
  const [x, y] = scene.handles[tapped];
  const overlap = tappableLights().filter(
    (p) => Math.hypot(scene.handles[p][0] - x, scene.handles[p][1] - y) < 6,
  );
  pickOverride(overlap);
  tapped = -1;
};
canvas.onlostpointercapture = (e) => {
  if (!drag || drag.id !== e.pointerId) return;
  if (page === 'spaces' && drag.hit >= 0 && (!drag.moved || drag.plan)) {
    selected = drag.hit;
    updatedPlacement();
  }
  drag = null;
};

let last = 0,
  lastMusic = [];
function frame(now) {
  requestAnimationFrame(frame);
  if (document.hidden || (!dirty && now - last < 32)) return;
  const dt = Math.min(0.08, (now - last) / 1000);
  last = now;
  const audio = player.playing ? player.read(state.music) : null;
  if (audio && page === 'music') updatePlayer(audio);
  const musicPorts = audio ? ports(musicTarget) : [];
  const released = [
    ...lastMusic.filter((p) => !musicPorts.includes(p)),
    ...musicPorts.filter((p) => !lastMusic.includes(p)),
  ];
  lastMusic = musicPorts;
  if (released.some((p) => holds[p]?.duration === 'effect')) {
    endHolds(holds, released);
    refresh();
  }
  const visible = activeTarget();
  const space = state.spaces[visible];
  const visibleIds = chosen(visible);
  const active = ports(visible);
  const scope =
    page === 'spaces' || page === 'devices' || space
      ? 'space'
      : isTree(active)
        ? 'tree'
        : active.length === 1
          ? 'lamp'
          : 'space';
  let animate = false;
  const samples = {};
  for (const k of ids()) {
    const audition = page === 'designer' && chosen().includes(k);
    const d = audition ? draft : light(k);
    const brightness = audition ? Math.max(0.7, d.brightness / 100) : d.on ? d.brightness / 100 : 0;
    times[k] ??= 0;
    if (!state.still && brightness && (audition || !d.paused) && d.look.motion !== 'Solid') {
      times[k] += dt * (0.12 + d.speed * 0.017) * (d.reverse ? -1 : 1);
      if (visibleIds.includes(k)) animate = true;
    }
    if (!visibleIds.includes(k)) continue;
    const responsive = audition ? d.look.response && d.look.response !== 'off' : followsMusic(k);
    const mode = audition ? 'look' : state.music.mode;
    let render;
    if (audio && responsive && brightness && !state.still && !(mode === 'look' && d.look.response === 'off')) {
      const album = mode !== 'look' && player.source === 'sendspin' && state.music.album;
      const palette = album ? looks.find((l) => l.id === player.track.art) : d.look;
      render = musicSampler(mode, palette, times[k], brightness, audio);
      animate = true;
    } else render = sampler(d.look, times[k], brightness);
    for (const p of ports(k)) {
      const hold = holds[p];
      samples[p] = hold && d.on ? sampler(colorLook(hold.color), 0, hold.brightness / 100) : render;
    }
  }
  if (!dirty && !animate) return;
  scene.render({
    scope,
    outdoor: space?.backdrop === 'outdoor',
    plan: page === 'spaces' && plan,
    layout: state.layout,
    selection: selected,
    markers: page === 'spaces',
    highlight,
    samples,
    active,
  });
  dirty = false;
}
new ResizeObserver(() => {
  dirty = true;
}).observe(canvas);
document.addEventListener('visibilitychange', () => {
  if (document.hidden && player.playing) {
    player.pause();
    refresh();
  }
});
window.addEventListener('hashchange', navigate);
navigate();
scheduleHolds();
requestAnimationFrame(frame);
