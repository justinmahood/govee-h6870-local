(() => {
  'use strict';

  const $ = id => document.getElementById(id);

  // ---------- Application State ----------
  let devices = [];
  let groups = [];
  let allScenes = [];
  let streamEffects = [];
  let musicVisualizers = [];
  let customPresetNames = new Set();
  let sendspinState = {};
  let cachedPairingToken = '';
  let pairingTokenLoading = false;
  let wledState = {};
  let engineInfo = { version: '', ddp_port: 4048, artnet_port: 6454 };
  let palettes = [];
  // A faster /info reply can render an empty picker before the first
  // inventory snapshot. Resolve the requested target only against that snapshot.
  let selectedId = new URLSearchParams(location.search).get('target');
  let inventoryReady = false;
  let wsConnected = false;
  let yawDragging = false;
  let yawTimer = null;
  let yawPending = null;
  let yawTargetBase = '';
  let talkMood = 'cheerful';
  let talkBusy = false;
  let talkMoodEdited = false;
  let talkChimeEdited = false;
  let speechOptionsRequest = 0;
  let speechOptions = { available: false, tts_entities: [], media_players: [], moods: ['cheerful', 'santa', 'mischievous', 'surprised', 'sleepy'], prefs: {} };
  let liveMapper = null;

  // Curated palette RGB previews matching govee_h6870/scenes/catalog.py
  const PALETTE_SWATCHES = {
    'Default': null,
    'Christmas Classic': ['#ff100a', '#0adc23', '#ffaf19', '#ffebbe'],
    'Candy Cane': ['#ff0a0a', '#ffebd2'],
    'Warm Starlight': ['#ffa523', '#ffd25a', '#ff7814', '#fff0b9'],
    'Winter Ice': ['#50b4ff', '#145aff', '#e1f5ff', '#8c50ff'],
    'Aurora': ['#00ff78', '#00beff', '#7832ff', '#ff28b4'],
    'Cyberpunk': ['#ff008c', '#00dcff', '#8200ff', '#ffd200'],
    'Cozy Fireplace': ['#ff2300', '#ff6e00', '#ffb91e', '#b40f00'],
  };

  const QUICK_RGB_SWATCHES = [
    { name: 'Warm Gold', hex: '#ffb464' },
    { name: 'Candle', hex: '#ff7a20' },
    { name: 'Holiday Red', hex: '#ff1818' },
    { name: 'Pine Green', hex: '#14dc3c' },
    { name: 'Ice Cyan', hex: '#38c8ff' },
    { name: 'Cobalt', hex: '#2563eb' },
    { name: 'Violet', hex: '#9333ea' },
    { name: 'Magenta', hex: '#ff20b8' },
    { name: 'Pure White', hex: '#ffffff' },
  ];

  // ---------- Helpers ----------
  function relUrl(path) {
    return new URL(path, window.location.href).toString();
  }

  function relWsUrl(path) {
    return relUrl(path).replace(/^http/, 'ws');
  }

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function rgbToHex(rgb) {
    if (!Array.isArray(rgb) || rgb.length !== 3) return '#ffb464';
    return '#' + rgb.map(v => Math.max(0, Math.min(255, Number(v) || 0)).toString(16).padStart(2, '0')).join('');
  }

  function hexToRgb(hex) {
    const h = String(hex || '').replace(/^#/, '');
    if (h.length !== 6) return [255, 180, 100];
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }

  function paletteDotsHtml(name) {
    const cols = PALETTE_SWATCHES[name];
    if (!cols) return '<span class="pal-dots"><i class="auto-dot"></i></span>';
    return '<span class="pal-dots">' + cols.map(c => `<i style="background:${c}"></i>`).join('') + '</span>';
  }

  async function api(path, body = null, method = null) {
    const opts = {};
    if (body !== null) {
      opts.method = method || 'POST';
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(body);
    } else if (method) {
      opts.method = method;
    }
    const r = await fetch(relUrl(path), opts);
    const result = await r.json();
    if (!r.ok && !result?.error) return { error: `Request failed (HTTP ${r.status})` };
    return result;
  }

  function isGroupSelected() {
    return typeof selectedId === 'string' && selectedId.startsWith('group:');
  }

  function currentDev() {
    if (isGroupSelected()) {
      const gid = selectedId.slice(6);
      const g = groups.find(x => x.id === gid);
      if (g) return g;
    }
    return devices.find(d => d.id === selectedId) || devices[0] || groups[0] || null;
  }

  // Older engine snapshots contain only H6870 strands and groups.
  function capabilities(d) {
    if (!d) return {};
    if ('capabilities' in d) return d.capabilities || {};
    return {
      pixel_count: d.led_count ?? 250,
      calibration_pixel_count: d.razer_count ?? 243,
      kelvin_range: [2000, 9000],
      onboard_scenes: true,
      status_readback: true,
    };
  }

  function deviceLabel(d) {
    if (!d.driver || d.driver === 'h6870') return d.ip || d.sku || 'H6870';
    const driver = driverSetup.lookup(d.driver);
    return `${driver?.label || d.sku || d.driver} · ${capabilities(d).pixel_count} pixels`;
  }

  function layoutLabel(d) {
    switch (d?.display_type) {
      case 'point': return 'Point light';
      case 'strip': return 'Strip';
      case 'area': return 'Spatial area';
      default: return '';
    }
  }

  function setupHint() {
    if (!driverSetup.enabled) return 'No device drivers are enabled.';
    return $('btnDiscover').hidden ? 'Add a device in 3D Map & Setup.' : 'Discover devices or add one in 3D Map & Setup.';
  }

  function targetApiBase(t) {
    if (!t) return '';
    return t.kind === 'unified_group'
      ? `./api/groups/${encodeURIComponent(t.id)}`
      : `./api/devices/${encodeURIComponent(t.id)}`;
  }

  const lightCommands = createLightCommands({
    post: api,
    selected: () => targetApiBase(currentDev()),
    showError(message) {
      const alert = $('commandError');
      if (alert.textContent !== message) alert.textContent = message;
      alert.hidden = !message;
    },
    restoreControls() {
      if (!yawDragging) renderUI();
    },
  });
  const sendCmd = lightCommands.send;

  // ---------- Viewport-Aware Singleton Tooltip Engine ----------
  const STATIC_TIPS = {
    paletteGlobal: {
      title: 'Active Palette Preset',
      html: 'Color palette shared by 3D/2D live streams, audio visualizers (when not using album art), and customizable type=5 onboard scenes.'
    },
    streamSpeed: {
      title: 'Effect Speed (0–100)',
      html: 'Controls motion rate for live 3D/2D streams and onboard type=5 scenes.<span class="dir"><strong>&larr; Left:</strong> calm, slow drift.</span><span class="dir"><strong>&rarr; Right:</strong> fast sweeps and chases.</span>'
    },
    frontYaw: {
      title: '3D Facing Angle (&minus;180&deg; to +180&deg;)',
      html: 'Rotates which way directional 3D effects (like <em>Tree Face</em>, <em>Singing Tree</em>, and <em>Plane</em>) point around your tree so scan start angle does not matter.<span class="dir"><strong>&larr; Left (&minus;&deg;):</strong> turns front to the left.</span><span class="dir"><strong>&rarr; Right (+&deg;):</strong> turns front to the right. Saved automatically; click the readout to reset to 0&deg;.</span>'
    },
    streamFps: {
      title: 'Stream Frame Rate (10–50 FPS)',
      html: 'Target frame rate for streamed effects. Start at 30 FPS and increase it if your controller and connection can keep up.'
    },
    syncArbiter: {
      title: 'Frame Arbiter Priority',
      html: 'Only one live source drives a strand at a time.<span class="dir"><strong>Off (Manual):</strong> blocks automatic audio/DDP takeover; manual controls and WLED HTTP state still work.</span><span class="dir"><strong>Sendspin:</strong> Sendspin (priority 20) &gt; DDP (12) &gt; WLED AudioSync (10).</span><span class="dir"><strong>WLED Sync / DDP:</strong> pauses Sendspin; DDP (15) &gt; WLED AudioSync (10).</span>'
    },
    maSens: {
      title: 'Audio Sensitivity (10–300%)',
      html: 'Scales how strongly visuals react to incoming audio levels &amp; beats.<span class="dir"><strong>&larr; Left (lower):</strong> calmer &amp; subtler — only loud beats hit hard.</span><span class="dir"><strong>&rarr; Right (higher):</strong> punchier &amp; brighter — quiet parts trigger big reactions.</span>'
    },
    maSmooth: {
      title: 'Envelope Smoothing (0–95%)',
      html: 'Controls how fast brightness &amp; colors fade out after each beat.<span class="dir"><strong>&larr; Left (0%):</strong> snappy &amp; raw — instant flashes with rapid drop-off.</span><span class="dir"><strong>&rarr; Right (95%):</strong> silky &amp; fluid — reduces flicker with a slow, gliding fade.</span>'
    },
    maLatency: {
      title: 'Sendspin Clock Offset (&minus;500 to +2000 ms)',
      html: 'Aligns the lights with your speakers\' audio playback delay.<span class="dir"><strong>&larr; Left (&minus;ms):</strong> fires lights <em>earlier</em> (if lights lag behind the music).</span><span class="dir"><strong>&rarr; Right (+ms):</strong> delays lights <em>later</em> (if lights flash ahead of AirPlay/Sonos/Cast speakers).</span>'
    },
    talkTree: {
      title: 'Make the Tree Talk (HA TTS + Sendspin)',
      html: 'Generates speech using your Home Assistant TTS engine and plays it as a Music Assistant announcement.<span class="dir"><strong>Tip:</strong> Pick your Music Assistant <em>Sync Group</em> (e.g. Main Floor) so the tree lights sync tightly with the speaker without clearing your music queue.</span>'
    },
    type5Studio: {
      title: 'Palette Override Studio (type=5)',
      html: 'Scenes marked <em>Colorable</em> use Govee\'s type=5 synthesis format. Pick any 3 colors below to re-color the onboard firmware animation without streaming.'
    },
    desTree: {
      title: 'Send Live to Tree',
      html: 'Streams your draft directly to the physical lights in real time (even if Live Sync is Off). Automatically restores your previous light state when turned off or when you leave this tab.'
    },
    desSpeed: {
      title: 'Preview Speed (0–100)',
      html: 'Simulates your device\'s Effect Speed slider.<span class="dir"><strong>&larr; Left:</strong> slower motion across all layers.</span><span class="dir"><strong>&rarr; Right:</strong> faster waves, sweeps, and ripples.</span>'
    },
    desAudioSim: {
      title: 'Audio Test Bench',
      html: 'Feeds synthetic bass, mids, highs, and beats into your draft so you can design audio-reactive visualizers without playing music.<span class="dir"><strong>Live Music:</strong> mirrors real Sendspin or WLED AudioSync audio whenever Music Assistant is playing.</span><span class="dir"><strong>Tap Beat / Downbeat:</strong> manually fires a regular beat (<em>peak</em>) or bar-1 accent (<em>downbeat</em>).</span>'
    },
    desCat: {
      title: 'Where This Preset Appears',
      html: '<span class="dir"><strong>Music Visualizer:</strong> appears under 3D Audio Visualizers (Sendspin &amp; WLED AudioSync) and HA\'s Music Visualizer select.</span><span class="dir"><strong>3D Stream:</strong> appears under Real-Time 3D Streams and HA\'s Light Effects dropdown.</span><span class="dir"><strong>Both:</strong> available in both lists.</span>'
    },
    desPalette: {
      title: 'Color Palette',
      html: '<span class="dir"><strong>Default:</strong> follows the tree\'s currently selected palette (or live album-art colors during Sendspin playback).</span><span class="dir"><strong>Named / Custom Colors:</strong> locks specific colors into this preset.</span>'
    },
    desLayers: {
      title: 'Composable Layer Stack',
      html: 'Layers render in order from #1 (bottom base) up to #6 (top). Combine a calm base layer (<em>replace</em>) with glowing overlays like ripples or sparkles (<em>add</em>), or use <em>multiply</em> to carve moving masks.'
    },
    mapThresh: {
      title: 'LED Detection Threshold (10–140)',
      html: 'Brightness delta required to detect a lit bulb against the dark room background.<span class="dir"><strong>Lower (20–35):</strong> helps in bright rooms or dim/distant shots.</span><span class="dir"><strong>Higher (50–80):</strong> rejects stray reflections in dark rooms.</span>'
    },
    liveSlotMs: {
      title: 'Structured-Light Beacon Speed',
      html: 'Time spent on each RGB symbol slot (Sync White + 9 error-correcting RGB slots = 1 complete 3D keyframe).<span class="dir"><strong>Balanced (210 ms):</strong> ~2.1s per keyframe — ideal for smooth handheld walking on normal Wi-Fi.</span><span class="dir"><strong>Steady / Slow Wi-Fi (260–320 ms):</strong> more frames per slot if your Wi-Fi drops UDP packets or room is dim.</span>'
    },
    liveThresh: {
      title: 'Live Blob Contrast Threshold (10–120)',
      html: 'Local peak-vs-ring brightness contrast needed to track an LED.<span class="dir"><strong>Default (32):</strong> detects the bulbs while rejecting ambient room walls.</span><span class="dir"><strong>Lower (18–26):</strong> picks up dimmer or recessed interior bulbs.</span><span class="dir"><strong>Higher (45–70):</strong> filters out glossy ornament reflections.</span>'
    },
    layerAxis: {
      title: 'Geometry Axis',
      html: '<span class="dir"><strong>z:</strong> bottom to top height</span><span class="dir"><strong>angle:</strong> around the tree trunk (0&ndash;360&deg;)</span><span class="dir"><strong>radius:</strong> center trunk out to branch tips</span><span class="dir"><strong>spiral:</strong> diagonal candy-cane wrap</span><span class="dir"><strong>index:</strong> LED 0&rarr;249 along the wire</span><span class="dir"><strong>sphere / base / center:</strong> 3D bursts or strand scroll origin</span>'
    },
    layerBlend: {
      title: 'Blend Mode',
      html: '<span class="dir"><strong>replace:</strong> paints over layers below</span><span class="dir"><strong>add:</strong> adds light/glow on top (best for sparkles &amp; ripples)</span><span class="dir"><strong>screen:</strong> soft luminous blend without harsh clipping</span><span class="dir"><strong>max:</strong> keeps whichever pixel is brighter</span><span class="dir"><strong>multiply:</strong> darkens/masks layers below (great for moving cutouts)</span>'
    },
    layerColor: {
      title: 'Layer Color Source',
      html: '<span class="dir"><strong>palette:</strong> samples colors from the preset palette</span><span class="dir"><strong>solid:</strong> uses a single fixed color picker</span><span class="dir"><strong>album_art:</strong> uses live track cover colors from Sendspin</span>'
    },
    layerOpacity: {
      title: 'Layer Opacity',
      html: 'Controls how strongly this layer blends onto layers below (0% = invisible, 100% = full strength).'
    },
    layerMods: {
      title: 'Audio & LFO Modulators',
      html: 'Dynamically drives a layer parameter using live audio or an automatic LFO wave (e.g. <em>bass &rarr; opacity</em> pulses brightness on beats).<span class="dir"><strong>Min / Max:</strong> output range at quietest vs loudest signal.</span><span class="dir"><strong>Curve:</strong> <em>linear</em> = proportional, <em>sqrt</em> = boosts quiet sounds, <em>pow2</em> = big hits only.</span>'
    }
  };

  const tooltipEl = $('uiTooltip');
  let activeTipBtn = null;
  let pinnedTipBtn = null;

  function resolveTipContent(btn) {
    if (!btn) return null;
    const id = btn.dataset.tipId;
    if (id && STATIC_TIPS[id]) return STATIC_TIPS[id];
    const title = btn.dataset.tipTitle || '';
    const text = btn.dataset.tipText || '';
    if (!title && !text) return null;
    return { title, html: esc(text) };
  }

  function positionTooltip(btn) {
    const rect = btn.getBoundingClientRect();
    const pad = 12;
    const gap = 8;
    const tw = tooltipEl.offsetWidth || 280;
    const th = tooltipEl.offsetHeight || 80;

    let left = rect.left + rect.width / 2 - tw / 2;
    left = Math.max(pad, Math.min(window.innerWidth - tw - pad, left));

    let top = rect.top - th - gap;
    if (top < pad) {
      top = Math.min(window.innerHeight - th - pad, rect.bottom + gap);
    }
    tooltipEl.style.left = Math.round(left) + 'px';
    tooltipEl.style.top = Math.round(top) + 'px';
  }

  function showTooltip(btn, pin = false) {
    const content = resolveTipContent(btn);
    if (!content) return;
    if (activeTipBtn && activeTipBtn !== btn) activeTipBtn.classList.remove('open');
    activeTipBtn = btn;
    if (pin) pinnedTipBtn = btn;
    btn.classList.add('open');
    tooltipEl.innerHTML = (content.title ? `<span class="tt-title">${esc(content.title)}</span>` : '') + content.html;
    tooltipEl.setAttribute('aria-hidden', 'false');
    tooltipEl.classList.add('visible');
    positionTooltip(btn);
  }

  function hideTooltip(force = false) {
    if (!force && pinnedTipBtn) return;
    if (activeTipBtn) activeTipBtn.classList.remove('open');
    activeTipBtn = null;
    pinnedTipBtn = null;
    tooltipEl.classList.remove('visible');
    tooltipEl.setAttribute('aria-hidden', 'true');
  }

  document.addEventListener('mouseover', e => {
    const btn = e.target.closest('.tip');
    if (btn && !pinnedTipBtn) showTooltip(btn, false);
  });
  document.addEventListener('mouseout', e => {
    const btn = e.target.closest('.tip');
    if (btn && activeTipBtn === btn && !pinnedTipBtn) hideTooltip(false);
  });
  document.addEventListener('focusin', e => {
    const btn = e.target.closest('.tip');
    if (btn) showTooltip(btn, false);
  });
  document.addEventListener('focusout', e => {
    const btn = e.target.closest('.tip');
    if (btn && activeTipBtn === btn && !pinnedTipBtn) hideTooltip(false);
  });
  document.addEventListener('click', e => {
    const btn = e.target.closest('.tip');
    if (btn) {
      e.preventDefault();
      e.stopPropagation();
      if (pinnedTipBtn === btn) hideTooltip(true);
      else showTooltip(btn, true);
      return;
    }
    if (pinnedTipBtn) hideTooltip(true);
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') hideTooltip(true);
  });
  function syncTopbarOffset() {
    const hdr = document.querySelector('.topbar');
    if (hdr) {
      document.documentElement.style.setProperty('--topbar-h', (Math.ceil(hdr.getBoundingClientRect().height) + 12) + 'px');
    }
  }
  const _hdrEl = document.querySelector('.topbar');
  if (_hdrEl && typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(syncTopbarOffset).observe(_hdrEl);
  }
  window.addEventListener('scroll', () => { if (activeTipBtn) positionTooltip(activeTipBtn); }, true);
  window.addEventListener('resize', () => {
    syncTopbarOffset();
    if (activeTipBtn) positionTooltip(activeTipBtn);
  });
  syncTopbarOffset();

  // ---------- Tab Navigation ----------
  function switchTab(tabName, display) {
    if (tabName === 'spaces' && display && !spaces.canSelect()) return;
    const prevTab = document.querySelector('.tab.active')?.dataset.tab;
    document.querySelectorAll('.tab').forEach(b => {
      const isMatch = b.dataset.tab === tabName;
      b.classList.toggle('active', isMatch);
      b.setAttribute('aria-selected', isMatch ? 'true' : 'false');
      if (isMatch) {
        const nav = b.parentElement;
        const left = b.getBoundingClientRect().left - nav.getBoundingClientRect().left;
        if (left < 0) nav.scrollLeft += left;
        else if (left + b.offsetWidth > nav.clientWidth) nav.scrollLeft += left + b.offsetWidth - nav.clientWidth;
      }
    });
    document.querySelectorAll('.panel').forEach(p => {
      p.classList.toggle('active', p.id === 'tab-' + tabName);
    });
    updateVirtualPreview();
    hideTooltip(true);
    if (prevTab === 'mapper' && tabName !== 'mapper' && liveMapper?.isRunning()) {
      liveMapper.cancel();
    }
    if (tabName === 'mapper') loadCurrentMap();
    if (tabName === 'displays') displays.open(selectedId);
    else if (prevTab === 'displays') displays.stop();
    if (tabName === 'spaces') spaces.open(display);
    else if (prevTab === 'spaces') spaces.stop();
    if (tabName === 'designer') openDesigner();
    else if (prevTab === 'designer') closeDesigner();
  }

  document.querySelectorAll('.tab').forEach(btn => {
    btn.onclick = () => switchTab(btn.dataset.tab);
  });
  document.querySelectorAll('[data-jump]').forEach(btn => {
    btn.onclick = () => switchTab(btn.dataset.jump);
  });

  // ---------- Quick Color Swatches & Type=5 Presets ----------
  function initQuickSwatches() {
    $('quickSwatches').innerHTML = QUICK_RGB_SWATCHES.map(s =>
      `<button type="button" class="swatch-dot" style="background:${s.hex}" data-hex="${s.hex}" title="${s.name} (${s.hex})" aria-label="${s.name}"></button>`
    ).join('');
    $('quickSwatches').querySelectorAll('button').forEach(b => {
      b.onclick = () => {
        $('colSolid').value = b.dataset.hex;
        $('lblHex').textContent = b.dataset.hex.toUpperCase();
        sendCmd({ rgb: hexToRgb(b.dataset.hex) });
      };
    });

    const type5List = Object.entries(PALETTE_SWATCHES).filter(([k, v]) => k !== 'Default' && Array.isArray(v));
    $('type5Presets').innerHTML = type5List.map(([name, cols]) => {
      const c3 = [cols[0], cols[1] || cols[0], cols[2] || cols[1] || cols[0]];
      return `<button type="button" class="pal-chip mini-btn" data-c1="${c3[0]}" data-c2="${c3[1]}" data-c3="${c3[2]}">${paletteDotsHtml(name)}<span>${esc(name)}</span></button>`;
    }).join('');
    $('type5Presets').querySelectorAll('button').forEach(b => {
      b.onclick = () => {
        $('cp1').value = b.dataset.c1;
        $('cp2').value = b.dataset.c2;
        $('cp3').value = b.dataset.c3;
        sendCmd({ custom_colors: [b.dataset.c1, b.dataset.c2, b.dataset.c3] });
      };
    });
  }

  // ---------- Main UI Rendering ----------
  function renderWsPill() {
    const pill = $('wsPill');
    const dot = pill.querySelector('.dot');
    const txt = $('wsText');
    if (wsConnected) {
      pill.className = 'ws-pill live';
      dot.className = 'dot ok';
      txt.textContent = 'Live';
    } else {
      pill.className = 'ws-pill warn';
      dot.className = 'dot warn';
      txt.textContent = 'Reconnecting';
    }
  }

  function renderDiagnostics(d) {
    if (engineInfo.version) {
      $('diagVersion').textContent = 'v' + engineInfo.version;
    }

    const arrNames = {
      stacked: 'Stacked (Tall Tree)',
      interleaved: 'Interleaved (Double Density)',
      side_by_side: 'Side-by-Side',
      joint_camera_map: 'Joint Camera 3D',
    };
    const isGrp = d && d.kind === 'unified_group';
    const caps = capabilities(d);
    const driverLabel = driverSetup.lookup(d?.driver)?.label || d?.driver || 'H6870 LAN';
    const countLabel = `${caps.pixel_count ?? 0} logical` +
      (caps.calibration_pixel_count ? ` (${caps.calibration_pixel_count} scan addresses)` : '');
    const hwRows = d ? (isGrp ? [
      ['Unified Canvas', d.name],
      ['Arrangement', arrNames[d.arrangement] || d.arrangement],
      ['Member Strands', (d.member_names || d.member_ids || []).join(' + ') || 'None'],
      ['Total LEDs', countLabel],
      ['3D Geometry', d.has_joint_camera_map && d.arrangement === 'joint_camera_map' ? 'Joint Camera 3D Map' : `Composed (${d.arrangement})`],
      ['Engine mode', `${d.on ? 'ON' : 'OFF'} / ${d.mode}`],
    ] : [
      ['Device', d.name],
      ['Driver', driverLabel],
      ...(d.sku && d.sku !== d.driver && d.sku !== driverLabel ? [['Model / SKU', d.sku]] : []),
      ...(d.ip ? [['LAN Address', !d.driver || d.driver === 'h6870' ? `${d.ip}:4003` : d.ip]] : []),
      ['LEDs', countLabel],
      ['3D Geometry', d.has_camera_map ? 'Calibrated Camera 3D' : layoutLabel(d) || 'Parametric Cone Spiral'],
      ...(caps.status_readback ? [
        ['Controller', d.reachable === undefined ? 'Unknown' : d.reachable ? 'Reachable' : 'Unavailable'],
        ['Last status reply', d.last_seen ? new Date(d.last_seen).toLocaleString() : 'None'],
      ] : [['Status source', 'Engine']]),
      ['Engine mode', `${d.on ? 'ON' : 'OFF'} / ${d.mode}`],
    ]) : [['Status', 'No device configured']];
    $('diagHw').innerHTML = hwRows.map(([k, v]) =>
      `<div class="kv-row"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`
    ).join('');

    const wPort = wledState.http_port || 80;
    const wledRows = [
      ['WLED HTTP API', wledState.enabled ? `:${wPort}/json` : 'Disabled'],
      ['mDNS Discovery', wledState.mdns_active ? 'Active (_wled._tcp)' : 'Inactive'],
      ['AudioSync V2', wledState.audiosync_port ? `UDP :${wledState.audiosync_port}${wledState.audiosync_streaming ? ' (LIVE)' : ''}` : 'Off'],
      ['DDP Receiver', `UDP :${wledState.ddp_port || engineInfo.ddp_port || 4048}${d && d.ddp_fps > 0 ? ` (${d.ddp_fps} FPS)` : ''}`],
      ['Art-Net', `UDP :${engineInfo.artnet_port || 6454}`],
    ];
    $('diagWled').innerHTML = wledRows.map(([k, v]) =>
      `<div class="kv-row"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`
    ).join('');

    const spRows = [
      ['Status', sendspinState.enabled === false ? 'Disabled' : (sendspinState.streaming ? 'Streaming Live' : (sendspinState.connected ? 'Connected' : 'Disconnected'))],
      ['Pairing', sendspinState.paired ? 'Paired' : ((sendspinState.pairing_available || sendspinState.pairing_token) ? 'Awaiting Token' : 'Unpaired')],
      ['Client Name', sendspinState.client_name || 'Christmas Tree Lights'],
      ['Server', sendspinState.server_name || sendspinState.url || '—'],
      ['Clock Offset', `${sendspinState.latency_ms ?? 0} ms`],
    ];
    $('diagSendspin').innerHTML = spRows.map(([k, v]) =>
      `<div class="kv-row"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`
    ).join('');
  }

  function flushYaw() {
    if (yawTimer) { clearTimeout(yawTimer); yawTimer = null; }
    if (yawPending !== null) {
      const val = yawPending;
      const base = yawTargetBase || targetApiBase(currentDev());
      yawPending = null;
      yawTargetBase = '';
      if (base) {
        sendCmd({ front_yaw_deg: val }, base);
      }
    }
  }

  function selectStrand(devId) {
    if (!devId || devId === selectedId) return;
    if (positionEditor.dirty && !window.confirm('Discard unsaved light positions and switch displays?')) {
      $('devSelect').value = selectedId;
      return;
    }
    flushYaw();
    yawDragging = false;
    if (liveMapper?.isRunning()) liveMapper.cancel();
    selectedId = devId;
    renderUI();
  }

  function renderStrandStrip() {
    const strip = $('strandStrip');
    if (!strip) return;
    if (devices.length <= 1 && groups.length === 0) {
      strip.style.display = 'none';
      strip.innerHTML = '';
      return;
    }
    strip.style.display = 'flex';
    const devPills = devices.map((dev, idx) => {
      const isSel = dev.id === selectedId;
      const offline = capabilities(dev).status_readback && dev.reachable === false;
      const dotCls = offline ? 'warn' : (dev.on ? 'ok' : '');
      const modeLbl = offline ? 'offline' : (dev.on ? dev.mode : 'off');
      return `<button type="button" class="strand-pill ${isSel ? 'selected' : ''}" data-sid="${esc(dev.id)}" title="Switch to ${esc(dev.name)} (${esc(deviceLabel(dev))})">
        <span class="strand-idx">#${idx + 1}</span>
        <span class="dot ${dotCls}"></span>
        <span>${esc(dev.name)}</span>
        <span class="strand-mode-tag">${esc(modeLbl)}</span>
      </button>`;
    });
    const grpPills = groups.map(grp => {
      const key = 'group:' + grp.id;
      const isSel = key === selectedId;
      const dotCls = grp.reachable === false ? 'warn' : (grp.on ? 'ok' : '');
      const modeLbl = grp.on ? grp.mode : 'off';
      return `<button type="button" class="strand-pill group-pill ${isSel ? 'selected' : ''}" data-sid="${esc(key)}" title="Unified Canvas: ${esc(grp.name)} (${grp.led_count} LEDs)">
        <span class="group-led-tag">${grp.led_count || 0} LEDs</span>
        <span class="dot ${dotCls}"></span>
        <span>${esc(grp.name)}</span>
        <span class="strand-mode-tag">${esc(modeLbl)}</span>
      </button>`;
    });
    strip.innerHTML = [...grpPills, ...devPills].join('');
    strip.querySelectorAll('button').forEach(b => {
      b.onclick = () => selectStrand(b.dataset.sid);
    });
  }

  let _lastMgmtSig = '';
  function renderStrandManagement(force = false) {
    const box = $('strandMgmtList');
    if (!box) return;
    const sig = devices.map(d => `${d.id}:${d.name}:${deviceLabel(d)}:${d.display_type}:${capabilities(d).pixel_count}:${d.reverse}:${d.turns}:${d.top_down}:${d.id === selectedId}`).join('|') || setupHint();
    if (!force && sig === _lastMgmtSig) {
      return;
    }
    const ae = document.activeElement;
    const editingField = ae && box.contains(ae) && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName);
    if (!force && editingField && sig.split('|').length === _lastMgmtSig.split('|').length) {
      return;
    }
    _lastMgmtSig = sig;
    if (!devices.length) {
      box.innerHTML = '<div class="info-box">' + esc(setupHint()) + '</div>';
      return;
    }
    let offset = 0;
    box.innerHTML = devices.map((dev, idx) => {
      const ledStart = offset;
      offset += capabilities(dev).pixel_count;
      const ledEnd = offset - 1;
      return `<div class="strand-mgmt-row ${dev.id === selectedId ? 'selected' : ''}" data-did="${esc(dev.id)}">
        <div class="row" style="gap:8px;flex:1;min-width:240px">
          <span class="strand-seg-tag">Seg ${idx} &middot; LEDs ${ledStart}&ndash;${ledEnd}</span>
          <input type="text" class="sm-name" value="${esc(dev.name)}" style="min-width:140px;flex:1;max-width:210px" aria-label="Strand name" />
          <span class="hex-tag">${esc(deviceLabel(dev))}</span>
        </div>
        <div class="row" style="gap:8px">
          <label class="check-pill" title="Reverse LED order along strand">
            <input type="checkbox" class="sm-rev" ${dev.reverse ? 'checked' : ''} />
            <span>Reverse</span>
          </label>
          ${layoutLabel(dev) ? `<span class="hex-tag">${layoutLabel(dev)}</span>` : `
          <label class="check-pill" title="Parametric cone wraps top-down instead of bottom-up">
            <input type="checkbox" class="sm-topdown" ${dev.top_down ? 'checked' : ''} />
            <span>Top-Down</span>
          </label>
          <label class="row" style="gap:4px;font-size:0.78rem;color:var(--text-secondary)" title="Cone spiral wrap turns">
            <span>Turns</span>
            <input type="number" class="sm-turns" min="1" max="40" step="0.5" value="${esc(dev.turns ?? 11)}" style="width:62px" />
          </label>`}
          <button type="button" class="sec mini-btn sm-save">Save</button>
          <button type="button" class="sec mini-btn icon-btn sm-up" ${idx === 0 ? 'disabled' : ''} title="Move earlier (lower DDP/WLED segment)">&uarr;</button>
          <button type="button" class="sec mini-btn icon-btn sm-dn" ${idx === devices.length - 1 ? 'disabled' : ''} title="Move later (higher DDP/WLED segment)">&darr;</button>
          <button type="button" class="warn mini-btn sm-del" title="Remove strand from engine">Remove</button>
        </div>
      </div>`;
    }).join('');

    box.querySelectorAll('.strand-mgmt-row').forEach((row, idx) => {
      const did = row.dataset.did;
      row.querySelector('.sm-save').onclick = async () => {
        const name = row.querySelector('.sm-name').value.trim();
        const reverse = row.querySelector('.sm-rev').checked;
        const changes = { name, reverse };
        if (row.querySelector('.sm-turns')) {
          changes.top_down = row.querySelector('.sm-topdown').checked;
          changes.turns = parseFloat(row.querySelector('.sm-turns').value) || 11;
        }
        try {
          const res = await api(`./api/devices/${encodeURIComponent(did)}`, changes, 'PATCH');
          if (res.error) { $('addDevStatus').textContent = res.error; return; }
          if (res.devices) devices = res.devices;
          $('addDevStatus').textContent = `Updated ${res.device ? res.device.name : did}.`;
          renderStrandManagement(true);
          renderUI();
          if (did === selectedId) loadCurrentMap();
        } catch (err) {
          $('addDevStatus').textContent = 'Save failed: ' + err.message;
        }
      };
      row.querySelector('.sm-up').onclick = async () => {
        if (idx <= 0) return;
        const ids = devices.map(d => d.id);
        [ids[idx - 1], ids[idx]] = [ids[idx], ids[idx - 1]];
        try {
          const res = await api('./api/devices/reorder', { device_ids: ids });
          if (res.devices) {
            devices = res.devices;
            renderStrandManagement(true);
            renderUI();
          }
        } catch (err) {
          $('addDevStatus').textContent = 'Reorder failed: ' + err.message;
        }
      };
      row.querySelector('.sm-dn').onclick = async () => {
        if (idx >= devices.length - 1) return;
        const ids = devices.map(d => d.id);
        [ids[idx], ids[idx + 1]] = [ids[idx + 1], ids[idx]];
        try {
          const res = await api('./api/devices/reorder', { device_ids: ids });
          if (res.devices) {
            devices = res.devices;
            renderStrandManagement(true);
            renderUI();
          }
        } catch (err) {
          $('addDevStatus').textContent = 'Reorder failed: ' + err.message;
        }
      };
      row.querySelector('.sm-del').onclick = async () => {
        const dev = devices.find(d => d.id === did);
        if (!window.confirm(`Remove "${dev ? dev.name : did}" from the engine?`)) return;
        try {
          const res = await api(`./api/devices/${encodeURIComponent(did)}`, null, 'DELETE');
          if (res.error) { $('addDevStatus').textContent = res.error; return; }
          devices = res.devices || [];
          if (selectedId === did) selectedId = devices[0] ? devices[0].id : null;
          $('addDevStatus').textContent = `Removed ${dev ? dev.name : did}.`;
          renderStrandManagement(true);
          renderUI();
        } catch (err) {
          $('addDevStatus').textContent = 'Remove failed: ' + err.message;
        }
      };
    });
  }

  let _lastGroupSig = null;
  function renderGroupManagement(force = false) {
    const box = $('groupMgmtList');
    const checksBox = $('groupMemberChecks');
    if (!box || !checksBox) return;

    const devSig = devices.map(d => `${d.id}:${d.name}`).join(',');
    const grpSig = groups.map(g => `${g.id}:${g.name}:${g.arrangement}:${(g.member_ids || []).join('+')}:${JSON.stringify(g.offsets || {})}:${'group:' + g.id === selectedId}`).join('|') + '||' + devSig;
    if (!force && grpSig === _lastGroupSig) {
      return;
    }
    const active = document.activeElement;
    const editingField = active
      && (box.contains(active) || checksBox.contains(active))
      && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName);
    if (!force && editingField) {
      return;
    }
    _lastGroupSig = grpSig;

    // Member checkboxes for creating a new group (preserve unchecked state across rebuilds)
    const prevChecks = new Map();
    checksBox.querySelectorAll('.gc-mem').forEach(el => prevChecks.set(el.value, el.checked));
    if (!devices.length) {
      checksBox.innerHTML = '<span class="card-sub">Add strands first</span>';
    } else {
      checksBox.innerHTML = devices.map(d => {
        const isChecked = prevChecks.has(d.id) ? prevChecks.get(d.id) : true;
        return `
        <label class="check-pill">
          <input type="checkbox" class="gc-mem" value="${esc(d.id)}" ${isChecked ? 'checked' : ''} />
          <span>${esc(d.name)}</span>
        </label>
      `;
      }).join('');
    }

    if (!groups.length) {
      box.innerHTML = '<div class="info-box">No unified 3D canvas groups yet. Combine 2+ strands below to run effects, visualizers, Designer previews, and xLights exports across one shared 3D space.</div>';
      return;
    }

    box.innerHTML = groups.map(g => {
      const key = 'group:' + g.id;
      const isSel = selectedId === key;
      const memberRows = (g.member_ids || []).map((mid, idx) => {
        const dev = devices.find(d => d.id === mid);
        const off = (g.offsets && g.offsets[mid]) || [
          g.arrangement === 'side_by_side' ? Number(((idx - ((g.member_ids.length - 1) / 2)) * 2.2).toFixed(2)) : 0,
          0,
          0,
        ];
        return `<div class="group-offset-item" data-mid="${esc(mid)}">
          <span>#${idx + 1} ${esc(dev ? dev.name : mid)}</span>
          <label>X <input type="number" step="0.2" class="go-x" value="${off[0]}" /></label>
          <label>Y <input type="number" step="0.2" class="go-y" value="${off[1]}" /></label>
          <label>Z <input type="number" step="0.1" class="go-z" value="${off[2]}" /></label>
        </div>`;
      }).join('');
      const showOffsets = g.arrangement === 'side_by_side';
      return `<div class="strand-mgmt-row ${isSel ? 'selected' : ''}" data-gid="${esc(g.id)}">
        <div class="row" style="gap:8px;flex:1;min-width:240px">
          <span class="group-led-tag">${g.led_count || 0} LEDs</span>
          <input type="text" class="gm-name" value="${esc(g.name)}" style="min-width:140px;flex:1;max-width:210px" aria-label="Group name" />
          <select class="gm-arr" aria-label="Spatial arrangement">
            <option value="interleaved" ${g.arrangement === 'interleaved' ? 'selected' : ''}>Interleaved (Double Density)</option>
            <option value="stacked" ${g.arrangement === 'stacked' ? 'selected' : ''}>Stacked (Tall Tree)</option>
            <option value="side_by_side" ${g.arrangement === 'side_by_side' ? 'selected' : ''}>Side-by-Side</option>
            <option value="joint_camera_map" ${g.arrangement === 'joint_camera_map' ? 'selected' : ''} ${g.has_joint_camera_map ? '' : 'disabled'}>Joint Camera Map</option>
          </select>
        </div>
        <div class="row" style="gap:6px">
          <button type="button" class="sec mini-btn gm-select">${isSel ? 'Selected' : 'Select'}</button>
          <button type="button" class="sec mini-btn gm-save">Save</button>
          <button type="button" class="warn mini-btn gm-del">Delete</button>
        </div>
        ${showOffsets ? `<div class="group-offset-grid">${memberRows}</div>` : ''}
      </div>`;
    }).join('');

    box.querySelectorAll('.strand-mgmt-row').forEach(row => {
      const gid = row.dataset.gid;
      row.querySelector('.gm-select').onclick = () => selectStrand('group:' + gid);
      row.querySelector('.gm-save').onclick = async () => {
        const name = row.querySelector('.gm-name').value.trim();
        const arrangement = row.querySelector('.gm-arr').value;
        const offsets = {};
        row.querySelectorAll('.group-offset-item').forEach(item => {
          offsets[item.dataset.mid] = [
            parseFloat(item.querySelector('.go-x').value) || 0,
            parseFloat(item.querySelector('.go-y').value) || 0,
            parseFloat(item.querySelector('.go-z').value) || 0,
          ];
        });
        const payload = { name, arrangement };
        if (Object.keys(offsets).length) payload.offsets = offsets;
        const res = await api(`./api/groups/${encodeURIComponent(gid)}`, payload, 'PATCH');
        if (res.error) { $('groupStatus').textContent = res.error; return; }
        if (res.groups) groups = res.groups;
        $('groupStatus').textContent = `Updated ${res.group ? res.group.name : gid}.`;
        renderGroupManagement(true);
        renderUI();
        if (selectedId === 'group:' + gid) loadCurrentMap();
      };
      row.querySelector('.gm-del').onclick = async () => {
        const grp = groups.find(g => g.id === gid);
        if (!window.confirm(`Delete unified canvas group "${grp ? grp.name : gid}"?`)) return;
        const res = await api(`./api/groups/${encodeURIComponent(gid)}`, null, 'DELETE');
        if (res.error) { $('groupStatus').textContent = res.error; return; }
        groups = res.groups || [];
        if (selectedId === 'group:' + gid) selectedId = devices[0] ? devices[0].id : null;
        $('groupStatus').textContent = `Deleted ${grp ? grp.name : gid}.`;
        renderGroupManagement(true);
        renderUI();
      };
    });
  }

  $('btnCreateGroup').onclick = async () => {
    const name = $('txtGroupName').value.trim();
    const arrangement = $('selGroupArr').value;
    const member_ids = Array.from($('groupMemberChecks').querySelectorAll('.gc-mem:checked')).map(el => el.value);
    if (!name) { $('groupStatus').textContent = 'Enter a group name.'; return; }
    if (!member_ids.length) { $('groupStatus').textContent = 'Select at least one strand.'; return; }
    const res = await api('./api/groups', { name, arrangement, member_ids });
    if (res.error) { $('groupStatus').textContent = res.error; return; }
    if (res.groups) groups = res.groups;
    if (res.group && res.group.id) selectedId = 'group:' + res.group.id;
    $('txtGroupName').value = '';
    $('groupStatus').textContent = `Created ${res.group ? res.group.name : name} (${res.group ? res.group.led_count : 0} LEDs).`;
    renderGroupManagement(true);
    renderUI();
  };

  // Sample displayed output only while the virtual strand is in view.
  let previewRequest = null;
  function updateVirtualPreview() {
    const d = currentDev();
    const canvas = $('virtualStrip');
    const show = d?.driver === 'virtual' && !document.hidden && $('tab-control').classList.contains('active');
    const id = show ? d.id : null;
    const width = show ? capabilities(d).pixel_count : 0;
    if (!show && !previewRequest) return;
    if (id === previewRequest?.id && width === previewRequest.width) return;
    previewRequest?.cancel();
    previewRequest = null;
    canvas.hidden = true;
    if (!show) return;

    const controller = new AbortController();
    const ctx = canvas.getContext('2d');
    canvas.width = width;
    let timer;
    previewRequest = { id, width, cancel() { clearTimeout(timer); controller.abort(); } };

    async function sample() {
      try {
        const response = await fetch(relUrl(`${targetApiBase(d)}/frame`), { signal: controller.signal });
        const frame = await response.json();
        if (controller.signal.aborted) return;
        if (!response.ok || frame.id !== id || frame.pixels?.length !== canvas.width) {
          canvas.hidden = true;
        } else {
          const image = ctx.createImageData(canvas.width, 1);
          frame.pixels.forEach((rgb, i) => image.data.set([...rgb, 255], i * 4));
          ctx.putImageData(image, 0, 0);
          canvas.hidden = false;
        }
      } catch {
        if (!controller.signal.aborted) canvas.hidden = true;
      }
      if (!controller.signal.aborted) timer = setTimeout(sample, 250);
    }
    sample();
  }

  document.addEventListener('visibilitychange', updateVirtualPreview);

  function renderDeviceControls(d) {
    const caps = capabilities(d);
    const bounds = caps.kelvin_range;
    $('solidTitle').textContent = bounds ? 'Solid Color & White' : 'Solid Color';
    $('solidDescription').textContent = d?.driver && d.driver !== 'h6870' ? deviceLabel(d)
      : d ? `${caps.pixel_count ?? 0} logical pixels` : 'Select a strand or group to control its color';
    $('whiteControls').hidden = !bounds;
    if (bounds) {
      const slider = $('rngKelvin');
      [slider.min, slider.max] = bounds;
      slider.step = bounds.every(k => k % 100 === 0) ? 100 : 1;
      slider.value = d.kelvin || 2700;
      $('lblKelvin').textContent = slider.value + 'K';
      document.querySelectorAll('.kelvin-quick').forEach(btn => {
        btn.disabled = +btn.dataset.k < bounds[0] || +btn.dataset.k > bounds[1];
      });
    }

    const scenes = document.querySelector('.tab[data-tab="scenes"]');
    scenes.hidden = !caps.onboard_scenes;
    if (inventoryReady && scenes.hidden && scenes.classList.contains('active')) switchTab('control');
    const canScan = caps.calibration_pixel_count > 0;
    $('mapGrid').hidden = !caps.pixel_count;
    $('mapGrid').classList.toggle('without-scanner', !canScan && !d?.layout_revision);
    $('btnColorMode').hidden = Boolean(d?.layout_revision);
    $('scannerCard').hidden = !canScan;
    const liveControls = $('btnLiveStart').closest('.scan-hero');
    const tripodOnly = canScan && (caps.calibration_pixel_count < 6 || caps.pixel_count < 10);
    if (tripodOnly && !liveControls.hidden) {
      $('scannerCard').querySelector('.legacy-mapper').open = true;
    }
    liveControls.hidden = tripodOnly;
    $('btnScanReplay').hidden = !canScan || tripodOnly;
    $('btnUseCone').hidden = !canScan;
    $('btnUseCone').textContent = layoutLabel(d) ? 'Restore driver layout' : 'Revert to Cone Spiral';
    if (!canScan && video.srcObject) {
      if (isCapturing) captureAborted = true;
      video.srcObject.getTracks().forEach(track => track.stop());
      video.srcObject = null;
      cameraReady = false;
      $('btnCapture').disabled = true;
    }
    updateVirtualPreview();
  }

  function renderUI() {
    renderWsPill();
    const sel = $('devSelect');
    const prev = selectedId || sel.value;
    let optsHtml = '';
    if (groups.length) {
      optsHtml += '<optgroup label="Unified 3D Canvases">' +
        groups.map(g => `<option value="group:${esc(g.id)}">${esc(g.name)} (${g.led_count || 0} LEDs)</option>`).join('') +
        '</optgroup>';
    }
    if (devices.length) {
      optsHtml += (groups.length ? '<optgroup label="Individual Strands">' : '') +
        devices.map(d => `<option value="${esc(d.id)}">${esc(d.name)} (${esc(deviceLabel(d))})</option>`).join('') +
        (groups.length ? '</optgroup>' : '');
    }
    sel.innerHTML = optsHtml || '<option value="">No device found</option>';
    const validIds = new Set([...devices.map(d => d.id), ...groups.map(g => 'group:' + g.id)]);
    if (validIds.size) {
      selectedId = validIds.has(prev) ? prev : (devices[0] ? devices[0].id : 'group:' + groups[0].id);
      sel.value = selectedId;
    } else if (inventoryReady) {
      selectedId = null;
    }

    const d = currentDev();
    lightCommands.updateTargets([...devices, ...groups].map(targetApiBase));
    renderStrandStrip();
    renderStrandManagement();
    renderGroupManagement();
    renderDiagnostics(d);
    renderDeviceControls(d);
    $('btnDesTree').disabled = !d?.on;
    const stopDesigner = !d?.on && desSendToTree;
    if (stopDesigner) desSendToTree = false;
    const targetChanged = syncMapTarget(d);
    if (targetChanged || stopDesigner) pushDesignerConfig();
    updateDesTreeBtn();

    if (!d) {
      $('ownerLabel').textContent = setupHint();
      $('ownerPill').className = 'owner-pill';
      $('ownerDot').className = 'dot warn';
      $('btnPowerToggle').classList.remove('on');
      $('btnPowerToggle').setAttribute('aria-pressed', 'false');
      $('powerLabel').textContent = 'OFF';
      $('btnStopEffect').disabled = true;
      $('btnExitScene').disabled = true;
      return;
    }

    // Power & Master Brightness in Global Hardware Bar
    $('btnPowerToggle').classList.toggle('on', !!d.on);
    $('btnPowerToggle').setAttribute('aria-pressed', d.on ? 'true' : 'false');
    $('powerLabel').textContent = d.on ? 'ON' : 'OFF';
    $('rngBri').value = d.brightness;
    $('lblBri').textContent = d.brightness + '%';

    // Active Owner Pill (Single-Owner FrameArbiter Mental Model)
    const modeMap = {
      off: { text: 'Idle · Power OFF', cls: '', dot: '' },
      color: { text: `Static · Solid RGB`, cls: 'active', dot: 'accent' },
      white: { text: `Static · White ${d.kelvin || 2700}K`, cls: 'active', dot: 'accent' },
      scene: { text: `Onboard Scene · ${d.effect || ''}`, cls: 'active', dot: 'accent' },
      stream: { text: `3D Stream · ${d.effect || ''}`, cls: 'active', dot: 'accent' },
      music: { text: `Audio Live · ${d.music_visualizer || d.effect || ''}`, cls: 'live-audio', dot: 'ok' },
      ddp: { text: `WLED / DDP Live · ${d.ddp_fps} FPS`, cls: 'live-ddp', dot: 'warn' },
      mapper: { text: 'Camera calibration', cls: 'live-audio', dot: 'ok' },
      designer: { text: `Designer Preview · ${d.effect || 'Live'}`, cls: 'live-audio', dot: 'ok' },
    };
    const mInfo = modeMap[d.mode] || { text: d.mode, cls: '', dot: '' };
    $('ownerLabel').textContent = mInfo.text;
    $('ownerPill').className = 'owner-pill' + (mInfo.cls ? ' ' + mInfo.cls : '');
    $('ownerDot').className = 'dot' + (mInfo.dot ? ' ' + mInfo.dot : '');

    const hasStoppable = d.on && (d.mode === 'scene' || d.mode === 'stream' || d.mode === 'designer');
    $('btnStopEffect').disabled = !hasStoppable;
    $('btnExitScene').disabled = !(d.on && d.mode === 'scene');

    // Compact Health Pills
    const isCamMap = d.kind === 'unified_group'
      ? (d.arrangement === 'joint_camera_map' && d.has_joint_camera_map)
      : !!d.has_camera_map;
    const arrShort = {
      stacked: 'Stacked',
      interleaved: 'Interleaved',
      side_by_side: 'Side-by-Side',
      joint_camera_map: 'Joint 3D',
    };
    const mapBadgeText = d.kind === 'unified_group'
      ? `${d.led_count || 0} LEDs · ${isCamMap ? 'Joint 3D' : (arrShort[d.arrangement] || 'Unified')}`
      : (isCamMap ? 'Camera 3D' : layoutLabel(d) || 'Cone 3D');
    $('pillMapText').textContent = mapBadgeText;
    $('pillMap').className = 'pill-btn' + (isCamMap || d.kind === 'unified_group' ? ' live' : '');
    $('pillMapDot').className = 'dot' + (isCamMap || d.kind === 'unified_group' ? ' ok' : '');
    if ($('desGeoTag')) $('desGeoTag').textContent = mapBadgeText;

    if (sendspinState.streaming) {
      $('pillMaText').textContent = 'Sendspin LIVE';
      $('pillMa').className = 'pill-btn live';
      $('pillMaDot').className = 'dot ok';
    } else if (sendspinState.connected) {
      $('pillMaText').textContent = sendspinState.paired ? 'Sendspin Ready' : 'Sendspin Unpaired';
      $('pillMa').className = 'pill-btn' + (sendspinState.paired ? ' live' : ' warn');
      $('pillMaDot').className = 'dot' + (sendspinState.paired ? ' ok' : ' warn');
    } else {
      $('pillMaText').textContent = sendspinState.enabled === false ? 'Sendspin Off' : 'Sendspin Idle';
      $('pillMa').className = 'pill-btn';
      $('pillMaDot').className = 'dot';
    }

    if (d.ddp_fps > 0) {
      $('pillWledText').textContent = `DDP ${d.ddp_fps} FPS`;
      $('pillWled').className = 'pill-btn warn';
      $('pillWledDot').className = 'dot warn';
    } else if (wledState.audiosync_streaming) {
      $('pillWledText').textContent = 'WLED AudioSync';
      $('pillWled').className = 'pill-btn live';
      $('pillWledDot').className = 'dot ok';
    } else if (wledState.enabled) {
      $('pillWledText').textContent = `WLED :${wledState.http_port || 80}`;
      $('pillWled').className = 'pill-btn live';
      $('pillWledDot').className = 'dot ok';
    } else {
      $('pillWledText').textContent = d.ddp_enabled ? 'DDP :4048' : 'WLED Off';
      $('pillWled').className = 'pill-btn';
      $('pillWledDot').className = 'dot';
    }

    // Solid RGB & Kelvin & Speed/FPS
    const hex = rgbToHex(d.rgb);
    $('colSolid').value = hex;
    $('lblHex').textContent = hex.toUpperCase();
    $('rngSpeed').value = d.speed;
    $('lblSpeed').textContent = d.speed;
    if (!yawDragging) {
      const yaw = Math.round(Number(d.front_yaw_deg || 0));
      $('rngYaw').value = yaw;
      $('lblYaw').textContent = (yaw > 0 ? '+' : '') + yaw + '°';
    }
    $('rngFps').value = d.stream_fps;
    $('lblFps').textContent = d.stream_fps + ' FPS';

    // Live speech active badge on Talk card
    const talkBadge = $('talkStatusBadge');
    if (talkBadge) {
      if (d.speech_active) {
        talkBadge.style.display = 'inline-flex';
        talkBadge.textContent = d.speech_mood ? `Speaking (${d.speech_mood})...` : 'Speaking...';
      } else {
        talkBadge.style.display = 'none';
      }
    }

    // Palettes with Color Dots
    const palList = palettes.length ? palettes : (d.palettes || []);
    $('paletteChips').innerHTML = palList.map(p => {
      const active = d.palette === p && (!d.custom_colors || !d.custom_colors.length);
      return `<button type="button" class="pal-chip ${active ? 'selected' : ''}" data-pal="${esc(p)}">${paletteDotsHtml(p)}<span>${esc(p)}</span></button>`;
    }).join('');
    $('paletteChips').querySelectorAll('button').forEach(b => {
      b.onclick = () => sendCmd({ palette: b.dataset.pal });
    });

    // 3D & 2D Streams Grid
    const streams = streamEffects.length ? streamEffects : (d.stream_effects || []);
    $('streamChips').innerHTML = streams.map(e => {
      const isSel = d.mode === 'stream' && d.effect === e;
      const isCust = customPresetNames.has(e);
      return `<button type="button" class="effect-btn ${isSel ? 'selected' : ''}" data-eff="${esc(e)}">
        <span>${esc(e)}</span>
        <span class="row" style="gap:4px;flex-wrap:nowrap">${isCust ? '<span class="custom-tag">Custom</span>' : ''}<span class="eff-dot"></span></span>
      </button>`;
    }).join('');
    $('streamChips').querySelectorAll('button').forEach(b => {
      b.onclick = () => sendCmd({ effect: b.dataset.eff });
    });

    // Music & External Sync
    const syncSrc = d.sync_source || (d.music_sync_enabled ? 'sendspin' : (d.ddp_enabled ? 'wled_ddp' : 'off'));
    $('syncSourceGroup').querySelectorAll('button').forEach(b => {
      b.classList.toggle('selected', b.dataset.src === syncSrc);
    });
    const hints = d.kind === 'unified_group' ? {
      sendspin_targets: 'Play via the group display or a space. Member devices control which streams they accept.',
      off: 'Unified music is off for this group. Strands can still follow other groups or direct inputs, including DDP. Turn Live Sync off on each strand to block automatic input.',
      sendspin: 'This group uses Sendspin first, then WLED AudioSync. Each strand must also allow the input. DDP goes directly to each strand.',
      wled_ddp: 'This group uses WLED AudioSync on eligible strands. Direct Sendspin and DDP follow each strand’s own Live Sync setting.',
    } : {
      sendspin_targets: 'Follow Sendspin through a display or space. Ignore automatic whole-engine music, WLED and DDP.',
      off: 'This strand ignores automatic music and pixel streams, including group music. Explicit speech and calibration still work.',
      sendspin: 'Sendspin (clock-synced audio + album art) takes priority for 3D visualizers. WLED AudioSync & DDP still work whenever Sendspin is idle.',
      wled_ddp: 'Sendspin paused. Driven by WLED AudioSync (UDP 11988) or external DDP pixel passthrough (UDP 4048 from LedFx / xLights).',
    };
    $('syncSourceHint').textContent = hints[syncSrc] || '';

    const hasPairToken = !!(sendspinState.pairing_available || sendspinState.pairing_token);
    const showPair = hasPairToken && !sendspinState.paired;
    $('maPairBox').style.display = (syncSrc === 'sendspin' && showPair) ? 'flex' : 'none';
    if (sendspinState.paired || !hasPairToken) {
      cachedPairingToken = '';
      $('txtPairToken').value = '';
    } else if (sendspinState.pairing_token) {
      cachedPairingToken = sendspinState.pairing_token;
      $('txtPairToken').value = cachedPairingToken;
    } else if (syncSrc === 'sendspin' && showPair) {
      if (cachedPairingToken) {
        $('txtPairToken').value = cachedPairingToken;
      } else if (!pairingTokenLoading) {
        pairingTokenLoading = true;
        api('./api/sendspin').then(res => {
          const tok = res?.sendspin?.pairing_token || '';
          if (tok && !sendspinState.paired) {
            cachedPairingToken = tok;
            $('txtPairToken').value = tok;
          }
        }).catch(() => {}).finally(() => { pairingTokenLoading = false; });
      }
    }
    if (sendspinState.client_name) $('pairClientName').textContent = sendspinState.client_name;

    const showWledBox = syncSrc === 'wled_ddp' || d.ddp_fps > 0 || wledState.audiosync_streaming;
    $('wledPanel').style.display = showWledBox ? 'block' : 'none';
    const wPort = wledState.http_port || 80;
    let wledLive = 'Idle — ready for WLED AudioSync (UDP 11988) or DDP pixel passthrough (UDP 4048)';
    let wledBoxCls = 'info-box';
    if (d.ddp_fps > 0) {
      wledLive = `<strong>External DDP Passthrough LIVE (${d.ddp_fps} FPS)</strong> — external app is rendering raw pixels`;
      wledBoxCls = 'info-box warn';
    } else if (wledState.audiosync_streaming) {
      wledLive = `<strong>WLED AudioSync V2 LIVE (UDP ${wledState.audiosync_port || 11988})</strong> — rendering through 3D visualizers below`;
      wledBoxCls = 'info-box ok';
    }
    $('wledInfoBox').className = wledBoxCls;
    $('wledInfoBox').innerHTML = `<strong>Virtual WLED Online</strong> (HTTP <code>:${wPort}/json</code>${wledState.mdns_active ? ' · mDNS' : ''})<br>${wledLive}`;

    const np = [sendspinState.artist, sendspinState.title].filter(Boolean).join(' — ');
    $('maNowPlayingBar').style.display = np ? 'flex' : 'none';
    $('maNowPlaying').textContent = np;
    const albCols = Array.isArray(sendspinState.album_colors) ? sendspinState.album_colors : [];
    $('maAlbumSwatches').innerHTML = albCols.slice(0, 5).map(c =>
      `<i style="background:${rgbToHex(c)};width:10px;height:10px"></i>`
    ).join('');

    $('ddpBypassNote').style.display = d.ddp_fps > 0 ? 'block' : 'none';
    $('audioVizPanel').style.display = syncSrc === 'off' ? 'none' : 'block';
    $('audioVizPanel').style.opacity = d.ddp_fps > 0 ? '0.52' : '1';
    $('sendspinPanel').style.display = syncSrc === 'sendspin' ? 'block' : 'none';

    const sens = typeof d.music_sensitivity === 'number' ? d.music_sensitivity : 100;
    $('rngMaSens').value = sens;
    $('lblMaSens').textContent = sens + '%';
    const smooth = typeof d.music_smoothing === 'number' ? d.music_smoothing : 35;
    $('rngMaSmooth').value = smooth;
    $('lblMaSmooth').textContent = smooth + '%';
    if (typeof sendspinState.latency_ms === 'number') {
      $('rngLatency').value = sendspinState.latency_ms;
      $('lblLatency').textContent = sendspinState.latency_ms + ' ms';
    }

    const visList = musicVisualizers.length ? musicVisualizers : (d.music_visualizers || []);
    $('musicChips').innerHTML = visList.map(v => {
      const isSel = d.music_visualizer === v;
      const isCust = customPresetNames.has(v);
      return `<button type="button" class="effect-btn ${isSel ? 'selected' : ''}" data-vis="${esc(v)}">
        <span>${esc(v)}</span>
        <span class="row" style="gap:4px;flex-wrap:nowrap">${isCust ? '<span class="custom-tag">Custom</span>' : ''}<span class="eff-dot"></span></span>
      </button>`;
    }).join('');
    $('musicChips').querySelectorAll('button').forEach(b => {
      b.onclick = () => sendCmd({ music_visualizer: b.dataset.vis });
    });

    // Update type=5 scene studio hint
    const activeSceneObj = d.mode === 'scene' ? allScenes.find(s => s.label === d.effect) : null;
    const studioEl = $('paletteStudio');
    if (activeSceneObj && activeSceneObj.customizable) {
      studioEl.classList.add('active-type5');
      $('type5Status').textContent = `Applying to active scene: ${activeSceneObj.name}`;
    } else if (activeSceneObj) {
      studioEl.classList.remove('active-type5');
      $('type5Status').textContent = `${activeSceneObj.name} uses fixed firmware colors — pick any Colorable scene to override.`;
    } else {
      studioEl.classList.remove('active-type5');
      $('type5Status').textContent = 'Select any scene marked Colorable to apply custom 3-color overrides.';
    }

    renderScenes();
  }

  // ---------- Scenes Tab ----------
  function renderCategoryPills(cats) {
    const activeCat = $('sceneCat').value;
    const all = ['', ...cats];
    $('sceneCatPills').innerHTML = all.map(c =>
      `<button type="button" class="chip mini-btn ${activeCat === c ? 'selected' : ''}" data-cat="${esc(c)}">${c ? esc(c) : 'All'}</button>`
    ).join('');
    $('sceneCatPills').querySelectorAll('button').forEach(b => {
      b.onclick = () => {
        $('sceneCat').value = b.dataset.cat;
        renderCategoryPills(cats);
        renderScenes();
      };
    });
  }

  let sceneCategories = [];

  function renderScenes() {
    const q = $('sceneSearch').value.trim().toLowerCase();
    $('btnClearSearch').classList.toggle('visible', q.length > 0);
    const cat = $('sceneCat').value;
    const custOnly = $('chkCustomOnly').checked;
    const d = currentDev();
    const active = d && d.mode === 'scene' ? d.effect : '';

    const filtered = allScenes.filter(s =>
      (!cat || s.category === cat) &&
      (!custOnly || s.customizable) &&
      (!q || s.name.toLowerCase().includes(q) || s.category.toLowerCase().includes(q) || String(s.code).includes(q))
    );

    $('sceneCountBadge').textContent = filtered.length === allScenes.length
      ? `${allScenes.length} scenes`
      : `${filtered.length} of ${allScenes.length}`;
    if (allScenes.length) $('tabSceneCount').textContent = String(allScenes.length);

    if (!filtered.length) {
      $('sceneList').innerHTML = '<div class="info-box" style="grid-column:1/-1">No scenes match your current filter.</div>';
      return;
    }

    $('sceneList').innerHTML = filtered.map(s => `
      <button type="button" class="scene-btn ${active === s.label ? 'selected' : ''}" data-label="${esc(s.label)}">
        <div class="scene-top">
          <span class="scene-name">${esc(s.name)}</span>
          ${s.customizable ? '<span class="scene-badge-custom">Colorable</span>' : ''}
        </div>
        <div class="scene-meta">
          <span>${esc(s.category)}</span>
          <span class="scene-code">#${s.code}</span>
        </div>
      </button>
    `).join('');

    $('sceneList').querySelectorAll('button').forEach(b => {
      b.onclick = () => sendCmd({ scene: b.dataset.label });
    });
  }

  // ---------- Wire Global & Control Events ----------
  $('devSelect').onchange = e => selectStrand(e.target.value);

  async function discover(filter) {
    const error = $('discoveryError');
    error.hidden = true;
    $('btnDiscover').disabled = $('btnScanDriver').disabled = true;
    try {
      const r = await api('./api/discover', filter);
      if (r.error || !Array.isArray(r.devices)) throw new Error(r.error || 'Discovery failed.');
      devices = r.devices;
      renderUI();
    } catch (e) {
      error.textContent = e.message;
      error.hidden = false;
    } finally {
      $('btnDiscover').disabled = $('btnScanDriver').disabled = false;
    }
  }
  $('btnDiscover').onclick = () => discover({});
  $('btnScanDriver').onclick = () => discover({ driver: $('addDriver').value });

  $('btnPowerToggle').onclick = () => {
    const d = currentDev();
    if (!d) return;
    sendCmd({ on: !d.on });
  };
  $('btnOn').onclick = () => sendCmd({ on: true });
  $('btnOff').onclick = () => sendCmd({ on: false });

  $('btnStopEffect').onclick = () => {
    const d = currentDev();
    if (d && d.mode === 'designer' && desSendToTree) {
      desSendToTree = false;
      updateDesTreeBtn();
      pushDesignerConfig();
    } else {
      sendCmd({ stop_effect: true });
    }
  };
  $('btnExitScene').onclick = () => sendCmd({ stop_effect: true });

  $('rngBri').oninput = e => { $('lblBri').textContent = e.target.value + '%'; };
  $('rngBri').onchange = e => sendCmd({ brightness: +e.target.value });

  $('colSolid').oninput = e => { $('lblHex').textContent = e.target.value.toUpperCase(); };
  $('colSolid').onchange = e => sendCmd({ rgb: hexToRgb(e.target.value) });
  $('btnSolid').onclick = () => sendCmd({ rgb: hexToRgb($('colSolid').value) });

  $('rngKelvin').oninput = e => { $('lblKelvin').textContent = e.target.value + 'K'; };
  $('btnWhite').onclick = () => sendCmd({ kelvin: +$('rngKelvin').value });
  document.querySelectorAll('.kelvin-quick').forEach(b => {
    b.onclick = () => {
      const k = +b.dataset.k;
      $('rngKelvin').value = k;
      $('lblKelvin').textContent = k + 'K';
      sendCmd({ kelvin: k });
    };
  });

  $('rngSpeed').oninput = e => { $('lblSpeed').textContent = e.target.value; };
  $('rngSpeed').onchange = e => sendCmd({ speed: +e.target.value });
  const fmtYaw = v => (v > 0 ? '+' : '') + v + '°';
  const rngYaw = $('rngYaw');
  const endYawDrag = () => { yawDragging = false; };
  rngYaw.onpointerdown = e => {
    yawDragging = true;
    try { rngYaw.setPointerCapture(e.pointerId); } catch {}
  };
  rngYaw.onpointerup = endYawDrag;
  rngYaw.onpointercancel = endYawDrag;
  rngYaw.onblur = endYawDrag;
  window.addEventListener('pointerup', endYawDrag);
  window.addEventListener('pointercancel', endYawDrag);
  rngYaw.oninput = e => {
    const v = +e.target.value;
    $('lblYaw').textContent = fmtYaw(v);
    yawPending = v;
    yawTargetBase = targetApiBase(currentDev());
    if (!yawTimer) yawTimer = setTimeout(flushYaw, 75);
  };
  rngYaw.onchange = e => {
    yawDragging = false;
    yawPending = +e.target.value;
    yawTargetBase = targetApiBase(currentDev());
    flushYaw();
  };
  $('lblYaw').onclick = () => {
    yawDragging = false;
    rngYaw.value = 0;
    $('lblYaw').textContent = '0°';
    yawPending = 0;
    yawTargetBase = targetApiBase(currentDev());
    flushYaw();
  };
  $('rngFps').oninput = e => { $('lblFps').textContent = e.target.value + ' FPS'; };
  $('rngFps').onchange = e => sendCmd({ stream_fps: +e.target.value });

  $('syncSourceGroup').querySelectorAll('button').forEach(b => {
    b.onclick = () => sendCmd({ sync_source: b.dataset.src });
  });

  $('rngMaSens').oninput = e => { $('lblMaSens').textContent = e.target.value + '%'; };
  $('rngMaSens').onchange = e => sendCmd({ music_sensitivity: +e.target.value });
  $('rngMaSmooth').oninput = e => { $('lblMaSmooth').textContent = e.target.value + '%'; };
  $('rngMaSmooth').onchange = e => sendCmd({ music_smoothing: +e.target.value });
  $('rngLatency').oninput = e => { $('lblLatency').textContent = e.target.value + ' ms'; };
  $('rngLatency').onchange = e => api('./api/sendspin', { latency_ms: +e.target.value });

  $('btnCopyToken').onclick = async () => {
    const inp = $('txtPairToken');
    inp.select();
    try { await navigator.clipboard.writeText(inp.value); } catch { document.execCommand('copy'); }
    $('btnCopyToken').textContent = 'Copied!';
    setTimeout(() => { $('btnCopyToken').textContent = 'Copy Token'; }, 1500);
  };
  $('btnReconnectMa').onclick = () => api('./api/sendspin', { reconnect: true });

  // ---------- Make the Tree Talk (HA TTS + Music Assistant) ----------
  const MOOD_LABELS = {
    cheerful: 'Cheerful',
    santa: 'Santa',
    mischievous: 'Mischievous',
    surprised: 'Surprised',
    sleepy: 'Sleepy',
  };

  function renderTalkMoods() {
    const moods = speechOptions.moods || ['cheerful', 'santa', 'mischievous', 'surprised', 'sleepy'];
    $('talkMoodChips').innerHTML = moods.map(m =>
      `<button type="button" class="chip mini-btn ${talkMood === m ? 'selected' : ''}" data-mood="${esc(m)}">${esc(MOOD_LABELS[m] || m)}</button>`
    ).join('');
    $('talkMoodChips').querySelectorAll('button').forEach(b => {
      b.onclick = () => {
        talkMoodEdited = true;
        talkMood = b.dataset.mood;
        renderTalkMoods();
      };
    });
  }

  function updateTalkSpeakerHint() {
    const sel = $('selTalkSpeaker');
    const hint = $('talkHint');
    if (!speechOptions.available) {
      hint.textContent = speechOptions.error || 'Home Assistant API not available in standalone mode. Use the govee_h6870.speak service in Home Assistant.';
      return;
    }
    const chosen = (speechOptions.media_players || []).find(p => p.entity_id === sel.value);
    if (chosen && chosen.is_ma && !chosen.is_group) {
      hint.textContent = 'Tip: pick a Music Assistant Sync Group (e.g. Main Floor) instead of a solo speaker so the tree stays synced.';
    } else if (chosen && chosen.is_ma && chosen.is_group) {
      hint.textContent = 'Synced via Music Assistant announcement overlay — preserves your active music queue.';
    } else {
      hint.textContent = '';
    }
  }

  function showSpeechOptionsError(message) {
    speechOptions = { ...speechOptions, available: false, error: message };
    const speaker = $('selTalkSpeaker');
    const voice = $('selTalkTts');
    if (!speaker.value) speaker.replaceChildren(new Option('Speakers unavailable', ''));
    if (!voice.value) voice.replaceChildren(new Option('TTS voices unavailable', ''));
    updateTalkControls();
    updateTalkSpeakerHint();
  }

  async function loadSpeechOptions() {
    const request = ++speechOptionsRequest;
    try {
      const data = await api('./api/speech/options');
      if (request !== speechOptionsRequest) return;
      if (data.error) {
        showSpeechOptionsError(data.error);
        return;
      }
      speechOptions = data;
      const prefs = data.prefs || {};
      if (!talkMoodEdited && prefs.mood && (data.moods || []).includes(prefs.mood)) talkMood = prefs.mood;
      renderTalkMoods();

      const selSpk = $('selTalkSpeaker');
      const selectedSpeaker = selSpk.value;
      const players = data.media_players || [];
      if (!players.length) {
        selSpk.innerHTML = '<option value="">No speakers found</option>';
      } else {
        selSpk.innerHTML = players.map(p => {
          const tag = p.is_ma && p.is_group ? ' (MA Sync Group)' : (p.is_ma ? ' (MA Player)' : '');
          return `<option value="${esc(p.entity_id)}">${esc(p.name + tag)}</option>`;
        }).join('');
        if (players.some(p => p.entity_id === selectedSpeaker)) {
          selSpk.value = selectedSpeaker;
        } else if (prefs.media_player_entity_id && players.some(p => p.entity_id === prefs.media_player_entity_id)) {
          selSpk.value = prefs.media_player_entity_id;
        }
      }

      const selTts = $('selTalkTts');
      const selectedVoice = selTts.value;
      const engines = data.tts_entities || [];
      if (!engines.length) {
        selTts.innerHTML = '<option value="">No HA TTS voices found</option>';
      } else {
        selTts.innerHTML = engines.map(t => `<option value="${esc(t.entity_id)}">${esc(t.name)}</option>`).join('');
        if (engines.some(t => t.entity_id === selectedVoice)) {
          selTts.value = selectedVoice;
        } else if (prefs.tts_entity_id && engines.some(t => t.entity_id === prefs.tts_entity_id)) {
          selTts.value = prefs.tts_entity_id;
        }
      }

      if (!talkChimeEdited && typeof prefs.use_pre_announce === 'boolean') {
        $('chkTalkNoChime').checked = !prefs.use_pre_announce;
      }
      updateTalkControls();
      updateTalkSpeakerHint();
    } catch (e) {
      if (request !== speechOptionsRequest) return;
      showSpeechOptionsError('Could not load HA speakers or voices. ' + e.message);
    }
  }

  function canSpeak() {
    return Boolean(
      speechOptions.available
      && $('selTalkSpeaker')?.value
      && $('selTalkTts')?.value
    );
  }
  function updateTalkControls() {
    const enabled = !talkBusy && canSpeak();
    if ($('btnTalkSpeak')) $('btnTalkSpeak').disabled = !enabled;
    document.querySelectorAll('.talk-quick').forEach(b => { b.disabled = !enabled; });
  }

  async function triggerTreeSpeak(overrideMsg, overrideMood) {
    if (talkBusy || !canSpeak()) return;
    const msg = (overrideMsg !== undefined ? overrideMsg : $('txtTalkMsg').value).trim();
    if (!msg) return;
    const mood = overrideMood || talkMood;
    if (overrideMood) {
      talkMoodEdited = true;
      talkMood = overrideMood;
      renderTalkMoods();
    }
    const btn = $('btnTalkSpeak');
    const hint = $('talkHint');
    talkBusy = true;
    updateTalkControls();
    btn.textContent = 'Speaking...';
    hint.textContent = '';
    try {
      const res = await api('./api/speech/say', {
        target_id: selectedId || '',
        message: msg,
        mood,
        media_player_entity_id: $('selTalkSpeaker').value,
        tts_entity_id: $('selTalkTts').value,
        use_pre_announce: !$('chkTalkNoChime').checked,
      });
      if (!res || res.error) {
        throw new Error((res && res.error) || 'Speech request failed');
      }
      hint.textContent = `Sent via ${res.method || 'HA TTS'} (${MOOD_LABELS[mood] || mood} mood).`;
    } catch (e) {
      hint.textContent = 'Speak failed: ' + e.message;
    } finally {
      talkBusy = false;
      btn.textContent = 'Speak';
      updateTalkControls();
    }
  }

  $('btnTalkSpeak').onclick = () => triggerTreeSpeak();
  $('txtTalkMsg').onkeydown = e => {
    if (e.key === 'Enter') {
      e.preventDefault();
      if (!talkBusy && canSpeak()) triggerTreeSpeak();
    }
  };
  $('selTalkSpeaker').onchange = () => { updateTalkControls(); updateTalkSpeakerHint(); };
  $('selTalkTts').onchange = updateTalkControls;
  $('chkTalkNoChime').onchange = () => { talkChimeEdited = true; };
  $('btnTalkRefresh').onclick = loadSpeechOptions;
  document.querySelectorAll('.talk-quick').forEach(b => {
    b.onclick = () => {
      if (talkBusy || !canSpeak()) return;
      $('txtTalkMsg').value = b.dataset.msg;
      triggerTreeSpeak(b.dataset.msg, b.dataset.mood);
    };
  });
  updateTalkControls();
  renderTalkMoods();

  $('sceneSearch').oninput = renderScenes;
  $('btnClearSearch').onclick = () => { $('sceneSearch').value = ''; renderScenes(); $('sceneSearch').focus(); };
  $('sceneCat').onchange = () => { renderCategoryPills(sceneCategories); renderScenes(); };
  $('chkCustomOnly').onchange = renderScenes;
  $('btnApplyCustomPal').onclick = () => sendCmd({ custom_colors: [$('cp1').value, $('cp2').value, $('cp3').value] });
  $('btnClearCustomPal').onclick = () => sendCmd({ palette: 'Default' });

  const driverSetup = createDriverSetup({
    post: api,
    registered(result) {
      devices = result.devices;
      if (result.device.id !== selectedId) selectStrand(result.device.id);
      else renderUI();
    },
  });

  // ---------- Main WebSocket Connection ----------
  function syncCustomPresetNames(list) {
    customPresetNames = new Set((list || []).map(p => p.name));
  }

  function deviceCatalogKey(d) {
    if (!d) return '';
    return JSON.stringify([
      d.id, d.name, d.display_type, d.reverse, d.layout_revision,
      d.turns, d.top_down, d.has_camera_map, capabilities(d).pixel_count,
    ]);
  }

  function groupCatalogKey(g) {
    if (!g) return '';
    return JSON.stringify([
      g.id, g.name, g.member_ids, g.arrangement, g.offsets, g.has_joint_camera_map,
    ]);
  }

  function connectWS() {
    const ws = new WebSocket(relWsUrl('./ws'));
    ws.onopen = () => { wsConnected = true; renderWsPill(); };
    ws.onmessage = ev => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === 'snapshot') {
        spaces.refreshPlayback();
        driverSetup.update(msg.drivers, true);
        if (msg.version) engineInfo.version = msg.version;
        devices = msg.devices || [];
        groups = msg.groups || [];
        inventoryReady = true;
        streamEffects = msg.stream_effects || [];
        musicVisualizers = msg.music_visualizers || [];
        sendspinState = msg.sendspin || {};
        wledState = msg.wled || {};
        palettes = msg.palettes || [];
        if (msg.custom_presets) {
          syncCustomPresetNames(msg.custom_presets);
          desSavedPresets = msg.custom_presets;
          renderDesPresetPicker();
        }
        renderUI();
        displays.changed();
      } else if ((msg.type === 'sendspin_status' || msg.type === 'music_status') && msg.sendspin) {
        sendspinState = msg.sendspin;
        renderUI();
      } else if (msg.type === 'wled_status' && msg.wled) {
        wledState = msg.wled;
        renderUI();
      } else if (msg.type === 'presets_update' || msg.type === 'presets_updated') {
        if (msg.stream_effects) streamEffects = msg.stream_effects;
        if (msg.music_visualizers) musicVisualizers = msg.music_visualizers;
        if (msg.presets) {
          syncCustomPresetNames(msg.presets);
          desSavedPresets = msg.presets;
          renderDesPresetPicker();
        }
        renderUI();
      } else if (msg.type === 'displays_update') {
        displays.changed(msg.revision);
        spaces.changed('display_revision', msg.revision);
      } else if (msg.type === 'spaces_update') {
        spaces.changed('revision', msg.revision);
      } else if (msg.type === 'space_playback_update') {
        spaces.refreshPlayback();
      } else if (msg.type === 'groups_update' && Array.isArray(msg.groups)) {
        groups = msg.groups;
        if (isGroupSelected() && !groups.some(g => 'group:' + g.id === selectedId)) {
          selectedId = devices[0] ? devices[0].id : null;
        }
        renderGroupManagement(true);
        renderUI();
        displays.changed();
      } else if (msg.type === 'group_update' && msg.group) {
        const idx = groups.findIndex(g => g.id === msg.group.id);
        const prev = idx >= 0 ? groups[idx] : null;
        if (idx >= 0) groups[idx] = msg.group;
        else groups.push(msg.group);
        renderUI();
        if (groupCatalogKey(prev) !== groupCatalogKey(msg.group)) displays.changed();
      } else if (msg.type === 'devices_update' && Array.isArray(msg.devices)) {
        devices = msg.devices;
        if (!isGroupSelected() && selectedId && !devices.some(d => d.id === selectedId)) {
          selectedId = devices[0] ? devices[0].id : null;
        }
        renderStrandManagement(true);
        renderUI();
        displays.changed();
      } else if ((msg.type === 'device_update' || msg.type === 'state') && msg.device) {
        const idx = devices.findIndex(d => d.id === msg.device.id);
        const prev = idx >= 0 ? devices[idx] : null;
        if (idx >= 0) devices[idx] = msg.device;
        else devices.push(msg.device);
        renderUI();
        if (deviceCatalogKey(prev) !== deviceCatalogKey(msg.device)) displays.changed();
      } else if (msg.type === 'mapper_status') {
        loadCurrentMap();
        displays.changed();
      }
    };
    ws.onclose = () => {
      wsConnected = false;
      renderWsPill();
      setTimeout(connectWS, 2000);
    };
  }

  // ---------- 3D Camera Mapper & Interactive 3D Map Viewer ----------
  const video = $('video');
  const overlay = $('overlay');
  const ctx = overlay.getContext('2d', { willReadFrequently: true });
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const mlog = m => {
    $('mapLog').textContent += '\n' + m;
    $('mapLog').scrollTop = $('mapLog').scrollHeight;
  };

  let currentMapData = null;
  let mapTarget = '';
  let mapRequest = 0;
  const positionEditor = createPositionEditor({
    api, redraw: draw3DMap,
    refresh(map) {
      if (!map) return loadCurrentMap();
      if (map.device_id !== currentDev()?.id) return;
      ++mapRequest;
      currentMapData = map;
      positionEditor.load(map, targetApiBase(currentDev()));
      updateMapMetaBox();
      draw3DMap();
    },
  });

  // Registration may arrive over WebSocket before the matching HTTP response.
  // Refresh both views on the actual selection change, whichever event caused it.
  function syncMapTarget(d) {
    const revisions = d?.member_ids?.map(id => devices.find(dev => dev.id === id)?.layout_revision);
    const key = d ? JSON.stringify([targetApiBase(d), capabilities(d).pixel_count, d.layout_revision, revisions,
      d.member_ids, d.arrangement, d.offsets, d.display_type, d.turns, d.top_down, d.has_camera_map, d.has_joint_camera_map]) : '';
    if (key === mapTarget) return false;
    mapTarget = key;
    positionEditor.select(targetApiBase(d));
    ++mapRequest;
    currentMapData = null;
    desFrameBytes = null;
    ctx.clearRect(0, 0, overlay.width, overlay.height);
    desCtx.clearRect(0, 0, desCanvas.width, desCanvas.height);
    $('mapMetaBox').textContent = d ? 'Loading active 3D map...' : '';
    if (d) loadCurrentMap();
    return true;
  }

  let previewYaw = 0.6;
  let previewPitch = 0.28;
  let previewAutoSpin = true;
  let previewColorMode = 'strand'; // 'strand' | 'quality'
  let isCapturing = false;
  let captureAborted = false;
  let cameraReady = false;
  let dragState = null;

  function updateCaptureBtnLabel() {
    const d = currentDev();
    const totalRazer = capabilities(d).calibration_pixel_count || 0;
    const estSec = Math.max(1, Math.round(totalRazer * 0.145));
    if (!isCapturing) {
      $('btnCapture').textContent = `Capture Angle (~${estSec}s)`;
    }
  }

  async function loadCurrentMap() {
    const d = currentDev();
    if (!d) return;
    const request = ++mapRequest;
    try {
      const map = await api(`${targetApiBase(d)}/map`);
      if (request !== mapRequest) return;
      if (map.error) throw new Error(map.error);
      currentMapData = map;
      positionEditor.load(map, targetApiBase(d));
      const maxR = capabilities(d).calibration_pixel_count || 0;
      $('prog').max = Math.max(1, maxR);
      if (!isCapturing) {
        $('prog').value = 0;
        $('lblProg').textContent = `0 / ${maxR}`;
      }
      updateCaptureBtnLabel();
      updateMapMetaBox();
      draw3DMap();
    } catch (e) {
      if (request === mapRequest) $('mapMetaBox').textContent = 'Failed loading active 3D map: ' + e.message;
    }
  }

  function updateMapMetaBox() {
    const m = currentMapData;
    if (!m) return;
    const st = m.stats || {};
    const fit = window.describeMapFit?.(st);
    const coverage = `2+ views: <strong>${st.multi_view_leds ?? '?'}</strong> · 1 view: <strong>${st.single_view_leds ?? '?'}</strong>` +
      ` · Interpolated: <strong>${st.interpolated_leds ?? '?'}</strong>` +
      (st.arc_deg != null ? ` · Arc: <strong>${st.arc_deg}°</strong>` : '') +
      (fit ? `<br>${esc(fit)}` : '');
    if (m.preview) {
      $('mapSourceBadge').textContent = `LIVE 3D PREVIEW · ${m.captures_used || 0} views`;
      $('mapSourceBadge').style.color = 'var(--ok-text)';
      $('mapSourceBadge').style.borderColor = 'var(--ok-border)';
      $('mapMetaBox').className = 'info-box ok';
      $('mapMetaBox').innerHTML =
        `<strong>Live Video 3D Reconstruction</strong> (${m.led_count} LEDs · ${m.captures_used || 0} keyframes)<br>` +
        coverage;
      return;
    }
    const pend = (m.pending_captures || []).length
      ? ` · Pending: ${(m.pending_captures || []).map(c => `${c.angle_deg}° (${c.points})`).join(', ')}`
      : '';
    if (m.group_id) {
      const isJoint = m.has_joint_camera_map && m.arrangement === 'joint_camera_map';
      const arrMap = {
        stacked: 'Stacked Unified',
        interleaved: 'Interleaved Unified',
        side_by_side: 'Side-by-Side Unified',
        joint_camera_map: m.method === 'live_video_sfm' ? 'Live Video 3D' : 'Joint Camera 3D',
      };
      const arrLabel = isJoint ? (m.method === 'live_video_sfm' ? 'Live Video 3D' : 'Joint Camera 3D') : (arrMap[m.arrangement] || 'Unified');
      $('mapSourceBadge').textContent = `${arrLabel} · ${m.led_count} LEDs`;
      $('mapSourceBadge').style.color = isJoint ? 'var(--ok-text)' : '';
      $('mapSourceBadge').style.borderColor = isJoint ? 'var(--ok-border)' : '';
      $('mapMetaBox').className = isJoint ? 'info-box ok' : 'info-box';
      $('mapMetaBox').innerHTML = isJoint
        ? `<strong>${esc(arrLabel)} Map</strong> (${m.led_count} LEDs across ${m.strand_count} strands · ${m.captures_used || '?'} views)<br>` +
          `${coverage}${esc(pend)}`
        : `<strong>Unified ${esc(arrLabel)} Canvas</strong> (${m.led_count} LEDs across ${m.strand_count} strands)<br>` +
          `Drag to inspect the combined canvas or download a combined .xmodel.${esc(pend)}`;
      return;
    }
    if (m.has_camera_map) {
      const when = m.saved_at ? new Date(m.saved_at).toLocaleString() : 'saved on disk';
      const title = m.method === 'live_video_sfm' ? 'Live Video 3D' : 'Calibrated Camera 3D';
      $('mapSourceBadge').textContent = title;
      $('mapSourceBadge').style.color = 'var(--ok-text)';
      $('mapSourceBadge').style.borderColor = 'var(--ok-border)';
      $('mapMetaBox').className = 'info-box ok';
      $('mapMetaBox').innerHTML =
        `<strong>${esc(title)} Map</strong> (${m.led_count} LEDs · ${m.captures_used || '?'} views · ${esc(when)})<br>` +
        `${coverage}${esc(pend)}`;
    } else if (m.source === 'driver' || m.source === 'engine') {
      const saved = m.source === 'engine';
      $('mapSourceBadge').textContent = saved ? 'Engine layout' : layoutLabel(m) || 'Driver layout';
      $('mapSourceBadge').style.color = '';
      $('mapSourceBadge').style.borderColor = '';
      $('mapMetaBox').className = 'info-box';
      $('mapMetaBox').textContent = saved
        ? `${m.led_count} positions saved in this engine. Driver defaults are unchanged.`
        : `${m.led_count} positions supplied by the driver.${pend}`;
    } else {
      $('mapSourceBadge').textContent = 'Ideal Cone Spiral';
      $('mapSourceBadge').style.color = '';
      $('mapSourceBadge').style.borderColor = '';
      $('mapMetaBox').className = 'info-box';
      $('mapMetaBox').innerHTML =
        `<strong>Default Parametric Cone Spiral</strong> (${m.led_count} LEDs · ${m.turns || 11} turns · ${m.top_down ? 'top-down' : 'bottom-up'})<br>` +
        `Drag the 3D view to inspect wrap geometry.${esc(pend)}`;
    }
  }

  function draw3DMap() {
    if (isCapturing || !currentMapData || !currentMapData.leds) return;
    const w = overlay.width, h = overlay.height;
    ctx.fillStyle = '#060a12';
    ctx.fillRect(0, 0, w, h);

    const cosY = Math.cos(previewYaw), sinY = Math.sin(previewYaw);
    const cosP = Math.cos(previewPitch), sinP = Math.sin(previewPitch);
    const scale = Math.min(w, h) * (currentMapData.placement ? 0.26 : 0.42);
    const cx = w * 0.5, cy = h * 0.52;

    function project(x, y, z) {
      const zc = (z - 0.5) * 1.85;
      const rx = x * cosY - y * sinY;
      const ry = x * sinY + y * cosY;
      const rz = zc * cosP - ry * sinP;
      const depth = zc * sinP + ry * cosP;
      const persp = 3.2 / (3.2 - depth * 0.65);
      return { sx: cx + rx * scale * persp, sy: cy - rz * scale * persp, depth, persp };
    }

    // Base ring & vertical center axis
    ctx.strokeStyle = 'rgba(148,163,184,0.16)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let i = 0; i <= 48; i++) {
      const a = (i / 48) * Math.PI * 2;
      const p = project(Math.cos(a), Math.sin(a), 0);
      if (i === 0) ctx.moveTo(p.sx, p.sy); else ctx.lineTo(p.sx, p.sy);
    }
    ctx.stroke();
    const axBot = project(0, 0, 0), axTop = project(0, 0, 1);
    ctx.beginPath();
    ctx.moveTo(axBot.sx, axBot.sy);
    ctx.lineTo(axTop.sx, axTop.sy);
    ctx.stroke();

    const leds = positionEditor.preview || currentMapData.leds;
    const proj = leds.map(l => ({ ...l, ...project(l.x, l.y, l.z) }));

    // Strand order wire (break line between separate strands in unified canvases)
    ctx.strokeStyle = 'rgba(148,163,184,0.20)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    proj.forEach((p, idx) => {
      const sameStrand = idx > 0 && (p.strand_index === undefined || p.strand_index === proj[idx - 1].strand_index);
      const type = currentMapData.member_display_types?.[p.strand_index] || currentMapData.display_type;
      if (!sameStrand || type === 'area' || type === 'point') ctx.moveTo(p.sx, p.sy);
      else ctx.lineTo(p.sx, p.sy);
    });
    ctx.stroke();

    const hasQuality = Boolean(
      currentMapData.has_camera_map ||
      currentMapData.has_joint_camera_map ||
      currentMapData.method === 'live_video_sfm' ||
      currentMapData.preview
    );
    const sorted = [...proj].sort((a, b) => a.depth - b.depth);
    const n = Math.max(1, leds.length - 1);
    for (const p of sorted) {
      let color;
      if (previewColorMode === 'quality' && hasQuality) {
        color = p.observed_views >= 2 ? '#10b981' : (p.observed_views === 1 ? '#38bdf8' : '#f59e0b');
      } else {
        const hue = (p.index / n) * 290;
        color = `hsl(${hue}, 92%, 60%)`;
      }
      const r = Math.max(1.8, (currentMapData.placement ? 5 : 2.7) * p.persp);
      ctx.globalAlpha = Math.max(0.35, Math.min(1, 0.72 + p.depth * 0.25));
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(p.sx, p.sy, r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;

    const selected = proj[positionEditor.selected];
    if (selected) {
      ctx.strokeStyle = '#f8fafc';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(selected.sx, selected.sy, 11, 0, Math.PI * 2);
      ctx.stroke();
    }

    // Draw 3D camera walk trajectory when solved by Live Video SfM
    const cams = currentMapData.cameras;
    if (Array.isArray(cams) && cams.length > 0) {
      const camPts = cams.map(c => {
        const [cx0, cy0, cz0] = c.pos || [0, -1.5, 0.5];
        const dist = Math.hypot(cx0, cy0, cz0 - 0.5) || 1;
        const cap = Math.min(dist, 1.32) / dist;
        const px = cx0 * cap;
        const py = cy0 * cap;
        const pz = 0.5 + (cz0 - 0.5) * cap;
        return { ...project(px, py, pz), burst: c.burst };
      });
      if (camPts.length >= 2) {
        ctx.save();
        ctx.strokeStyle = 'rgba(56, 189, 248, 0.55)';
        ctx.lineWidth = 1.5;
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        camPts.forEach((cp, idx) => {
          if (idx === 0) ctx.moveTo(cp.sx, cp.sy); else ctx.lineTo(cp.sx, cp.sy);
        });
        ctx.stroke();
        ctx.restore();
      }
      const centerP = project(0, 0, 0.5);
      for (const cp of camPts) {
        ctx.strokeStyle = 'rgba(226, 232, 240, 0.22)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(cp.sx, cp.sy);
        ctx.lineTo(cp.sx + (centerP.sx - cp.sx) * 0.22, cp.sy + (centerP.sy - cp.sy) * 0.22);
        ctx.stroke();

        ctx.fillStyle = '#f8fafc';
        ctx.strokeStyle = '#38bdf8';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(cp.sx, cp.sy, 3.4, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
    }

    ctx.fillStyle = 'rgba(203,213,225,0.82)';
    ctx.font = '11px -apple-system, BlinkMacSystemFont, sans-serif';
    const label = currentMapData.method === 'live_video_sfm'
      ? (currentMapData.preview ? 'Live SfM 3D' : 'Live Video 3D')
      : (hasQuality ? 'Camera 3D' : layoutLabel(currentMapData) || 'Cone Spiral');
    const camNote = Array.isArray(cams) && cams.length ? ` · ${cams.length} cam views` : '';
    const legend = (previewColorMode === 'quality' && hasQuality)
      ? `${label}${camNote} · Green: 2+ views  Blue: 1 view  Amber: wrapped`
      : `${label}${camNote} · Red = LED 0 → Violet = LED ${leds.length - 1}`;
    ctx.fillText(selected ? label + ' · Selected light ' + (selected.index + 1) : legend, 10, h - 10);
  }

  function previewTick() {
    if (previewAutoSpin && !dragState && !isCapturing && $('tab-mapper').classList.contains('active') && currentMapData) {
      previewYaw += 0.011;
      draw3DMap();
    }
    requestAnimationFrame(previewTick);
  }
  requestAnimationFrame(previewTick);

  function setMapCameraActive(activeId) {
    ['btnViewSpin', 'btnViewFront', 'btnViewSide', 'btnViewTop'].forEach(id => {
      $(id).classList.toggle('selected', id === activeId);
    });
  }

  overlay.onpointerdown = e => {
    if (isCapturing) return;
    dragState = { x: e.clientX, y: e.clientY, yaw: previewYaw, pitch: previewPitch };
    previewAutoSpin = false;
    setMapCameraActive(null);
    overlay.style.cursor = 'grabbing';
    overlay.setPointerCapture(e.pointerId);
  };
  overlay.onpointermove = e => {
    if (!dragState) return;
    previewYaw = dragState.yaw + (e.clientX - dragState.x) * 0.012;
    previewPitch = Math.max(-1.45, Math.min(1.45, dragState.pitch + (e.clientY - dragState.y) * 0.01));
    draw3DMap();
  };
  overlay.onpointerup = overlay.onpointercancel = () => {
    dragState = null;
    overlay.style.cursor = 'grab';
  };

  $('btnViewSpin').onclick = () => {
    previewAutoSpin = !previewAutoSpin;
    setMapCameraActive(previewAutoSpin ? 'btnViewSpin' : null);
  };
  $('btnViewFront').onclick = () => { previewAutoSpin = false; setMapCameraActive('btnViewFront'); previewYaw = 0; previewPitch = 0.15; draw3DMap(); };
  $('btnViewSide').onclick = () => { previewAutoSpin = false; setMapCameraActive('btnViewSide'); previewYaw = Math.PI / 2; previewPitch = 0.15; draw3DMap(); };
  $('btnViewTop').onclick = () => { previewAutoSpin = false; setMapCameraActive('btnViewTop'); previewYaw = 0; previewPitch = 1.45; draw3DMap(); };
  $('btnColorMode').onclick = () => {
    previewColorMode = previewColorMode === 'strand' ? 'quality' : 'strand';
    $('btnColorMode').textContent = previewColorMode === 'strand' ? 'Color: Strand' : 'Color: Quality';
    draw3DMap();
  };
  $('btnMapJson').onclick = () => {
    const d = currentDev();
    if (!d) return;
    window.open(relUrl(`${targetApiBase(d)}/map`), '_blank');
  };
  $('btnScanReplay').onclick = async () => {
    const d = currentDev();
    if (!d) return;
    const base = targetApiBase(d);
    try {
      const scan = await api(`${base}/map/replay`);
      if (scan.error) throw new Error(scan.error);
      const link = document.createElement('a');
      link.href = URL.createObjectURL(new Blob([JSON.stringify(scan)], { type: 'application/json' }));
      link.download = 'live-scan.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    } catch (err) {
      if (currentDev() && targetApiBase(currentDev()) === base) showLiveScanNotice(err.message, 'warn');
    }
  };
  $('btnXmodel').onclick = () => {
    const d = currentDev();
    if (d) window.location.href = relUrl(`${targetApiBase(d)}/xmodel`);
  };

  function grabRGB(w, h) {
    ctx.drawImage(video, 0, 0, w, h);
    return ctx.getImageData(0, 0, w, h).data;
  }

  function findSinglePeak(img, prev, w, h, thresh) {
    let best = thresh, bx = -1, by = -1;
    for (let y = 0; y < h; y += 2) {
      const row = y * w;
      for (let x = 0; x < w; x += 2) {
        const p = (row + x) * 4;
        const dL = ((img[p] - prev[p]) + (img[p + 1] - prev[p + 1]) + (img[p + 2] - prev[p + 2])) / 3;
        if (dL > best) { best = dL; bx = x; by = y; }
      }
    }
    if (bx < 0) return null;
    let sx = 0, sy = 0, sw = 0;
    for (let y = Math.max(0, by - 7); y <= Math.min(h - 1, by + 7); y++) {
      const row = y * w;
      for (let x = Math.max(0, bx - 7); x <= Math.min(w - 1, bx + 7); x++) {
        const p = (row + x) * 4;
        const dL = ((img[p] - prev[p]) + (img[p + 1] - prev[p + 1]) + (img[p + 2] - prev[p + 2])) / 3;
        if (dL > thresh * 0.5) { sx += x * dL; sy += y * dL; sw += dL; }
      }
    }
    return sw > 0 ? { cx: sx / sw, cy: sy / sw } : null;
  }

  $('btnCam').onclick = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment', width: { ideal: 480 }, height: { ideal: 360 } },
        audio: false,
      });
      if (!capabilities(currentDev()).calibration_pixel_count) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      video.srcObject = stream;
      await video.play();
      if (video.srcObject !== stream) return;
      overlay.width = video.videoWidth || 480;
      overlay.height = video.videoHeight || 360;
      cameraReady = true;
      if (!isCapturing) $('btnCapture').disabled = false;
      updateCaptureBtnLabel();
      mlog(`Tripod camera ready (${video.videoWidth}x${video.videoHeight}).`);
    } catch (e) {
      mlog('Camera error: ' + e.message);
    }
  };

  // ---------- Fullscreen Live AR 3D Viewfinder ----------
  const vfOverlay = $('liveScanOverlay');
  const liveVideo = $('liveVideo');
  const vfPill = $('vfPill');
  const vfStatusText = $('vfStatusText');
  const vfRingProg = $('vfRingProg');
  const vfPipWrap = $('vfPipWrap');
  const vfPipCanvas = $('vfPip3d');
  const vfPipCtx = vfPipCanvas ? vfPipCanvas.getContext('2d') : null;
  const RING_CIRC = 59.7;

  let liveCamStream = null;
  let videoInputs = [];
  let activeCamIdx = -1;
  let vfPreviewMap = null;
  let vfPipYaw = 0.5;
  let vfPipRaf = 0;

  function showLiveScanNotice(text, kind = '') {
    const box = $('liveScanStats');
    if (!box) return;
    if (!text) {
      box.style.display = 'none';
      return;
    }
    box.style.display = 'block';
    box.textContent = text;
    box.className = kind ? `info-box ${kind} live-stats-bar` : 'info-box live-stats-bar';
  }

  function stopLiveCamera() {
    if (liveCamStream) {
      liveCamStream.getTracks().forEach(t => { try { t.stop(); } catch {} });
      liveCamStream = null;
    }
    if (liveVideo) liveVideo.srcObject = null;
  }

  function drawVfPip3D() {
    if (!vfPipCtx || !vfPreviewMap || !vfPreviewMap.leds || !vfOverlay.classList.contains('open')) {
      vfPipRaf = 0;
      return;
    }
    vfPipYaw += 0.018;
    const w = vfPipCanvas.width, h = vfPipCanvas.height;
    vfPipCtx.clearRect(0, 0, w, h);
    vfPipCtx.fillStyle = 'rgba(6, 10, 18, 0.9)';
    vfPipCtx.fillRect(0, 0, w, h);

    const cosY = Math.cos(vfPipYaw), sinY = Math.sin(vfPipYaw);
    const cosP = Math.cos(0.26), sinP = Math.sin(0.26);
    const scale = Math.min(w, h) * 0.40;
    const cx = w * 0.5, cy = h * 0.54;

    const proj = (x, y, z) => {
      const zc = (z - 0.5) * 1.8;
      const rx = x * cosY - y * sinY;
      const ry = x * sinY + y * cosY;
      const rz = zc * cosP - ry * sinP;
      const depth = zc * sinP + ry * cosP;
      const persp = 3.0 / (3.0 - depth * 0.6);
      return { sx: cx + rx * scale * persp, sy: cy - rz * scale * persp, depth };
    };

    const leds = vfPreviewMap.leds;
    for (let i = 0; i < leds.length; i++) {
      const l = leds[i];
      const p = proj(l.x, l.y, l.z);
      vfPipCtx.fillStyle = l.observed_views >= 2 ? '#10b981' : (l.observed_views === 1 ? '#38bdf8' : 'rgba(245,158,11,0.55)');
      vfPipCtx.beginPath();
      vfPipCtx.arc(p.sx, p.sy, l.observed_views >= 2 ? 1.8 : 1.2, 0, Math.PI * 2);
      vfPipCtx.fill();
    }

    const cams = vfPreviewMap.cameras || [];
    if (cams.length) {
      vfPipCtx.strokeStyle = 'rgba(56,189,248,0.55)';
      vfPipCtx.lineWidth = 1.2;
      vfPipCtx.beginPath();
      cams.forEach((c, idx) => {
        const [x0, y0, z0] = c.pos || [0, -1.3, 0.5];
        const d = Math.hypot(x0, y0, z0 - 0.5) || 1;
        const k = Math.min(d, 1.28) / d;
        const p = proj(x0 * k, y0 * k, 0.5 + (z0 - 0.5) * k);
        if (idx === 0) vfPipCtx.moveTo(p.sx, p.sy); else vfPipCtx.lineTo(p.sx, p.sy);
      });
      vfPipCtx.stroke();
    }

    vfPipRaf = requestAnimationFrame(drawVfPip3D);
  }

  let camOpenToken = 0;

  function closeViewfinder() {
    camOpenToken += 1;
    if (vfPipRaf) { cancelAnimationFrame(vfPipRaf); vfPipRaf = 0; }
    vfPreviewMap = null;
    vfPipWrap?.classList.remove('visible');
    vfOverlay?.classList.remove('open');
    vfOverlay?.setAttribute('aria-hidden', 'true');
    stopLiveCamera();
    if ($('btnLiveStart')) $('btnLiveStart').disabled = isCapturing || !!liveMapper?.isRunning();
  }

  async function openLiveCamera(deviceId = null) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('Camera requires HTTPS (open via Home Assistant Ingress or localhost).');
    }
    const myToken = ++camOpenToken;
    stopLiveCamera();
    const selector = deviceId ? { deviceId: { exact: deviceId } } : { facingMode: 'environment' };
    const constraints = {
      video: { ...selector, width: { ideal: 1920 }, height: { ideal: 1080 } },
      audio: false,
    };
    const stream = await navigator.mediaDevices.getUserMedia(constraints);
    if (myToken !== camOpenToken) {
      stream.getTracks().forEach(t => t.stop());
      return false;
    }
    liveCamStream = stream;
    liveVideo.srcObject = liveCamStream;
    await liveVideo.play();
    if (myToken !== camOpenToken) {
      stopLiveCamera();
      return false;
    }
    try {
      const all = await navigator.mediaDevices.enumerateDevices();
      if (myToken !== camOpenToken) return false;
      videoInputs = all.filter(d => d.kind === 'videoinput');
      const activeTrack = liveCamStream.getVideoTracks()[0];
      const curId = activeTrack?.getSettings?.()?.deviceId;
      activeCamIdx = Math.max(0, videoInputs.findIndex(d => d.deviceId === curId));
      $('btnVfFlip').style.display = videoInputs.length > 1 ? 'inline-flex' : 'none';
    } catch {
      $('btnVfFlip').style.display = 'none';
    }
    return true;
  }

  if (typeof window.createLiveVideoMapper === 'function' && $('camHud') && liveVideo) {
    liveMapper = window.createLiveVideoMapper({
      video: liveVideo,
      liveCanvas: $('camHud'),
      relWsUrl,
      getTarget: () => currentDev(),
      getThresh: () => parseInt($('liveThresh').value, 10) || 0,
      getSlotMs: () => parseInt($('liveSlotMs').value, 10) || 185,
      onLog: msg => mlog(msg),
      onProgress: info => {
        if (vfStatusText) vfStatusText.textContent = info.label || 'Scanning…';
        if (vfRingProg) {
          const frac = Math.max(0, Math.min(1, (info.pct || 0) / 100));
          vfRingProg.style.strokeDashoffset = (RING_CIRC * (1 - frac)).toFixed(2);
        }
        vfPill?.classList.toggle('ready', !!info.ready);
        if (info.phase === 'error') {
          showLiveScanNotice(info.label, 'warn');
          loadCurrentMap();
        }
      },
      onPreviewMap: mapData => {
        vfPreviewMap = mapData;
        currentMapData = mapData;
        updateMapMetaBox();
        draw3DMap();
        if (vfPipWrap && !vfPipWrap.classList.contains('visible')) {
          vfPipWrap.classList.add('visible');
        }
        if (!vfPipRaf) vfPipRaf = requestAnimationFrame(drawVfPip3D);
      },
      onSavedMap: savedMap => {
        const st = savedMap?.stats || {};
        closeViewfinder();
        showLiveScanNotice(
          `3D map saved! ${st.multi_view_leds ?? '?'} LEDs in 2+ views (${st.arc_deg ?? '?'}° arc). ${window.describeMapFit?.(st) ?? ''}`,
          'ok'
        );
        loadCurrentMap();
      },
      onStateChange: ({ running, keyframes, ready }) => {
        $('btnLiveStart').disabled = running || isCapturing;
        const doneBtn = $('btnVfDone');
        if (doneBtn) {
          const canFinish = running && (keyframes || 0) >= 2;
          doneBtn.disabled = !canFinish;
          doneBtn.classList.toggle('ready', !!ready);
          doneBtn.textContent = ready ? 'Done — Save 3D Map' : (canFinish ? 'Done' : 'Scanning…');
        }
        $('btnCapture').disabled = running || isCapturing || !cameraReady;
        if (!running && vfOverlay?.classList.contains('open')) {
          closeViewfinder();
        }
      },
    });
  }

  $('btnLiveStart').onclick = async () => {
    if (isCapturing || liveMapper?.isRunning() || $('btnLiveStart').disabled) return;
    const target = currentDev();
    if (!target) {
      showLiveScanNotice('Select a strand or unified group first.', 'warn');
      return;
    }
    $('btnLiveStart').disabled = true;
    showLiveScanNotice('');
    vfStatusText.textContent = 'Starting camera…';
    vfRingProg.style.strokeDashoffset = String(RING_CIRC);
    vfPill.classList.remove('ready');
    vfPipWrap.classList.remove('visible');
    $('btnVfDone').disabled = true;
    $('btnVfDone').classList.remove('ready');
    $('btnVfDone').textContent = 'Scanning…';
    vfOverlay.classList.add('open');
    vfOverlay.setAttribute('aria-hidden', 'false');
    try {
      const opened = await openLiveCamera();
      if (!opened || !vfOverlay.classList.contains('open')) return;
      liveMapper?.start();
    } catch (err) {
      const wasOpen = vfOverlay.classList.contains('open');
      closeViewfinder();
      if (wasOpen) {
        showLiveScanNotice(err.message || 'Could not start camera.', 'warn');
        mlog('Camera error: ' + err.message);
      }
    }
  };

  $('btnVfDone').onclick = () => {
    if (!liveMapper?.isRunning()) return;
    $('btnVfDone').disabled = true;
    $('btnVfDone').textContent = 'Saving…';
    liveMapper.finish();
  };

  $('btnVfCancel').onclick = () => {
    liveMapper?.cancel();
    closeViewfinder();
    loadCurrentMap();
  };

  $('btnVfFlip').onclick = async () => {
    if (videoInputs.length < 2) return;
    activeCamIdx = (activeCamIdx + 1) % videoInputs.length;
    try {
      await openLiveCamera(videoInputs[activeCamIdx].deviceId);
    } catch (err) {
      mlog('Switch camera failed: ' + err.message);
    }
  };

  $('liveSlotMs').onchange = () => {
    liveMapper?.setSlotMs(parseInt($('liveSlotMs').value, 10) || 185);
  };

  document.addEventListener('keydown', e => {
    if (!vfOverlay?.classList.contains('open')) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      $('btnVfCancel').click();
    } else if ((e.key === ' ' || e.key === 'Enter') && !$('btnVfDone').disabled) {
      e.preventDefault();
      $('btnVfDone').click();
    }
  });

  window.addEventListener('beforeunload', () => {
    if (liveMapper?.isRunning()) liveMapper.cancel();
    stopLiveCamera();
  });

  $('btnStopCapture').onclick = () => {
    if (!isCapturing) return;
    captureAborted = true;
    $('btnStopCapture').disabled = true;
    mlog('Stopping capture...');
  };

  $('btnCapture').onclick = async () => {
    if (isCapturing) return;
    const d = currentDev();
    if (!capabilities(d).calibration_pixel_count) return;
    isCapturing = true;
    captureAborted = false;
    $('btnCapture').disabled = true;
    $('btnCapture').textContent = 'Capturing...';
    $('btnStopCapture').style.display = 'inline-flex';
    $('btnStopCapture').disabled = false;
    const ang = parseFloat($('angle').value) || 0;
    const thresh = parseInt($('thresh').value, 10) || 45;
    const w = overlay.width, h = overlay.height;
    const base = targetApiBase(d);
    const totalRazer = capabilities(d).calibration_pixel_count;
    const strandCount = d.strand_count || 1;
    const spans = window.calibrationSpans(d, totalRazer);
    let strand = 0;
    $('prog').max = totalRazer;
    $('prog').value = 0;
    $('lblProg').textContent = `0 / ${totalRazer}`;
    const session = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, '0')).join('');
    const mapperRequest = async (action, body) => {
      const result = await api(`${base}/mapper/${action}`, body);
      if (result.error) throw new Error(result.error);
    };
    try {
      mlog(`Capturing ${ang}° (${totalRazer} frames across ${strandCount} strand${strandCount > 1 ? 's' : ''}, keep camera still)...`);
      await mapperRequest('pattern', { mode: 'off', arm: true, session });
      await sleep(350);
      if (captureAborted) throw new Error('Cancelled by user.');
      let prev = new Uint8ClampedArray(grabRGB(w, h));
      const bg = document.createElement('canvas');
      bg.width = w; bg.height = h;
      bg.getContext('2d').drawImage(video, 0, 0, w, h);
      const pts = [];
      for (let i = 0; i < totalRazer; i++) {
        if (captureAborted) throw new Error('Cancelled by user.');
        if (strandCount > 1 && i === spans[strand]?.start) {
          mlog(`Scanning strand ${strand + 1} of ${strandCount} (frames ${i + 1}–${spans[strand].end})...`);
          strand++;
        }
        await mapperRequest('pattern', { mode: 'single', k: i, session });
        await sleep(115);
        const img = new Uint8ClampedArray(grabRGB(w, h));
        const pk = findSinglePeak(img, prev, w, h, thresh);
        if (pk) pts.push({ index: i, u: (pk.cx / w) * 2 - 1, v: 1 - (pk.cy / h), cx: pk.cx, cy: pk.cy });
        prev = img;
        $('prog').value = i + 1;
        $('lblProg').textContent = `${i + 1} / ${totalRazer}`;
        if (i % 15 === 14 || i === totalRazer - 1) {
          ctx.drawImage(bg, 0, 0);
          for (const p of pts) {
            ctx.fillStyle = `hsl(${(p.index / totalRazer) * 300},100%,55%)`;
            ctx.beginPath();
            ctx.arc(p.cx, p.cy, 2.8, 0, Math.PI * 2);
            ctx.fill();
          }
        }
      }
      if (!pts.length) throw new Error('No bulbs detected. Raise strand brightness or lower the threshold.');
      await mapperRequest('capture', {
        angle_deg: ang,
        points: pts.map(({ index, u, v }) => ({ index, u, v })),
      });
      mlog(`Saved ${ang}°: ${pts.length} visible LEDs.`);
      $('angle').value = (ang + 90) % 360;
    } catch (err) {
      mlog(`Capture stopped: ${err.message}`);
    } finally {
      await api(`${base}/mapper/pattern`, { mode: 'release', session }).catch(() => {});
      isCapturing = false;
      captureAborted = false;
      $('btnStopCapture').style.display = 'none';
      $('btnStopCapture').disabled = false;
      $('btnCapture').disabled = !cameraReady;
      updateCaptureBtnLabel();
      loadCurrentMap();
    }
  };

  $('btnResetMap').onclick = async () => {
    const d = currentDev();
    if (!d) return;
    await api(`${targetApiBase(d)}/mapper/reset`, {});
    const totalRazer = capabilities(d).calibration_pixel_count;
    $('prog').value = 0;
    $('lblProg').textContent = `0 / ${totalRazer}`;
    mlog('Cleared pending captures.');
    loadCurrentMap();
  };

  $('btnUseCone').onclick = async () => {
    const d = currentDev();
    if (!d) return;
    await api(`${targetApiBase(d)}/mapper/reset`, { clear_saved: true });
    mlog(d.kind === 'unified_group' ? 'Restored composed layout.' : 'Restored default layout.');
    loadCurrentMap();
  };

  $('btnSolve').onclick = async () => {
    const d = currentDev();
    if (!d) return;
    const r = await api(`${targetApiBase(d)}/mapper/solve`, {});
    if (r.error) { mlog('Error: ' + r.error); return; }
    mlog('3D Map saved! ' + JSON.stringify(r.stats));
    loadCurrentMap();
  };

  // ---------- Visualizer & Animation Designer ----------
  const desCanvas = $('desCanvas');
  const desCtx = desCanvas.getContext('2d');
  let desSchema = null;
  let desTemplates = [];
  let desSavedPresets = [];
  let desDraft = null;
  let desEditingSavedId = null;
  let desWs = null;
  let desFrameBytes = null;
  let desSendToTree = false;
  let desPaused = false;
  let desYaw = 0.6, desPitch = 0.25, desAutoSpin = true, desDrag = null;

  function deepClone(obj) { return JSON.parse(JSON.stringify(obj)); }

  function defaultLayer(gen = 'wave') {
    const gdef = (desSchema && desSchema.generators && desSchema.generators[gen]) || {
      axes: ['spiral'], default_axis: 'spiral', params: [],
    };
    const params = {};
    (gdef.params || []).forEach(p => { params[p.key] = p.default; });
    return {
      generator: gen,
      axis: gdef.default_axis || (gdef.axes && gdef.axes[0]) || '',
      blend: 'replace',
      opacity: 1.0,
      enabled: true,
      color_source: 'palette',
      solid_color: '#ffaa44',
      color_offset: 0.0,
      params,
      modulators: [],
    };
  }

  function updateDesTreeBtn() {
    $('btnDesTree').classList.toggle('live-on', desSendToTree);
    $('desTreeText').textContent = currentDev()?.on ? (desSendToTree ? 'Send Live to Tree: ON' : 'Send Live to Tree: OFF') : 'Turn on the strand to send live';
    $('desTreeDot').className = 'dot' + (desSendToTree ? ' ok' : '');
  }

  async function ensureDesignerLoaded() {
    if (!currentMapData && devices.length) await loadCurrentMap();
    if (!desSchema) {
      const res = await api('./api/presets');
      desSavedPresets = res.presets || [];
      syncCustomPresetNames(desSavedPresets);
      desTemplates = res.templates || [];
      desSchema = res.schema || {};
      populateDesPalettes();
      renderDesPresetPicker();
      if (!desDraft) {
        loadDraftFrom(desSavedPresets[0] || desTemplates[0] || {
          id: 'my_custom_viz',
          name: 'My Custom Visualizer',
          category: 'both',
          palette: 'Christmas Classic',
          custom_colors: [],
          layers: [defaultLayer('wave')],
        }, !!desSavedPresets[0]);
      }
    } else {
      populateDesPalettes();
      renderDesPresetPicker();
    }
  }

  function populateDesPalettes() {
    const palNames = palettes.length
      ? palettes
      : ['Default', 'Christmas Classic', 'Candy Cane', 'Warm Starlight', 'Winter Ice', 'Aurora', 'Cyberpunk', 'Cozy Fireplace'];
    const cur = $('desPalette').value ||
      (desDraft && (desDraft.custom_colors && desDraft.custom_colors.length ? '__custom__' : desDraft.palette)) ||
      'Default';
    $('desPalette').innerHTML = palNames.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join('') +
      '<option value="__custom__">Custom Colors...</option>';
    $('desPalette').value = cur;
  }

  function renderDesPresetPicker() {
    const sel = $('desPresetSelect');
    if (!sel) return;
    let html = '';
    if (desSavedPresets.length) {
      html += '<optgroup label="Saved Custom Presets">' +
        desSavedPresets.map(p => `<option value="saved:${esc(p.id)}">${esc(p.name)} (${esc(p.category)})</option>`).join('') +
        '</optgroup>';
    }
    if (desTemplates.length) {
      html += '<optgroup label="Starter Templates">' +
        desTemplates.map(t => `<option value="tpl:${esc(t.id)}">${esc(t.name)} (${esc(t.category)})</option>`).join('') +
        '</optgroup>';
    }
    sel.innerHTML = html;
    if (desEditingSavedId && desSavedPresets.some(p => p.id === desEditingSavedId)) {
      sel.value = 'saved:' + desEditingSavedId;
    }
  }

  function loadDraftFrom(obj, isSaved) {
    desDraft = deepClone(obj);
    desEditingSavedId = isSaved ? desDraft.id : null;
    if (!isSaved) desDraft.id = '';
    $('desName').value = desDraft.name || '';
    $('desCat').value = desDraft.category || 'both';
    const useCustom = Array.isArray(desDraft.custom_colors) && desDraft.custom_colors.length > 0;
    $('desPalette').value = useCustom ? '__custom__' : (desDraft.palette || 'Default');
    $('desCustomColsRow').style.display = useCustom ? 'flex' : 'none';
    if (useCustom) {
      ['dc1', 'dc2', 'dc3', 'dc4'].forEach((id, i) => {
        if (desDraft.custom_colors[i]) $(id).value = desDraft.custom_colors[i];
      });
    }
    $('btnDesDelete').disabled = !desEditingSavedId;
    renderDesLayers();
    pushDesignerConfig();
  }

  function renderDesLayers() {
    const box = $('desLayers');
    if (!desDraft || !desSchema) return;
    const gens = desSchema.generators || {};
    const blends = desSchema.blend_modes || ['replace', 'add', 'screen', 'max', 'multiply'];
    const mSrcs = desSchema.modulator_sources || [];
    const mTgts = desSchema.modulator_targets || [];
    const mCurves = desSchema.modulator_curves || ['linear', 'sqrt', 'pow2'];

    $('desLayerCount').textContent = `${desDraft.layers.length} / 6`;
    $('btnAddLayer').disabled = desDraft.layers.length >= 6;

    box.innerHTML = desDraft.layers.map((layer, idx) => {
      const gdef = gens[layer.generator] || { axes: [], params: [], help: '' };
      const axes = gdef.axes || [];
      const genOpts = Object.entries(gens).map(([k, v]) =>
        `<option value="${esc(k)}" ${layer.generator === k ? 'selected' : ''}>${esc(v.label || k)}</option>`
      ).join('');
      const axisHtml = axes.length
        ? `<div class="row" style="gap:4px"><select class="dl-axis" data-i="${idx}" aria-label="Geometry axis">${axes.map(a => `<option value="${esc(a)}" ${layer.axis === a ? 'selected' : ''}>Axis: ${esc(a)}</option>`).join('')}</select><button type="button" class="tip" data-tip-id="layerAxis" aria-label="Geometry Axis help">?</button></div>`
        : '';
      const blendOpts = blends.map(b => `<option value="${esc(b)}" ${layer.blend === b ? 'selected' : ''}>Blend: ${esc(b)}</option>`).join('');
      const colOpts = ['palette', 'solid', 'album_art'].map(c => `<option value="${esc(c)}" ${layer.color_source === c ? 'selected' : ''}>Color: ${esc(c)}</option>`).join('');

      const paramsHtml = (gdef.params || []).map(p => {
        const val = layer.params && layer.params[p.key] !== undefined ? layer.params[p.key] : p.default;
        const tipBtn = p.help
          ? `<button type="button" class="tip" data-tip-title="${esc(p.label)}" data-tip-text="${esc(p.help)}" aria-label="${esc(p.label)} help">?</button>`
          : '';
        if (p.type === 'select') {
          return `<label class="param-item">
            <span class="param-item-head"><span>${esc(p.label)}</span>${tipBtn}</span>
            <select class="dl-param" data-i="${idx}" data-k="${esc(p.key)}">${p.options.map(o => `<option value="${esc(o)}" ${String(val) === o ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>
          </label>`;
        }
        return `<label class="param-item">
          <span class="param-item-head"><span>${esc(p.label)}: <strong class="pv-${idx}-${esc(p.key)}">${val}</strong></span>${tipBtn}</span>
          <input class="dl-param" data-i="${idx}" data-k="${esc(p.key)}" data-t="${esc(p.type)}" type="range" min="${p.min}" max="${p.max}" step="${p.step}" value="${val}" />
        </label>`;
      }).join('');

      const modsHtml = (layer.modulators || []).map((m, mi) => {
        const isLfo = m.source === 'lfo_sine' || m.source === 'lfo_triangle';
        return `<div class="mod-row">
          <select class="dm-src" data-i="${idx}" data-m="${mi}" title="Signal source (audio feature or LFO)">${mSrcs.map(s => `<option value="${esc(s)}" ${m.source === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
          <span>&rarr;</span>
          <select class="dm-tgt" data-i="${idx}" data-m="${mi}" title="Layer parameter to modulate">${mTgts.map(t => `<option value="${esc(t)}" ${m.target === t ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select>
          <span>min</span><input class="dm-min" data-i="${idx}" data-m="${mi}" type="number" step="0.05" value="${m.min}" title="Value when signal is 0" />
          <span>max</span><input class="dm-max" data-i="${idx}" data-m="${mi}" type="number" step="0.05" value="${m.max}" title="Value when signal is 1" />
          <select class="dm-crv" data-i="${idx}" data-m="${mi}" title="Response curve">${mCurves.map(c => `<option value="${esc(c)}" ${m.curve === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
          ${isLfo ? `<span>Hz</span><input class="dm-hz" data-i="${idx}" data-m="${mi}" type="number" min="0.05" max="5" step="0.05" value="${m.lfo_hz ?? 0.4}" title="LFO oscillation rate in Hz" />` : ''}
          <button type="button" class="warn mini-btn dm-del" data-i="${idx}" data-m="${mi}" title="Remove modulator" style="margin-left:auto">&times;</button>
        </div>`;
      }).join('');

      const genTipBtn = gdef.help
        ? `<button type="button" class="tip" data-tip-title="${esc(gdef.label || layer.generator)}" data-tip-text="${esc(gdef.help)}" aria-label="Generator help">?</button>`
        : '';

      return `
        <div class="layer-card ${layer.enabled === false ? 'muted' : ''}">
          <div class="layer-hdr">
            <div class="row" style="gap:6px">
              <input type="checkbox" class="dl-en" data-i="${idx}" ${layer.enabled !== false ? 'checked' : ''} title="Enable or mute this layer" aria-label="Enable layer ${idx + 1}" />
              <span class="layer-num">#${idx + 1}</span>
              <select class="dl-gen" data-i="${idx}" aria-label="Layer generator">${genOpts}</select>
              ${genTipBtn}
            </div>
            <div class="row" style="gap:4px">
              <button type="button" class="sec mini-btn icon-btn dl-up" data-i="${idx}" ${idx === 0 ? 'disabled' : ''} title="Move earlier (lower layer)">&uarr;</button>
              <button type="button" class="sec mini-btn icon-btn dl-dn" data-i="${idx}" ${idx === desDraft.layers.length - 1 ? 'disabled' : ''} title="Move later (higher layer)">&darr;</button>
              <button type="button" class="sec mini-btn dl-dup" data-i="${idx}" ${desDraft.layers.length >= 6 ? 'disabled' : ''} title="Duplicate layer">Dup</button>
              <button type="button" class="warn mini-btn icon-btn dl-del" data-i="${idx}" ${desDraft.layers.length <= 1 ? 'disabled' : ''} title="Delete layer">&times;</button>
            </div>
          </div>

          ${gdef.help ? `<p class="layer-desc">${esc(gdef.help)}</p>` : ''}

          <div class="layer-routing">
            ${axisHtml}
            <div class="row" style="gap:4px">
              <select class="dl-blend" data-i="${idx}" aria-label="Blend mode">${blendOpts}</select>
              <button type="button" class="tip" data-tip-id="layerBlend" aria-label="Blend Mode help">?</button>
            </div>
            <div class="row" style="gap:4px">
              <select class="dl-colsrc" data-i="${idx}" aria-label="Color source">${colOpts}</select>
              <button type="button" class="tip" data-tip-id="layerColor" aria-label="Layer Color Source help">?</button>
            </div>
            ${layer.color_source === 'solid' ? `<input type="color" class="dl-solcol" data-i="${idx}" value="${esc(layer.solid_color || '#ffaa44')}" aria-label="Layer solid color" />` : ''}
          </div>

          <div class="slider-row" style="margin-top:8px">
            <span class="slider-lbl" style="width:88px">
              Opacity
              <button type="button" class="tip" data-tip-id="layerOpacity" aria-label="Layer Opacity help">?</button>
            </span>
            <input class="dl-op" data-i="${idx}" type="range" min="0" max="1" step="0.05" value="${layer.opacity}" />
            <span class="slider-val op-lbl-${idx}" style="width:42px">${Math.round(layer.opacity * 100)}%</span>
          </div>

          ${paramsHtml ? `<div class="param-grid">${paramsHtml}</div>` : ''}

          <div class="mod-section">
            <div class="row row-between">
              <span class="row" style="gap:5px;font-size:0.76rem;color:var(--text-secondary)">
                <span>Audio / LFO Modulators (${(layer.modulators || []).length})</span>
                <button type="button" class="tip" data-tip-id="layerMods" aria-label="Modulators help">?</button>
              </span>
              <button type="button" class="sec mini-btn dl-addmod" data-i="${idx}" ${(layer.modulators || []).length >= 6 ? 'disabled' : ''}>+ Modulator</button>
            </div>
            ${modsHtml}
          </div>
        </div>
      `;
    }).join('');

    // Bind layer controls
    box.querySelectorAll('.dl-en').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].enabled = e.target.checked; renderDesLayers(); pushDesignerConfig(); };
    });
    box.querySelectorAll('.dl-gen').forEach(el => {
      el.onchange = e => {
        const i = +e.target.dataset.i;
        const prev = desDraft.layers[i];
        const fresh = defaultLayer(e.target.value);
        fresh.blend = prev.blend;
        fresh.opacity = prev.opacity;
        fresh.color_source = prev.color_source;
        fresh.solid_color = prev.solid_color;
        fresh.modulators = prev.modulators;
        desDraft.layers[i] = fresh;
        renderDesLayers();
        pushDesignerConfig();
      };
    });
    box.querySelectorAll('.dl-axis').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].axis = e.target.value; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dl-blend').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].blend = e.target.value; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dl-colsrc').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].color_source = e.target.value; renderDesLayers(); pushDesignerConfig(); };
    });
    box.querySelectorAll('.dl-solcol').forEach(el => {
      el.oninput = e => { desDraft.layers[+e.target.dataset.i].solid_color = e.target.value; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dl-op').forEach(el => {
      el.oninput = e => {
        const i = +e.target.dataset.i, v = parseFloat(e.target.value);
        desDraft.layers[i].opacity = v;
        const lbl = box.querySelector(`.op-lbl-${i}`);
        if (lbl) lbl.textContent = Math.round(v * 100) + '%';
        pushDesignerConfig();
      };
    });
    box.querySelectorAll('.dl-param').forEach(el => {
      const handler = e => {
        const i = +e.target.dataset.i, k = e.target.dataset.k, t = e.target.dataset.t;
        const val = t === 'int' ? parseInt(e.target.value, 10) : (t === 'float' ? parseFloat(e.target.value) : e.target.value);
        desDraft.layers[i].params[k] = val;
        const lbl = box.querySelector(`.pv-${i}-${k}`);
        if (lbl) lbl.textContent = val;
        pushDesignerConfig();
      };
      el.oninput = handler;
      el.onchange = handler;
    });
    box.querySelectorAll('.dl-up').forEach(el => {
      el.onclick = e => {
        const i = +e.target.dataset.i;
        if (i > 0) {
          [desDraft.layers[i - 1], desDraft.layers[i]] = [desDraft.layers[i], desDraft.layers[i - 1]];
          renderDesLayers();
          pushDesignerConfig();
        }
      };
    });
    box.querySelectorAll('.dl-dn').forEach(el => {
      el.onclick = e => {
        const i = +e.target.dataset.i;
        if (i < desDraft.layers.length - 1) {
          [desDraft.layers[i + 1], desDraft.layers[i]] = [desDraft.layers[i], desDraft.layers[i + 1]];
          renderDesLayers();
          pushDesignerConfig();
        }
      };
    });
    box.querySelectorAll('.dl-dup').forEach(el => {
      el.onclick = e => {
        const i = +e.target.dataset.i;
        if (desDraft.layers.length < 6) {
          desDraft.layers.splice(i + 1, 0, deepClone(desDraft.layers[i]));
          renderDesLayers();
          pushDesignerConfig();
        }
      };
    });
    box.querySelectorAll('.dl-del').forEach(el => {
      el.onclick = e => {
        const i = +e.target.dataset.i;
        if (desDraft.layers.length > 1) {
          desDraft.layers.splice(i, 1);
          renderDesLayers();
          pushDesignerConfig();
        }
      };
    });
    box.querySelectorAll('.dl-addmod').forEach(el => {
      el.onclick = e => {
        const i = +e.target.dataset.i;
        desDraft.layers[i].modulators = desDraft.layers[i].modulators || [];
        if (desDraft.layers[i].modulators.length < 6) {
          desDraft.layers[i].modulators.push({ source: 'bass', target: 'opacity', min: 0.15, max: 1.0, curve: 'linear', lfo_hz: 0.4 });
          renderDesLayers();
          pushDesignerConfig();
        }
      };
    });
    box.querySelectorAll('.dm-src').forEach(el => {
      el.onchange = e => {
        const i = +e.target.dataset.i, m = +e.target.dataset.m;
        desDraft.layers[i].modulators[m].source = e.target.value;
        renderDesLayers();
        pushDesignerConfig();
      };
    });
    box.querySelectorAll('.dm-tgt').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].modulators[+e.target.dataset.m].target = e.target.value; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dm-min').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].modulators[+e.target.dataset.m].min = parseFloat(e.target.value) || 0; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dm-max').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].modulators[+e.target.dataset.m].max = parseFloat(e.target.value) || 1; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dm-crv').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].modulators[+e.target.dataset.m].curve = e.target.value; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dm-hz').forEach(el => {
      el.onchange = e => { desDraft.layers[+e.target.dataset.i].modulators[+e.target.dataset.m].lfo_hz = parseFloat(e.target.value) || 0.4; pushDesignerConfig(); };
    });
    box.querySelectorAll('.dm-del').forEach(el => {
      el.onclick = e => {
        desDraft.layers[+e.target.dataset.i].modulators.splice(+e.target.dataset.m, 1);
        renderDesLayers();
        pushDesignerConfig();
      };
    });
  }

  function collectDraftMeta() {
    if (!desDraft) return;
    desDraft.name = $('desName').value.trim() || 'Untitled Preset';
    desDraft.category = $('desCat').value;
    if ($('desPalette').value === '__custom__') {
      desDraft.palette = 'Default';
      desDraft.custom_colors = [$('dc1').value, $('dc2').value, $('dc3').value, $('dc4').value];
    } else {
      desDraft.palette = $('desPalette').value;
      desDraft.custom_colors = [];
    }
  }

  function pushDesignerConfig() {
    if (!desWs || desWs.readyState !== 1 || !desDraft) return;
    collectDraftMeta();
    const d = currentDev();
    const isGrp = d && d.kind === 'unified_group';
    desWs.send(JSON.stringify({
      type: 'config',
      preset: desDraft,
      device_id: (!isGrp && d) ? d.id : '',
      group_id: isGrp ? d.id : '',
      audio_mode: $('desAudioMode').value,
      bpm: +$('rngDesBpm').value,
      manual: {
        bass: +$('rngManBass').value / 100,
        mids: +$('rngManMids').value / 100,
        highs: +$('rngManHighs').value / 100,
        loudness: (+$('rngManBass').value + +$('rngManMids').value + +$('rngManHighs').value) / 300,
      },
      send_to_tree: desSendToTree,
      paused: desPaused,
      speed: +$('rngDesSpeed').value,
    }));
  }

  async function openDesigner() {
    await ensureDesignerLoaded();
    if (desWs && (desWs.readyState === 0 || desWs.readyState === 1)) return;
    desWs = new WebSocket(relWsUrl('./ws/designer'));
    desWs.binaryType = 'arraybuffer';
    desWs.onopen = () => pushDesignerConfig();
    desWs.onmessage = ev => {
      if (ev.data instanceof ArrayBuffer) {
        desFrameBytes = new Uint8Array(ev.data);
        drawDesigner3D();
      } else {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === 'meter') {
            $('mtrBass').style.width = Math.round((msg.bass || 0) * 100) + '%';
            $('mtrMids').style.width = Math.round((msg.mids || 0) * 100) + '%';
            $('mtrHighs').style.width = Math.round((msg.highs || 0) * 100) + '%';
            $('mtrPeak').style.width = Math.round(Math.max(msg.peak || 0, msg.downbeat || 0) * 100) + '%';
            if ($('desAudioMode').value === 'live') {
              $('desAudioStatus').textContent = msg.live_source === 'idle'
                ? 'Live: idle (play music)'
                : `Live: ${msg.live_source}`;
            }
          } else if (msg.type === 'tree_output') {
            desSendToTree = msg.enabled;
            updateDesTreeBtn();
            $('desStatus').textContent = msg.message;
          } else if (msg.type === 'error') {
            $('desStatus').textContent = 'Validation error: ' + msg.message;
          }
        } catch {}
      }
    };
    desWs.onclose = () => { desWs = null; };
  }

  function closeDesigner() {
    desSendToTree = false;
    updateDesTreeBtn();
    if (desWs) {
      try { desWs.close(); } catch {}
      desWs = null;
    }
  }
  window.addEventListener('beforeunload', closeDesigner);

  function drawDesigner3D() {
    const w = desCanvas.width, h = desCanvas.height;
    desCtx.clearRect(0, 0, w, h);

    // Subtle dark stage vignette
    const grad = desCtx.createRadialGradient(w * 0.5, h * 0.48, 12, w * 0.5, h * 0.5, Math.max(w, h) * 0.62);
    grad.addColorStop(0, '#0f1626');
    grad.addColorStop(1, '#05080f');
    desCtx.fillStyle = grad;
    desCtx.fillRect(0, 0, w, h);

    const leds = (currentMapData && currentMapData.leds) || [];
    if (!leds.length) return;

    const cosY = Math.cos(desYaw), sinY = Math.sin(desYaw);
    const cosP = Math.cos(desPitch), sinP = Math.sin(desPitch);
    const scale = Math.min(w, h) * (currentMapData.placement ? 0.26 : 0.43);
    const cx = w * 0.5, cy = h * 0.52;

    function project(x, y, z) {
      const zc = (z - 0.5) * 1.85;
      const rx = x * cosY - y * sinY;
      const ry = x * sinY + y * cosY;
      const rz = zc * cosP - ry * sinP;
      const depth = zc * sinP + ry * cosP;
      const persp = 3.2 / (3.2 - depth * 0.65);
      return { sx: cx + rx * scale * persp, sy: cy - rz * scale * persp, depth, persp };
    }

    // Subtle base ring
    desCtx.strokeStyle = 'rgba(148,163,184,0.12)';
    desCtx.lineWidth = 1;
    desCtx.beginPath();
    for (let i = 0; i <= 40; i++) {
      const a = (i / 40) * Math.PI * 2;
      const p = project(Math.cos(a), Math.sin(a), 0);
      if (i === 0) desCtx.moveTo(p.sx, p.sy); else desCtx.lineTo(p.sx, p.sy);
    }
    desCtx.stroke();

    const proj = leds.map(l => ({ index: l.index, ...project(l.x, l.y, l.z) }))
      .sort((a, b) => a.depth - b.depth);

    for (const p of proj) {
      let r = 24, g = 34, b = 48;
      if (desFrameBytes && desFrameBytes.length >= (p.index + 1) * 3) {
        const base = p.index * 3;
        r = desFrameBytes[base];
        g = desFrameBytes[base + 1];
        b = desFrameBytes[base + 2];
      }
      const lum = (r + g + b) / 765;
      const rad = Math.max(2.0, (2.3 + lum * 2.2) * p.persp);
      if (lum > 0.25) {
        desCtx.fillStyle = `rgba(${r},${g},${b},${(lum * 0.24).toFixed(2)})`;
        desCtx.beginPath();
        desCtx.arc(p.sx, p.sy, rad * 2.15, 0, Math.PI * 2);
        desCtx.fill();
      }
      desCtx.fillStyle = `rgb(${r},${g},${b})`;
      desCtx.beginPath();
      desCtx.arc(p.sx, p.sy, rad, 0, Math.PI * 2);
      desCtx.fill();
    }
  }

  function desSpinLoop() {
    if (desAutoSpin && !desDrag && $('tab-designer').classList.contains('active')) {
      desYaw += 0.01;
      if (desFrameBytes) drawDesigner3D();
    }
    requestAnimationFrame(desSpinLoop);
  }
  requestAnimationFrame(desSpinLoop);

  function setDesCameraActive(activeId) {
    ['btnDesSpin', 'btnDesFront', 'btnDesSide', 'btnDesTop'].forEach(id => {
      $(id).classList.toggle('selected', id === activeId);
    });
  }

  desCanvas.onpointerdown = e => {
    desDrag = { x: e.clientX, y: e.clientY, yaw: desYaw, pitch: desPitch };
    desAutoSpin = false;
    setDesCameraActive(null);
    desCanvas.style.cursor = 'grabbing';
    desCanvas.setPointerCapture(e.pointerId);
  };
  desCanvas.onpointermove = e => {
    if (!desDrag) return;
    desYaw = desDrag.yaw + (e.clientX - desDrag.x) * 0.012;
    desPitch = Math.max(-1.45, Math.min(1.45, desDrag.pitch + (e.clientY - desDrag.y) * 0.01));
    drawDesigner3D();
  };
  desCanvas.onpointerup = desCanvas.onpointercancel = () => {
    desDrag = null;
    desCanvas.style.cursor = 'grab';
  };

  $('btnDesSpin').onclick = () => { desAutoSpin = !desAutoSpin; setDesCameraActive(desAutoSpin ? 'btnDesSpin' : null); };
  $('btnDesFront').onclick = () => { desAutoSpin = false; setDesCameraActive('btnDesFront'); desYaw = 0; desPitch = 0.15; drawDesigner3D(); };
  $('btnDesSide').onclick = () => { desAutoSpin = false; setDesCameraActive('btnDesSide'); desYaw = Math.PI / 2; desPitch = 0.15; drawDesigner3D(); };
  $('btnDesTop').onclick = () => { desAutoSpin = false; setDesCameraActive('btnDesTop'); desYaw = 0; desPitch = 1.45; drawDesigner3D(); };

  $('btnDesTree').onclick = () => {
    desSendToTree = !desSendToTree;
    updateDesTreeBtn();
    pushDesignerConfig();
  };
  $('btnDesPause').onclick = () => {
    desPaused = !desPaused;
    $('btnDesPause').textContent = desPaused ? 'Resume' : 'Pause';
    pushDesignerConfig();
  };
  $('rngDesSpeed').oninput = e => { $('lblDesSpeed').textContent = e.target.value; pushDesignerConfig(); };

  $('desAudioMode').onchange = e => {
    const m = e.target.value;
    const isRhythmic = ['beat_120', 'bass_drop', 'treble_sparkle'].includes(m);
    $('desBpmRow').style.display = isRhythmic ? 'flex' : 'none';
    $('desManualBox').style.display = m === 'manual' ? 'block' : 'none';
    $('desAudioStatus').textContent = m === 'live'
      ? 'Live Music'
      : (isRhythmic ? `Synthetic ${$('rngDesBpm').value} BPM` : $('desAudioMode').selectedOptions[0].textContent);
    pushDesignerConfig();
  };
  $('rngDesBpm').oninput = e => {
    $('lblDesBpm').textContent = e.target.value;
    if (['beat_120', 'bass_drop', 'treble_sparkle'].includes($('desAudioMode').value)) {
      $('desAudioStatus').textContent = `Synthetic ${e.target.value} BPM`;
    }
    pushDesignerConfig();
  };
  ['Bass', 'Mids', 'Highs'].forEach(k => {
    $('rngMan' + k).oninput = e => { $('lblMan' + k).textContent = e.target.value + '%'; pushDesignerConfig(); };
  });

  function pulseBtn(el) {
    el.classList.remove('tap-flash');
    void el.offsetWidth;
    el.classList.add('tap-flash');
  }
  $('btnTapBeat').onclick = () => {
    pulseBtn($('btnTapBeat'));
    if (desWs && desWs.readyState === 1) desWs.send(JSON.stringify({ type: 'tap_beat' }));
  };
  $('btnTapDownbeat').onclick = () => {
    pulseBtn($('btnTapDownbeat'));
    if (desWs && desWs.readyState === 1) desWs.send(JSON.stringify({ type: 'tap_downbeat' }));
  };

  $('desPresetSelect').onchange = e => {
    const v = e.target.value;
    if (v.startsWith('saved:')) {
      const p = desSavedPresets.find(x => x.id === v.slice(6));
      if (p) loadDraftFrom(p, true);
    } else if (v.startsWith('tpl:')) {
      const t = desTemplates.find(x => x.id === v.slice(4));
      if (t) loadDraftFrom(t, false);
    }
  };
  $('btnDesNew').onclick = () => loadDraftFrom({
    id: '',
    name: 'My Custom Effect',
    category: 'both',
    palette: 'Christmas Classic',
    custom_colors: [],
    layers: [defaultLayer('wave')],
  }, false);
  $('desName').oninput = () => pushDesignerConfig();
  $('desCat').onchange = () => pushDesignerConfig();
  $('desPalette').onchange = () => {
    $('desCustomColsRow').style.display = $('desPalette').value === '__custom__' ? 'flex' : 'none';
    pushDesignerConfig();
  };
  ['dc1', 'dc2', 'dc3', 'dc4'].forEach(id => { $(id).oninput = () => pushDesignerConfig(); });

  $('btnAddLayer').onclick = () => {
    if (!desDraft || desDraft.layers.length >= 6) return;
    const nl = defaultLayer('sparkles');
    nl.blend = 'add';
    desDraft.layers.push(nl);
    renderDesLayers();
    pushDesignerConfig();
  };

  async function saveDesignerPreset(andApply) {
    collectDraftMeta();
    const payload = deepClone(desDraft);
    if (desEditingSavedId) payload.id = desEditingSavedId;
    else delete payload.id;
    const r = await api('./api/presets', payload);
    if (r.error) { $('desStatus').textContent = 'Save failed: ' + r.error; return; }
    desSavedPresets = r.presets || desSavedPresets;
    syncCustomPresetNames(desSavedPresets);
    desDraft = deepClone(r.preset);
    desEditingSavedId = r.preset.id;
    $('btnDesDelete').disabled = false;
    renderDesPresetPicker();
    $('desStatus').textContent = `Saved "${r.preset.name}" — now available in Control & Home Assistant.`;
    if (andApply) {
      if (desSendToTree) {
        desSendToTree = false;
        updateDesTreeBtn();
        pushDesignerConfig();
        await sleep(80);
      }
      if (r.preset.category === 'music') await sendCmd({ music_visualizer: r.preset.name });
      else await sendCmd({ effect: r.preset.name });
    }
  }

  $('btnDesSave').onclick = () => saveDesignerPreset(false);
  $('btnDesSaveApply').onclick = () => saveDesignerPreset(true);
  $('btnDesDelete').onclick = async () => {
    if (!desEditingSavedId) return;
    const r = await api(`./api/presets/${encodeURIComponent(desEditingSavedId)}`, null, 'DELETE');
    if (r.error) { $('desStatus').textContent = 'Delete failed: ' + r.error; return; }
    desSavedPresets = r.presets || [];
    syncCustomPresetNames(desSavedPresets);
    desEditingSavedId = null;
    $('btnDesDelete').disabled = true;
    renderDesPresetPicker();
    $('desStatus').textContent = 'Deleted preset.';
  };
  $('btnDesExport').onclick = async () => {
    collectDraftMeta();
    const txt = JSON.stringify(desDraft, null, 2);
    try {
      await navigator.clipboard.writeText(txt);
      $('desStatus').textContent = 'Copied preset JSON to clipboard.';
    } catch {
      window.prompt('Preset JSON:', txt);
    }
  };
  $('btnDesImport').onclick = () => {
    const txt = window.prompt('Paste preset JSON:');
    if (!txt) return;
    try {
      const obj = JSON.parse(txt);
      loadDraftFrom(obj, false);
      $('desStatus').textContent = 'Imported draft preset — click Save Preset to persist.';
    } catch (e) {
      $('desStatus').textContent = 'Invalid JSON: ' + e.message;
    }
  };

  // ---------- Boot ----------
  const displays = createDisplays({ relUrl, openPlayback: display => switchTab('spaces', display) });
  const spaces = createSpaces({ relUrl });
  setupMusicTargets(api);
  initQuickSwatches();
  if (location.hash === '#designer') switchTab('designer');
  if (location.hash === '#scenes') switchTab('scenes');
  if (['#mapper', '#add'].includes(location.hash)) switchTab('mapper');
  if (location.hash === '#add') {
    // Keep the form in view as the inventory and map load above Diagnostics.
    const form = $('driverSetup');
    $('driverDivider').hidden = true;
    form.classList.add('card');
    $('mapGrid').before(form);
  }
  if (location.hash === '#displays') switchTab('displays');
  if (['#playback', '#spaces', '#destinations', '#new-space'].includes(location.hash)) switchTab('spaces');
  if (location.hash === '#destinations') $('musicDestinations').open = true;
  const back = document.querySelector('.home-link');
  if (location.hash === '#designer') back.href = './home#create';
  else if (location.hash === '#destinations' && new URLSearchParams(location.search).has('destination')) {
    back.href = './home#music';
  } else if (['#mapper', '#add', '#new-space', '#displays', '#destinations', '#playback', '#spaces'].includes(location.hash)) {
    back.href = './home#setup';
  }

  api('./api/scenes').then(r => {
    allScenes = r.scenes || [];
    sceneCategories = [...new Set(allScenes.map(s => s.category))];
    $('sceneCat').innerHTML = '<option value="">All Categories</option>' +
      sceneCategories.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
    renderCategoryPills(sceneCategories);
    renderScenes();
  }).catch(() => {});

  api('./api/info').then(info => {
    if (info.error) return;
    driverSetup.update(info.drivers);
    engineInfo = {
      version: info.version || engineInfo.version,
      ddp_port: info.ddp_port ?? 4048,
      artnet_port: info.artnet_port ?? 6454,
    };
    if (info.custom_presets) syncCustomPresetNames(info.custom_presets);
    renderUI();
  }).catch(() => {});

  loadSpeechOptions();
  connectWS();
})();
