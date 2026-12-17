'use strict';

// Artwork for the effect picker. The stage below always uses the engine's samples.
function paintCover(canvas, effect, small = false) {
  const ctx = canvas.getContext('2d');
  canvas.width = small ? 72 : 300;
  canvas.height = small ? 58 : 240;
  if (small) ctx.scale(.24, .24);
  const palettes = {
    'Wave': ['#4932e5', '#b85bff', '#ffffff'],
    '3D: Spin': ['#da3267', '#ff9b31', '#fff3a4'],
    '3D: Rings': ['#1768ef', '#28f4d5', '#a2fff5'],
    '3D: Collider': ['#2339b2', '#14cfff', '#fff8ee'],
    '3D: Starfall': ['#9e321f', '#ffad25', '#fff7b9'],
    '3D: Kaleidoscope': ['#6415ae', '#ff2397', '#fdeaff'],
    'Stream: Rainbow': ['#6a33d5', '#ff486f', '#ffca4c'],
    'Stream: Sync Beat': ['#117797', '#4edffb', '#f0fdff'],
    'Bass Pulse': ['#5f36f0', '#ff49a8', '#ffe4fa'],
    '3D Spectrum': ['#0da788', '#15d3ff', '#f0fdff'],
    'Album Pulse': ['#c6396f', '#ff8c67', '#ffebaf'],
  };
  const tones = [
    ['#082ca2', '#49baff', '#f3fbff'], ['#9a1d2e', '#ff5e12', '#fff8b4'],
    ['#5430a9', '#d33bfc', '#fedbff'], ['#075f53', '#22f2ac', '#c7ffdb'],
  ];
  const family = /Snow|Storm|Ripples|Plane|Comet/.test(effect) ? 0 :
    /Fire|Campfire|Candy|Barber/.test(effect) ? 1 : /Matrix|Aurora|Radar|Orbit/.test(effect) ? 3 : 2;
  const [base, mid, light] = palettes[effect] || tones[family];
  const wash = ctx.createRadialGradient(175, 98, 8, 150, 120, 200);
  wash.addColorStop(0, base + 'a6');
  wash.addColorStop(1, '#111127');
  ctx.fillStyle = wash;
  ctx.fillRect(0, 0, 300, 240);
  ctx.globalCompositeOperation = 'lighter';
  ctx.translate(150, 108);
  ctx.rotate(-0.32);
  ctx.lineCap = 'round';
  const line = (color, width) => {
    ctx.lineWidth = width;
    ctx.strokeStyle = color;
    ctx.stroke();
  };
  for (let j = 0; j < 5; j++) {
    ctx.beginPath();
    let color = mid;
    if (effect === 'Stream: Sync Beat') {
      if (j === 4) break;
      if (j) color = light;
      const x = (j - 1.5) * 62;
      const top = j ? -38 : -74;
      ctx.moveTo(x - 31, 38);
      ctx.lineTo(x - 14, 38);
      ctx.lineTo(x - 14, top);
      ctx.lineTo(x + 14, top);
      ctx.lineTo(x + 14, 38);
      ctx.lineTo(x + 31, 38);
    } else if (effect === '3D: Collider') {
      if (j === 2) {
        color = light;
        ctx.moveTo(-115, 0);
        ctx.lineTo(115, 0);
      } else {
        if (j < 2) color = '#ff521b';
        const y = (j - 2) * 31;
        ctx.moveTo(-140, y);
        ctx.bezierCurveTo(-45, y, -60, y * .2, 0, y * .2);
        ctx.bezierCurveTo(60, y * .2, 45, y, 140, y);
      }
    } else if (effect === '3D: Starfall') {
      const x = (j - 2) * 47;
      const y = [24, 61, -6, 82, 34][j];
      ctx.moveTo(x, y - 105);
      ctx.lineTo(x, y + 18);
      ctx.moveTo(x - 15, y);
      ctx.lineTo(x + 15, y);
    } else if (effect === '3D: Kaleidoscope') {
      if (j % 2) color = '#10e5d9';
      for (let i = 0; i <= 4; i++) {
        const angle = j * Math.PI / 5 + i * Math.PI / 2;
        const radius = i % 2 ? 43 : 103;
        ctx.lineTo(radius * Math.cos(angle), radius * Math.sin(angle));
      }
    } else if (/Double Helix|Candy Spin|Barber/.test(effect)) {
      for (let x = -180; x < 185; x += 4) {
        const y = 57 * Math.sin(x / 40);
        if (j < 2) ctx.lineTo(x, j ? -y : y);
        else if (j === 2 && x % 20 === 0) { ctx.moveTo(x, y); ctx.lineTo(x, -y); }
      }
    } else if (/Metaballs|Orbit|Torus|Gyroid|Radar/.test(effect)) {
      ctx.ellipse(0, 0, 100, 30 + j * 7, j * .63, 0, Math.PI * 2);
    } else if (/Snow|Twinkle|Sparkle|Fireworks|Center Burst/.test(effect)) {
      for (let i = 0; i < 10; i++) {
        const a = (j * 10 + i) * 2.4;
        const r = 22 + 13 * i;
        ctx.moveTo(Math.cos(a) * r, Math.sin(a) * r);
        ctx.lineTo(Math.cos(a) * (r + (effect.includes('Burst') ? 45 : 5)), Math.sin(a) * (r + 5));
      }
    } else if (/Matrix|Storm|Fire|Campfire|Plane|Scroll/.test(effect)) {
      for (let i = -4; i <= 4; i++) {
        const x = i * 36 + j * 7;
        const y = Math.sin(i * 321 + j * 7) * 110;
        ctx.moveTo(x, y);
        ctx.lineTo(x, y + (j + 1) * 10);
      }
    } else if (/Tree Face|Singing Tree/.test(effect)) {
      if (j < 2) ctx.arc(j ? 52 : -52, -36, 12, 0, 2 * Math.PI);
      else ctx.arc(0, -10, 72 + 4 * j, .24 * Math.PI, .76 * Math.PI);
    } else if (/Rings|Bass Pulse|Ripples|Strobe/.test(effect)) {
      ctx.ellipse(0, j * 10 - 14, 32 + 30 * j, 15 + 13 * j, 0, 0, 2 * Math.PI);
    } else if (effect === '3D: Spin' || effect === 'Album Pulse') {
      for (let i = 0; i < 220; i++) {
        const a = i / 53 + j * 2 * Math.PI / 5;
        ctx.lineTo((i + 12) * Math.cos(a), (i + 12) * Math.sin(a) * .72);
      }
    } else if (/Spectrum|VU|Frequency/.test(effect)) {
      for (let x = -150; x < 160; x += 13) {
        const y = 7 + 8 * j * (1.3 + Math.sin(x / 18 + j));
        ctx.moveTo(x, -y);
        ctx.lineTo(x, y);
      }
    } else {
      const rainbow = effect === 'Stream: Rainbow';
      if (rainbow) color = ['#8964ff','#15adef','#32cd88','#ffb238','#ec317e'][j];
      const y = (j - 2) * (rainbow ? 33 : 10);
      ctx.moveTo(-210, y + 40);
      ctx.bezierCurveTo(-55, y + 95, j * 20, y - 152, 195, y + 33);
    }
    ctx.shadowColor = color;
    ctx.shadowBlur = small ? 4 : 24;
    line(color + '35', 21);
    ctx.shadowBlur = small ? 1 : 8;
    line(color + '9a', 6);
    ctx.shadowBlur = 0;
    line(light + (j === 2 ? 'dd' : '65'), 1.7);
  }
  if (!small) sprinkle(ctx, -193, -163, 386, 326, 185);
}

