'use strict';

// Keep palette edits and browsing local. Only Home's explicit action touches a session.
function createEffectLibrary(select, preview) {
  const get = id => document.getElementById(id);
  const library = get('libraryDialog'), palette = get('paletteDialog');
  const search = get('findEffect'), colors = get('customSet');
  const hex = get('swatchHex'), input = get('swatchInput');
  let catalog, mode, effect, settings, draft, index, groups;
  const preset = name => catalog?.stream_presets?.find(p => p.id === name);
  const label = name => preset(name)?.name || (name === catalog.wave_effect ? 'Wave' :
    name.startsWith('preset:') ? 'Designer effect' : name.replace(/^(3D: |Stream: )/, ''));
  const fixed = () => catalog.fixed_color_effects?.includes(effect) || preset(effect)?.fixed_palette;
  const toHex = rgb => '#' + rgb.map(c => c.toString(16).padStart(2, '0')).join('');
  const selectedColors = () => settings.custom_colors.length ? settings.custom_colors : catalog.palettes[settings.palette];
  const make = (tag, text = '', cls = '') => {
    const node = document.createElement(tag);
    node.textContent = text;
    node.className = cls;
    return node;
  };
  function swatches(node, values) {
    node.className = 'swatches' + (values?.length ? '' : ' spectrum');
    node.replaceChildren(...(values || []).map(value => {
      const band = make('span');
      band.style.backgroundColor = toHex(value);
      return band;
    }));
  }

  function update() {
    const music = mode === 'music';
    get('syncBeatNote').hidden = mode !== 'effects' || effect !== 'Stream: Sync Beat';
    const button = get('palette');
    const count = groups.reduce((n, [, names]) => n + names.length, 0);
    get('browse').textContent = (music ? 'Visualizers' : 'All effects') + ' · ' + count;
    button.disabled = !!fixed();
    button.hidden = !catalog.palettes;
    if (button.hidden) return;
    const name = fixed() ? 'Fixed colors' : settings.custom_colors.length ? 'Custom' :
      music && !catalog.preview_effects.includes(effect) && !preset(effect) &&
        settings.palette === 'Default' ? 'Album art' : settings.palette;
    button.setAttribute('aria-label', 'Palette · ' + name);
    get('paletteName').textContent = name;
    swatches(button.firstElementChild, selectedColors());
    button.firstElementChild.hidden = button.disabled;
  }

  function showResults() {
    const matches = search.value.trim().toLowerCase();
    const list = get('collections');
    list.replaceChildren();
    for (const [title, names] of groups) {
      const filtered = names.filter(name => (label(name) + ' ' + title).toLowerCase().includes(matches));
      if (!filtered.length) continue;
      const grid = make('div', '', 'effect-grid');
      list.append(make('h3', title), grid);
      for (const name of filtered) {
        const item = make('button', label(name), 'effect-option');
        item.value = name;
        item.setAttribute('aria-pressed', String(name === effect));
        item.onclick = () => {
          library.close();
          select(name);
        };
        const icon = make('canvas', '', 'effect-icon');
        icon.setAttribute('aria-hidden', 'true');
        paintCover(icon, name === catalog.wave_effect ? 'Wave' : name, true);
        item.prepend(icon);
        grid.append(item);
      }
    }
    if (!list.childElementCount) list.append(make('p', 'No matches. Try another name.'));
  }
  get('browse').onclick = () => {
    get('libraryTitle').textContent = mode === 'music' ? 'Visualizers' : 'Effects';
    search.value = '';
    showResults();
    library.showModal();
    library.scrollTop = 0;
  };
  search.oninput = showResults;
  for (const dialog of [library, palette]) {
    dialog.querySelector('.close').onclick = () => dialog.close();
  }

  function commit(name, custom = []) {
    settings.palette = name;
    settings.custom_colors = custom;
    palette.close();
    update();
    preview();
  }
  function drawDraft() {
    colors.replaceChildren();
    draft.forEach((value, i) => {
      const swatch = make('button');
      swatch.style.background = value;
      swatch.setAttribute('aria-label', 'Color ' + (i + 1) + ' · ' + value);
      swatch.setAttribute('aria-pressed', String(i === index));
      swatch.onclick = () => {
        index = i;
        drawDraft();
        colors.children[index].focus();
      };
      colors.append(swatch);
    });
    if (draft.length < catalog.max_custom_colors) {
      const add = make('button', '+');
      add.setAttribute('aria-label', 'Add a color');
      add.onclick = () => {
        index = draft.push('#ffffff') - 1;
        drawDraft();
        input.focus();
      };
      colors.append(add);
    }
    get('colorEdit').hidden = !draft.length;
    get('useColors').disabled = !draft.length;
    if (!draft.length) return;
    input.value = hex.value = draft[index];
    get('moveLeft').disabled = index === 0;
    get('moveRight').disabled = index === draft.length - 1;
  }
  function edit(value) {
    draft[index] = value;
    colors.children[index].style.background = value;
    colors.children[index].setAttribute('aria-label', 'Color ' + (index + 1) + ' · ' + value);
  }
  input.oninput = () => {
    edit(input.value);
    hex.value = input.value;
    get('useColors').disabled = false;
  };
  hex.oninput = () => {
    const valid = /^#?[a-f0-9]{6}$/i.test(hex.value);
    get('useColors').disabled = !valid;
    if (!valid) return;
    input.value = '#' + hex.value.replace('#', '');
    edit(input.value);
  };
  function shift(by) {
    draft.splice(index + by, 0, draft.splice(index, 1)[0]);
    index += by;
    drawDraft();
  }
  get('moveLeft').onclick = () => shift(-1);
  get('moveRight').onclick = () => shift(1);
  get('removeColor').onclick = () => {
    draft.splice(index, 1);
    index = Math.max(0, index - 1);
    drawDraft();
  };
  get('copyPalette').onclick = () => {
    draft = selectedColors().map(toHex);
    index = 0;
    drawDraft();
  };
  get('useColors').onclick = () => commit('Default', draft.map(value =>
    value.slice(1).match(/../g).map(c => parseInt(c, 16))));
  get('palette').onclick = () => {
    const list = get('paletteList');
    list.replaceChildren();
    for (const [name, values] of Object.entries(catalog.palettes)) {
      const item = make('button', mode === 'music' && name === 'Default' ? 'Album art' : name);
      item.setAttribute('aria-pressed', String(name === settings.palette && !settings.custom_colors.length));
      item.value = name;
      const bands = make('span');
      swatches(bands, values);
      item.prepend(bands);
      item.onclick = () => commit(name);
      list.append(item);
    }
    get('copyPalette').disabled = !selectedColors()?.length;
    draft = settings.custom_colors.length ? settings.custom_colors.map(toHex) : ['#34edcf', '#794cff', '#ff4a97'];
    index = 0;
    drawDraft();
    palette.showModal();
    palette.scrollTop = 0;
  };

  return {
    label,
    configure(data, next, style) {
      catalog = data;
      mode = next;
      settings = { speed: 50, palette: 'Default', custom_colors: [], ...style };
      get('effectTools').hidden = mode === 'color';
      const names = catalog.preview_effects;
      groups = mode === 'music' ? [['Music', catalog.music_effects]] : [
        ['Designer', (catalog.stream_presets || []).map(p => p.id)],
        ['Spatial', names.filter(name => !name.startsWith('Stream:'))],
        ['Along the strand', names.filter(name => name.startsWith('Stream:') && name !== 'Stream: Sync Beat')],
        ['Timing test', names.filter(name => name === 'Stream: Sync Beat')],
      ];
    },
    setEffect(name) { effect = name; update(); },
    get style() { return settings; },
    set speed(value) { settings.speed = value; },
  };
}
