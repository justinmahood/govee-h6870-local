'use strict';

// Keep the control target in the address even when a setup task works on
// another device. Tool-local selection is separate and never retargets Control.
function workspacePath(page, target, focus, action) {
  const params = new URLSearchParams();
  if (target != null) params.set('target', target);
  if (page === 'library' || page === 'maps') params.set('tab', page);
  else if (page !== 'control') params.set('tool', page);
  if (focus) params.set('focus', focus);
  if (action) params.set('action', action);
  return './next' + (params.size ? '?' + params : '');
}

function workspaceNav(container, page, target, navigate) {
  const sections = [['control', 'Control'], ['library', 'Library'], ['maps', 'Maps & devices']];
  const nav = container.querySelector('.workspace-nav') || document.createElement('nav');
  if (!nav.parentElement) {
    nav.className = 'workspace-nav';
    nav.setAttribute('aria-label', 'Wavefront');
    for (const [id, label] of sections) {
      const link = document.createElement('a');
      link.textContent = label;
      link.dataset.page = id;
      if (navigate) link.onclick = event => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        navigate(id);
      };
      nav.append(link);
    }
    container.append(nav);
  }
  for (const link of nav.children) {
    link.href = workspacePath(link.dataset.page, target);
    if (link.dataset.page === page) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
}

function workspaceTools() {
  const params = new URLSearchParams(location.search);
  const page = params.get('tool');
  const tools = {
    designer: ['Designer', 'designer', 'library'],
    scenes: ['Onboard scenes', 'scenes', 'library'],
    mapper: ['Map lights', 'mapper', 'maps'],
    devices: ['Devices & diagnostics', 'mapper', 'maps'],
    displays: ['Display builder', 'displays', 'maps'],
    spaces: ['Arrange Spaces', 'spaces', 'maps'],
    'new-space': ['New Space', 'spaces', 'maps'],
    playback: ['Playback & inputs', 'spaces', 'control'],
    destinations: ['Music Assistant', 'spaces', 'maps'],
    inputs: ['Live inputs', 'control', 'maps'],
    speech: ['Speech', 'control', 'control'],
    stream: ['Stream settings', 'control', 'control'],
  };
  if (!location.pathname.endsWith('/next') || !Object.hasOwn(tools, page)) return null;
  const [title, tab, section] = tools[page];
  const target = params.get('target');
  const focus = params.get('focus') || target;
  const get = id => document.getElementById(id);
  document.body.dataset.tool = page;
  document.title = title + ' · Wavefront';
  const header = document.querySelector('.topbar-inner');
  const bar = document.createElement('div');
  bar.className = 'workspace-bar';
  const name = document.createElement('strong');
  const logo = document.createElement('img');
  logo.src = './static/icon.png';
  logo.alt = '';
  name.append(logo, 'Wavefront');
  bar.append(name, get('wsPill'));
  workspaceNav(bar, section, target);
  header.prepend(bar);
  const label = document.createElement('h1');
  label.textContent = title;
  document.querySelector('.topbar-row').prepend(label);
  if (['mapper', 'devices', 'designer', 'scenes', 'stream', 'inputs', 'speech'].includes(page)) {
    document.querySelector('.topbar-row').append(get('ownerPill'));
  }
  if (page === 'displays') {
    document.querySelector('#tab-displays .display-toolbar .card-sub').textContent =
      'Editing a layout keeps the same selection in Control.';
  }
  const setup = document.querySelector('a[href="./home#setup"]');
  setup.href = workspacePath('maps', target);
  setup.textContent = 'Maps & devices';
  for (const jump of document.querySelectorAll('[data-jump]')) {
    jump.addEventListener('click', event => {
      event.stopImmediatePropagation();
      const local = new URLSearchParams(location.search).get('focus') || focus;
      location.href = workspacePath(jump.dataset.jump, target, local);
    }, true);
  }
  if (page === 'devices' && params.get('action') === 'add') {
    const form = get('driverSetup');
    get('driverDivider').hidden = true;
    form.classList.add('card');
    get('mapGrid').before(form);
  }
  if (page === 'destinations') get('musicDestinations').querySelector('summary').firstChild.textContent = 'Destinations & pairing ';
  if (page === 'stream') {
    const stream = get('streamChips').closest('.card');
    stream.querySelector('h2').textContent = 'Rendering & orientation';
    stream.querySelector('.card-sub').textContent = 'Speed, front direction and frame rate on this display.';
    const palettes = get('paletteChips');
    stream.append(palettes.previousElementSibling, palettes);
  }
  return {page, tab, focus, target};
}
