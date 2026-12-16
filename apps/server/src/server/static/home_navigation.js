'use strict';

// Control, Music and Create share one selection. Opening a layout in Setup
// never changes the destination of playback or the selected display.
function createHomeNavigation({ changePage, select, configure }) {
  const get = id => document.getElementById(id);
  const tabs = [...document.querySelectorAll('nav a')];
  const picker = get('chooseDialog');
  let page, choices, devices, current;

  function navigate() {
    const tab = tabs.find(a => a.hash === location.hash) || tabs[0];
    const next = tab.hash.slice(1);
    if (page === next) return;
    page = next;
    for (const a of tabs) {
      if (a === tab) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    }
    document.body.dataset.page = page;
    get('player').hidden = page === 'setup';
    get('setupView').hidden = page !== 'setup';
    get('pageTitle').hidden = page === 'control';
    get('pageTitle').textContent = tab.textContent;
    if (choices && page === 'setup') showSetup();
    changePage(page);
    window.scrollTo(0, 0);
  }
  for (const link of document.querySelectorAll('a[href^="#"]')) {
    link.addEventListener('click', event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (link.hash !== location.hash) history.pushState(null, '', link.hash);
      navigate();
    });
  }
  window.addEventListener('hashchange', navigate);
  get('closeChoose').onclick = get('chooseSetup').onclick = () => picker.close();

  function itemDescription(item) {
    if (item.space) return item.ids.map(id => choices.get(id)?.name || 'Missing display').join(' · ');
    const n = item.count;
    return n ? n + (n === 1 ? ' light' : ' lights') : 'Display';
  }

  const icon = {
    space: 'M12 2 2.8 7v10L12 22l9.2-5V7L12 2ZM3 7l9 5 9-5m-9 5v10',
    display: 'm12 2 10 5-10 5L2 7l10-5ZM2 12l10 5 10-5M2 17l10 5 10-5',
    lamp: 'M7 3h10l4 10H3zM12 13v8m-4 0h8m-3-8v3',
    tree: 'M12 2 5 11h3l-5 7h18l-5-7h3L12 2Zm0 16v4',
  };
  function row(item, setup) {
    const device = item.source === 'device' && devices.find(d => d.id === item.device_ids[0]);
    const area = device?.layout_revision;
    const kind = item.space ? 'space' : area ? 'lamp' : item.assembly?.arrangement === 'interleaved' ? 'tree' : 'display';
    const edit = setup && !area && !item.space && !item.assembly;
    const button = document.createElement(edit ? 'a' : 'button');
    button.className = 'item';
    button.dataset.key = item.key;
    const glyph = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    glyph.setAttribute('viewBox', '0 0 24 24');
    glyph.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(glyph.namespaceURI, 'path');
    path.setAttribute('d', icon[kind]);
    glyph.append(path);
    const text = document.createElement('span');
    text.textContent = item.name;
    const description = document.createElement('small');
    description.textContent = itemDescription(item);
    text.append(description);
    button.append(glyph, text);
    if (!setup) {
      button.setAttribute('aria-pressed', String(item.key === current));
      button.onclick = () => {
        picker.close();
        if (item.key !== current) select(item);
      };
    } else {
      if (edit) {
        const target = device?.id || (item.source === 'assembly' && item.id);
        button.href = target ? './advanced?target=' + encodeURIComponent(target) + '#mapper' :
          './advanced?display=' + encodeURIComponent(item.id) + '#displays';
      } else {
        button.onclick = () => configure(item);
      }
      const action = document.createElement('b');
      action.textContent = item.space ? 'Scan space' : area ? 'Map lights' :
        item.assembly || item.source === 'saved' ? 'Edit' : 'Map';
      button.append(action);
    }
    return button;
  }

  function showSetup() {
    const displays = get('setupDisplays'), spaces = get('setupSpaces');
    displays.replaceChildren();
    spaces.replaceChildren();
    for (const item of choices.values()) {
      if (item.primary || item.space) (item.space ? spaces : displays).append(row(item, true));
    }
    if (!displays.childElementCount) displays.textContent = 'Add your first light to get started.';
    if (!spaces.childElementCount) spaces.textContent = 'Combine displays to play effects together.';
  }

  get('choose').onclick = () => {
    const list = get('targets');
    list.replaceChildren();
    for (const [label, items, more] of [
      ['Displays', [...choices.values()].filter(d => d.primary)],
      ['Spaces', [...choices.values()].filter(d => d.space)],
      ['More displays', [...choices.values()].filter(d => !d.primary && !d.space), true],
    ]) {
      if (!items.length) continue;
      const group = document.createElement(more ? 'details' : 'section');
      const title = document.createElement(more ? 'summary' : 'h3');
      title.textContent = label;
      const rows = document.createElement('div');
      rows.className = 'items';
      for (const item of items) rows.append(row(item, false));
      if (more) group.open = items.some(d => d.key === current);
      group.append(title, rows);
      list.append(group);
    }
    picker.showModal();
    picker.scrollTop = 0;
  };

  return {
    navigate,
    get page() { return page; },
    update(items, inventory, selected) {
      choices = items;
      devices = inventory;
      current = selected?.key;
      if (page === 'setup') showSetup();
    },
  };
}
