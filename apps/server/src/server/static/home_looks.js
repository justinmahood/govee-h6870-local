'use strict';

// A shortcut to an engine effect and its exact style, scoped to this browser.
// Designer presets remain on the engine and are always resolved by ID.
function createSavedLooks(studioPath, apply) {
  const get = id => document.getElementById(id);
  const key = studioPath + ':looks';
  let local = [];
  const validColor = c => Array.isArray(c) && c.length === 3 &&
    c.every(n => Number.isInteger(n) && n >= 0 && n <= 255);
  const validLook = row => row && typeof row.name === 'string' && typeof row.effect === 'string' &&
    row.style && typeof row.style === 'object' && typeof row.style.palette === 'string' &&
    Number.isInteger(row.style.speed) && row.style.speed >= 0 && row.style.speed <= 100 &&
    Array.isArray(row.style.custom_colors) && row.style.custom_colors.every(validColor) &&
    (row.speed_mps == null || (typeof row.speed_mps === 'number' && Number.isFinite(row.speed_mps) && row.speed_mps > 0));
  try {
    const data = JSON.parse(localStorage.getItem(key));
    if (Array.isArray(data)) local = data.filter(validLook);
  } catch {}

  function store(rows, notice) {
    try {
      localStorage.setItem(key, JSON.stringify(rows));
      local = rows;
      return true;
    } catch {
      notice.textContent = 'Browser storage unavailable. Your saved looks are unchanged.';
      return false;
    }
  }

  function save(settings) {
    const field = get('lookName'), hint = get('saveHint');
    const name = field.value.trim();
    if (!name) {
      hint.textContent = 'Enter a name for this look.';
      field.focus();
      return;
    }
    if (local.some(row => row.name === name)) {
      hint.textContent = 'That name is already saved. Choose another name.';
      return;
    }
    if (store([{ name, ...structuredClone(settings) }, ...local], hint)) {
      field.value = '';
      hint.textContent = document.body.dataset.workspace ? 'Saved ' + name + ' in Library on this browser.' :
        'Saved ' + name + ' in Control → Saved on this browser.';
    }
  }

  function show(catalog) {
    const list = get('savedLooks');
    const presets = (catalog.stream_presets || []).map(p => ({ name: p.name, effect: p.id }));
    const available = new Set([...catalog.preview_effects, ...presets.map(p => p.effect)]);
    list.replaceChildren();
    const notice = document.createElement('p');
    notice.setAttribute('role', 'status');
    list.append(notice);
    if (!local.length && !presets.length) {
      notice.textContent = 'Save an effect with your favorite colors and speed.';
      const link = document.createElement('a');
      link.href = '#create';
      link.className = 'combine';
      link.textContent = 'Create a look';
      if (!document.body.dataset.workspace) list.append(link);
    }
    for (const look of [...local, ...presets]) {
      const row = document.createElement('div');
      const button = document.createElement('button');
      button.textContent = look.name;
      button.disabled = !available.has(look.effect);
      const type = document.createElement('small');
      type.textContent = button.disabled ? 'Effect unavailable' : look.style ? 'On this browser' : 'Designer preset';
      button.append(type);
      button.onclick = () => apply(structuredClone(look));
      row.append(button);
      if (look.style) {
        const remove = document.createElement('button');
        remove.textContent = 'Remove';
        remove.onclick = () => {
          if (window.confirm('Remove “' + look.name + '” from this browser?') &&
              store(local.filter(r => r !== look), notice)) show(catalog);
        };
        row.append(remove);
      }
      list.append(row);
    }
  }
  return { save, show };
}
