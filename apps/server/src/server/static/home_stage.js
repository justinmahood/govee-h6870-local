'use strict';

// Artwork for the effect picker. The stage below always uses the engine's samples.
function paintCover(canvas, effect) {
  const ctx = canvas.getContext('2d');
  canvas.width = 300;
  canvas.height = 240;
  const palettes = {
    'Wave': ['#4932e5', '#b85bff', '#ffffff'],
    '3D: Spin': ['#da3267', '#ff9b31', '#fff3a4'],
    '3D: Rings': ['#1768ef', '#28f4d5', '#a2fff5'],
    'Stream: Rainbow': ['#6a33d5', '#ff486f', '#ffca4c'],
    'Bass Pulse': ['#5f36f0', '#ff49a8', '#ffe4fa'],
    '3D Spectrum': ['#0da788', '#15d3ff', '#f0fdff'],
    'Album Pulse': ['#c6396f', '#ff8c67', '#ffebaf'],
  };
  const [base, mid, light] = palettes[effect] || palettes.Wave;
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
    if (effect === '3D: Rings' || effect === 'Bass Pulse') {
      ctx.ellipse(0, j * 10 - 14, 32 + 30 * j, 15 + 13 * j, 0, 0, 2 * Math.PI);
    } else if (effect === '3D: Spin' || effect === 'Album Pulse') {
      for (let i = 0; i < 220; i++) {
        const a = i / 53 + j * 2 * Math.PI / 5;
        ctx.lineTo((i + 12) * Math.cos(a), (i + 12) * Math.sin(a) * .72);
      }
    } else if (effect === '3D Spectrum') {
      for (let x = -150; x < 160; x += 13) {
        const y = 7 + 8 * j * (1.3 + Math.sin(x / 18 + j));
        ctx.moveTo(x, -y);
        ctx.lineTo(x, y);
      }
    } else {
      const rainbow = effect === 'Stream: Rainbow';
      const y = (j - 2) * (rainbow ? 33 : 10);
      ctx.moveTo(-210, y + 40);
      ctx.bezierCurveTo(-55, y + 95, j * 20, y - 152, 195, y + 33);
    }
    const color = effect === 'Stream: Rainbow' ? ['#8964ff','#15adef','#32cd88','#ffb238','#ec317e'][j] : mid;
    ctx.shadowColor = color;
    ctx.shadowBlur = 24;
    line(color + '35', 21);
    ctx.shadowBlur = 8;
    line(color + '9a', 6);
    ctx.shadowBlur = 0;
    line(light + (j === 2 ? 'dd' : '65'), 1.7);
  }
  sprinkle(ctx, -193, -163, 386, 326, 185);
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
  let points = [], counts = [], projected = [], clip, solid, fps, frame = 0, timer;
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
  }

  function schedule() {
    clearInterval(timer);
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
  motion.onclick = () => { paused = !paused; schedule(); };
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
    layout(samples, members = []) {
      points = samples;
      counts = new Array(samples.length).fill(samples.length);
      for (const m of members) counts.fill(m.count, m.start, m.start + m.count);
      projected = [];
      clip = null;
      solid = [124, 129, 193];
      schedule();
      reset.click();
    },
    show(bytes, rate, color) {
      clip = bytes;
      solid = color;
      frame = 0;
      fps = rate;
      paint();
      schedule();
    },
  };
}