function sprinkle(ctx, x, y, w, h, count) {
  let seed = 73;
  const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
  for (let i = 0; i < count; i++) {
    ctx.fillStyle = 'rgba(202,208,255,' + (.12 + random() * .52) + ')';
    const r = random() * 1.3 + .3;
    ctx.fillRect(x + w * random(), y + h * random(), r, r);
  }
}

function createHomeStage(canvas, motion, reset) {
  const ctx = canvas.getContext('2d');
  const background = document.createElement('canvas');
  let points = [], counts = [], projected = [], clip, solid, fps, frame = 0, timer, highlight;
  let yaw = 0, pitch = .2, drag;
  let paused = matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Only rebuild the projection when the view changes. Keep the point index
  // so each RGB sample still belongs to its physical output after rotation.
  function project() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!points.length || !w || !h) return;
    const ratio = Math.min(devicePixelRatio, 2);
    canvas.width = background.width = Math.round(w * ratio);
    canvas.height = background.height = Math.round(h * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    const bg = background.getContext('2d');
    bg.scale(ratio, ratio);
    sprinkle(bg, 0, 0, w, h, 94);
    bg.strokeStyle = '#9aa0ff35';
    for (let r = 1; r <= 3; r++) {
      bg.beginPath();
      bg.ellipse(w / 2, h * .88, h * (.18 + r * .065), h * (.02 + r * .013), 0, 0, Math.PI * 2);
      bg.stroke();
    }
    const a = Math.cos(yaw), b = Math.sin(yaw), c = Math.cos(pitch), d = Math.sin(pitch);
    let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity;
    projected = points.map(([x, y, z], i) => {
      const u = x * a - y * b, depth = x * b + y * a, v = depth * d - z * c;
      left = Math.min(left, u);
      right = Math.max(right, u);
      top = Math.min(top, v);
      bottom = Math.max(bottom, v);
      return { x: u, y: v, depth: depth * c + z * d, index: i };
    }).sort((p, q) => p.depth - q.depth);
    const scale = Math.min(.82 * w / (right - left || .0001), .76 * h / (bottom - top || .0001));
    projected.forEach((p, i) => {
      // A sparse fixture should stay visible beside a dense point cloud.
      const size = Math.min(9, Math.max(1.25, .15 * h / Math.sqrt(counts[p.index])));
      p.x = w / 2 + (p.x - (left + right) / 2) * scale;
      p.y = h * .49 + (p.y - (top + bottom) / 2) * scale;
      p.r = size * (.77 + .47 * i / points.length);
    });
    paint();
  }

  function paint() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h || !background.width) return;
    ctx.clearRect(0, 0, w, h);
    ctx.drawImage(background, 0, 0, w, h);
    const base = 3 * points.length * frame;
    ctx.globalCompositeOperation = 'lighter';
    for (const p of projected) {
      const i = base + p.index * 3;
      const r = clip ? clip[i] : solid[0], g = clip ? clip[i+1] : solid[1], b = clip ? clip[i+2] : solid[2];
      const color = r + ',' + g + ',' + b;
      if (p.r > 3) {
        const radius = 4 * p.r;
        const glow = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, radius);
        glow.addColorStop(0, 'rgb(' + color + ')');
        glow.addColorStop(.18, 'rgba(' + color + ',.98)');
        glow.addColorStop(.25, 'rgba(' + color + ',.35)');
        glow.addColorStop(1, 'rgba(' + color + ',0)');
        ctx.fillStyle = glow;
        ctx.globalAlpha = 1;
        ctx.fillRect(p.x - radius, p.y - radius, 2 * radius, 2 * radius);
        continue;
      }
      ctx.fillStyle = 'rgb(' + color + ')';
      for (const [radius, alpha] of [[5, .045], [2.5, .12], [1, .95]]) {
        ctx.globalAlpha = alpha;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r * radius, 0, 2 * Math.PI);
        ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    if (highlight != null) {
      const point = projected.find(p => p.index === highlight);
      if (point) {
        ctx.beginPath();
        ctx.arc(point.x, point.y, point.r + 6, 0, Math.PI * 2);
        ctx.strokeStyle = '#ffcf7d';
        ctx.lineWidth = 2;
        ctx.stroke();
      }
    }
  }

  function schedule() {
    clearInterval(timer);
    if (!motion) return; // Static placement preview.
    motion.hidden = !clip;
    motion.setAttribute('aria-label', paused ? 'Resume preview' : 'Pause preview');
    motion.querySelector('path').setAttribute('d', paused ? 'M7 4l12 8-12 8Z' : 'M8 5v14M16 5v14');
    if (!clip || paused || document.hidden) return;
    timer = setInterval(() => {
      frame = (frame + 1) % (clip.length / (3 * points.length));
      paint();
    }, 1000 / fps);
  }
  document.addEventListener('visibilitychange', schedule);
  new ResizeObserver(project).observe(canvas);
  if (motion) motion.onclick = () => { paused = !paused; schedule(); };
  reset.onclick = () => { yaw = 0; pitch = .2; project(); };
  canvas.onkeydown = event => {
    if (!['ArrowRight', 'ArrowLeft', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') yaw += event.key === 'ArrowRight' ? .15 : -.15;
    else pitch += event.key === 'ArrowUp' ? .15 : -.15;
    project();
  };
  canvas.onpointerdown = event => {
    canvas.setPointerCapture(event.pointerId);
    drag = { x: event.clientX, y: event.clientY, yaw, pitch };
  };
  canvas.onpointermove = event => {
    if (!drag || !canvas.hasPointerCapture(event.pointerId)) return;
    yaw = drag.yaw + (event.clientX - drag.x) / 65;
    pitch = drag.pitch + (event.clientY - drag.y) / 90;
    project();
  };
  canvas.onlostpointercapture = () => { drag = null; };

  return {
    layout(samples, members = [], preserveView = false) {
      points = samples;
      counts = new Array(samples.length).fill(samples.length);
      for (const m of members) counts.fill(m.count, m.start, m.start + m.count);
      projected = [];
      clip = null;
      solid = [124, 129, 193];
      schedule();
      if (preserveView) project();
      else reset.click();
    },
    show(bytes, rate, color, selected) {
      highlight = selected;
      clip = bytes;
      solid = color;
      frame = 0;
      fps = rate;
      paint();
      schedule();
    },
  };
}
