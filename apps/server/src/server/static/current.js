'use strict';

(() => {
  const get = id => document.getElementById(id);
  const state = createCurrentState();
  const showStage = createCurrentStage(get('map'), get('reset'), get('evidence'));
  const picker = get('picker');
  const requested = () => new URL(location.href).searchParams.get('target');
  let selected = requested(), previous = history.state?.from, stop;
  const numberOf = (n, noun) => n + ' ' + noun + (n === 1 ? '' : 's');
  const joined = (...values) => values.filter(Boolean).join(' · ');
  const element = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };

  function select(id, from = null) {
    picker.close();
    if (id === selected) return;
    const url = new URL(location.href);
    url.searchParams.set('target', id);
    history.pushState({from}, '', url);
    selected = id;
    previous = from;
    render();
    get('choose').focus({preventScroll: true});
    window.scrollTo(0, 0);
  }

  function row(name, detail, end, id, cls = '') {
    const entry = element(id ? 'button' : 'div', '', 'row ' + cls);
    if (id) entry.dataset.target = id;
    const labels = element('span');
    labels.append(element('strong', name), element('small', detail));
    entry.append(labels, element('span', end));
    return entry;
  }

  // Avoid losing focus, disclosure state or scroll position on a live update.
  function update(container, contents) {
    const focus = container.contains(document.activeElement) ? document.activeElement : null;
    const open = container.querySelector('details')?.open;
    const details = contents.querySelector('details');
    if (details) details.open = open || details.open;
    if (container.isEqualNode(contents)) return;
    container.replaceChildren(...contents.childNodes);
    if (focus) {
      const same = [...container.querySelectorAll('button,summary')].find(b =>
        b.tagName === focus.tagName && b.dataset.target === focus.dataset.target);
      same?.focus({preventScroll: true});
    }
  }

  function list(container) {
    const contents = container.cloneNode();
    function group(label, ids, more = false) {
      if (!ids.length) return;
      const section = element(more ? 'details' : 'section');
      section.append(element(more ? 'summary' : 'h2', label, 'eyebrow'));
      if (more) section.open = ids.includes(selected);
      for (const id of ids) {
        const v = state.describe(id);
        const entry = row(v.name, joined(v.title, v.problem ||
          (v.owner?.startsWith('space:') && v.owner !== id ? 'Space' : v.driver)), '', id, 'target');
        if (id === selected) entry.setAttribute('aria-current', 'true');
        entry.lastChild.className = 'dot ' + tone(v);
        section.append(entry);
      }
      contents.append(section);
    }
    group('Displays', state.primary);
    group('Spaces', state.spaces);
    group('Other displays & devices', state.secondary, true);
    update(container, contents);
  }

  function tone(v) {
    if (!state.connected || v.title === 'Off') return 'dim';
    if (v.mixed || v.problem || v.title === 'External frames') return 'amber';
    return v.driver ? 'pink' : 'mint';
  }

  function ownership(view) {
    const owners = get('owners').cloneNode();
    const ids = new Set(view.members.map(m => m.owner).filter(id => id && id !== view.id));
    for (const id of ids) {
      const v = state.describe(id);
      if (!v) {
        owners.append(row('Other playback', 'The controlling target is unavailable.', ''));
        continue;
      }
      const other = v.members.filter(m => !view.members.some(member => member.id === m.id));
      const scope = v.actual ? 'Running on ' + v.actual.join(', ') :
        other.length ? 'Also includes ' + other.map(m => m.row?.name || m.id).join(', ') :
        joined(v.title, v.driver);
      owners.append(row(v.name, scope, (v.space ? 'View Space' : 'View') + ' ›', id, 'owner'));
    }
    update(get('owners'), owners);
    const paused = get('interruptions');
    paused.replaceChildren();
    for (const run of view.interrupted) {
      const name = state.describe(run.owner_target_id)?.name;
      paused.append(row(currentEffect(run.effect), name || 'Previous program',
        run.phase === 'partial' ? 'Partly interrupted' : 'Interrupted'));
    }
  }

  function details(v) {
    const rows = get('members').cloneNode();
    for (const m of v.members) {
      const level = m.row?.brightness;
      const detail = joined(m.title, m.driver, m.problem);
      const link = m.id === v.id || !m.row ? null : m.id;
      rows.append(row(m.row?.name || m.id, detail, (level == null ? '—' : level + '%') +
        (link ? '  ›' : ''), link, 'member'));
    }
    update(get('members'), rows);

    const settings = get('settings');
    settings.replaceChildren();
    function field(label, value) {
      if (value != null && value !== '') settings.append(element('dt', label), element('dd', String(value)));
    }
    const first = v.members[0];
    const levels = new Set(v.members.map(m => m.row?.brightness));
    const level = first?.row?.brightness;
    field('Brightness', levels.size > 1 ? 'Mixed' : level == null ? '—' : level + '%');
    if (!v.mixed && first && !first.off && v.title !== 'External frames') {
      const metric = first.source?.speed_mps ?? v.playback?.speed_mps;
      const style = v.playback?.style || (!v.space && v.owner === v.id ? v.target : null);
      if (metric != null) field('Speed', metric + ' m/s');
      else if (style?.speed != null && first.source?.effect_id) field('Speed', style.speed + '%');
      if (first.source?.effect_id) field('Palette', style?.palette);
      if (v.playback?.inputs?.audio) field('Audio input', v.playback.inputs.audio);
    }
    if (v.problem) field('Status', v.problem);
    if (v.actual) field('Running on', v.actual.join(', '));
    const access = get('access');
    const actions = {stop: 'Stop', edit: 'Edit effect', take_control: 'Take control'};
    access.textContent = v.actions.length ? 'Engine permissions · ' +
      v.actions.map(action => actions[action]).join(' · ') : '';
    access.hidden = !access.textContent;
  }

  function render(refresh = false) {
    const online = state.connected;
    if (online && selected === null && state.defaultId) {
      selected = state.defaultId;
      const url = new URL(location.href);
      url.searchParams.set('target', selected);
      history.replaceState(null, '', url);
    }
    const v = state.describe(selected);
    get('connection').textContent = online ? 'Connected' : 'Reconnecting…';
    document.body.classList.toggle('offline', !online);
    const back = state.describe(previous);
    get('back').hidden = !back;
    if (back) get('back').textContent = '‹ ' + back.name;
    get('kind').hidden = !!back;
    get('kind').textContent = v?.space ? 'Space' : 'Display';
    get('choose').textContent = v?.name || 'Choose lights';
    get('choose').disabled = !state.defaultId;
    list(get('sidebar'));
    if (picker.open) list(get('choices'));
    get('empty').hidden = !!v && online;
    get('stage').hidden = !v || !online;
    get('inspector').hidden = get('outputs').hidden = !v;
    showStage(online && v, state.revision, refresh);
    if (!online) {
      get('empty').textContent = v ? 'Connection lost. Showing the last known output.' : 'Waiting for the engine…';
    } else if (!v) {
      get('empty').textContent = selected !== null ? 'This selection is unavailable. Choose another display or Space.' :
        'No lights configured yet.';
      if (!state.defaultId) {
        const setup = element('a', 'Set up lights');
        setup.href = './home#setup';
        get('empty').append(' ', setup);
      }
    }
    if (!v) { get('scope').textContent = ''; return; }
    const count = v.members.reduce((n, m) => n + (m.row?.capabilities?.pixel_count || 0), 0);
    get('scope').textContent = joined(numberOf(v.members.length, 'output'), count && numberOf(count, 'light'));
    const owner = v.owner !== selected && state.describe(v.owner);
    const source = owner ? (v.driver || 'Playing') + ' in ' + owner.name :
      v.mixed ? 'See individual outputs' : v.driver || (v.title === 'Off' ? 'No active effect' : 'Playing');
    get('effect').textContent = v.title;
    get('source').textContent = source;
    get('source').className = tone(v);
    const cover = get('cover');
    cover.hidden = v.mixed || v.title === 'Off' || v.title === 'External frames';
    if (!cover.hidden && cover.dataset.effect !== v.title) {
      paintCover(cover, v.members[0]?.source?.effect_id?.startsWith('3D: ') ? '3D: ' + v.title : v.title);
      cover.dataset.effect = v.title;
    }
    ownership(v);
    details(v);
  }

  get('choose').onclick = () => { list(get('choices')); picker.showModal(); };
  get('close').onclick = () => picker.close();
  get('back').onclick = () => history.back();
  document.addEventListener('click', event => {
    const target = event.target.closest('button[data-target]');
    if (target) select(target.dataset.target, target.closest('#inspector, #outputs') ? selected : null);
  });
  window.addEventListener('popstate', event => {
    picker.close();
    selected = requested();
    previous = event.state?.from;
    render();
  });
  document.addEventListener('visibilitychange', () => render());
  window.addEventListener('pagehide', () => { stop(); showStage(null); });
  window.addEventListener('pageshow', event => { if (event.persisted) stop = followCurrent(state, render); });
  stop = followCurrent(state, render);
})();
