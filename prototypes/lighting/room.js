import { clamp, ink } from './looks.js';

export const spaceSize = [6.4, 4.6, 2.9];
export const initialTree = [-1.96, -0.51, 0.08];
export const example = [
  [-2.45, -2.12, 2.5],
  [0.03, -2.12, 2.5],
  [2.45, -2.12, 2.5],
  [-3.07, -1.83, 1.8],
  [-3.07, 1.78, 1.8],
  [-0.83, -1.5, 1.03],
  [2.59, -1.49, 1.68],
  [2.78, 1.56, 0.23],
  [-1.6, 1.65, 0.19],
  [1.28, -2.14, 0.38],
];
const tau = 2 * Math.PI;
export const defaults = () => ({ yaw: 0.53, pitch: 0.41 });
export function syntheticTree() {
  return Array.from({ length: 500 }, (_, i) => {
    const z = 1 - Math.sqrt(1 - i / 500),
      angle = i * 0.71,
      r = 0.68 * (1 - z) + 0.02;
    return [r * Math.cos(angle), r * Math.sin(angle), z];
  });
}
const hex = (n, d = 0) => {
  const v = n + d;
  return 'rgb(' + [v, v + 3, v + 12].join(',') + ')';
};

// Orthographic camera, with positive Y toward the viewer. Units in the space are meters.
function camera(w, h, view, scope) {
  const { yaw, pitch } = view,
    a = Math.cos(yaw),
    b = Math.sin(yaw),
    c = Math.cos(pitch),
    d = Math.sin(pitch);
  const [x, y, z] = scope !== 'space' ? [1.92, 1.1, 2.72] : spaceSize;
  const scale = Math.min(
    (w - 14) / (x * Math.abs(a) + y * Math.abs(b)),
    (h - 16) / (z * c + (x * Math.abs(b) + y * Math.abs(a)) * d),
  );
  function project([x, y, z]) {
    const depth = x * b + y * a;
    return [w / 2 + (x * a - y * b) * scale, h / 2 + (depth * d - (z - 1.45) * c) * scale, depth * c + z * d];
  }
  function ground(x, y, z) {
    const u = (x - w / 2) / scale,
      v = ((y - h / 2) / scale + (z - 1.45) * c) / d;
    return [clamp(a * u + b * v, -3.1, 3.1), clamp(-b * u + a * v, -2.2, 2.2), z];
  }
  return { project, ground, scale };
}

function brushes(ctx, cam) {
  const { project, scale } = cam;
  function polygon(vertices, fill, stroke, width = 0.7) {
    ctx.beginPath();
    vertices.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    if (fill) {
      ctx.closePath();
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) {
      ctx.lineWidth = width;
      ctx.strokeStyle = stroke;
      ctx.stroke();
    }
  }
  const poly = (p, ...args) => polygon(p.map(project), ...args);
  const line = (a, b, color, width) => poly([a, b], null, color, width);
  function panel(x, y, z, w, h, color, side = false, stroke) {
    const X = side ? x : x + w,
      Y = side ? y + w : y;
    poly(
      [
        [x, y, z],
        [X, Y, z],
        [X, Y, z + h],
        [x, y, z + h],
      ],
      color,
      stroke,
    );
  }
  function floor(x, y, z, w, h, color, stroke) {
    poly(
      [
        [x, y, z],
        [x + w, y, z],
        [x + w, y + h, z],
        [x, y + h, z],
      ],
      color,
      stroke,
    );
  }
  function box(x, y, z, w, l, h, n, edge) {
    panel(x, y + l, z, w, h, hex(n, -9), false, edge);
    panel(x + w, y, z, l, h, hex(n, -19), true, edge);
    floor(x, y, z + h, w, l, hex(n, 7), edge);
  }
  function circle([x, y], r, color, stroke, width = 1) {
    ctx.beginPath();
    ctx.arc(x, y, r, 0, tau);
    if (color) {
      ctx.fillStyle = color;
      ctx.fill();
    }
    if (stroke) {
      ctx.lineWidth = width;
      ctx.strokeStyle = stroke;
      ctx.stroke();
    }
  }
  function haze([x, y], rx, ry, color, amount) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(rx, ry);
    const g = ctx.createRadialGradient(0, 0, 0.005, 0, 0, 1);
    g.addColorStop(0, ink(color, amount));
    g.addColorStop(0.48, ink(color, amount * 0.42));
    g.addColorStop(1, ink(color, 0));
    ctx.fillStyle = g;
    ctx.fillRect(-1, -1, 2, 2);
    ctx.restore();
  }
  function ellipse(x, y, z, r, color, stroke) {
    const pts = Array.from({ length: 36 }, (_, i) => [
      x + r * Math.cos((i * tau) / 36),
      y + r * Math.sin((i * tau) / 36),
      z,
    ]);
    poly(pts, color, stroke);
  }
  const fade = (p, q, from, to) => {
    const a = project(p),
      b = project(q);
    const g = ctx.createLinearGradient(a[0], a[1], b[0], b[1]);
    g.addColorStop(0, from);
    g.addColorStop(1, to);
    return g;
  };
  return { poly, line, panel, box, floor, circle, haze, ellipse, fade, project, scale };
}

// Backdrops share the same coordinates. Only the scenery changes.
function yard(ctx, cam, plan) {
  const { poly, line, panel, box, floor, circle, haze, ellipse, fade, project, scale: s } = brushes(ctx, cam);
  const [width, depth] = spaceSize;
  const left = -width / 2,
    back = -depth / 2;
  if (!plan) {
    const [cx, cy] = project([0, 0, 1.45]);
    haze([cx, cy * 0.7], cx, cy, [57, 93, 146], 0.58);
    for (let i = 1; i <= 96; i++) {
      const xy = [((i * 0.618) % 1) * cx * 2, ((i * 0.317) % 1) * cy];
      circle(xy, 0.4 + (i % 4) * 0.13, '#ccdeff88');
    }
  }
  box(left, back, -0.12, width, depth, 0.12, 27, '#72889c88');
  floor(left, back, 0, width, depth, fade([left, back, 0], [0, -back, 0], '#112136', '#244748'));
  // Stepping stones and a low border.
  for (let i = 0; i < 9; i++) {
    const y = -2.22 + i * 0.5;
    const x = -0.41 + 0.48 * Math.sin(i * 0.4);
    box(x, y, 0, 0.82, 0.42, 0.025, 61, '#72919970');
  }
  for (const x of [left + 0.27, -left - 0.27]) {
    for (let i = 0; i < 9; i++) {
      const y = -2 + i * 0.5;
      ellipse(x, y, 0.02, 0.26, '#0b1a2b');
      circle(project([x, y, 0.16]), s * (0.18 + 0.06 * Math.cos(i * 4)), '#1c3a3e', '#32625c');
    }
  }
  if (plan) return;
  for (let i = 0; i < 8; i++) box(left, back + i * 0.64, 0, 0.08, 0.08, 0.77, 66);
  for (const z of [0.27, 0.59]) box(left, back, z, 0.08, depth, 0.08, 62);

  // Gabled front with a recessed door and two warm windows.
  const y = back + 0.02;
  panel(-1.6, y, 0, 3.2, 1.92, '#353e58', false, '#78839a');
  for (let i = 1; i < 13; i++) line([-1.6, y, i * 0.15], [1.6, y, i * 0.15], '#222c46');
  const roof = [
    [-1.75, y, 1.86],
    [0, y, 2.88],
    [1.75, y, 1.86],
  ];
  poly(roof, '#252e4a');
  poly(roof, null, '#8195b0', s * 0.075);
  circle(project([0, y, 2.23]), s * 0.15, '#18213a', '#9aabc1');
  panel(-0.36, y, 0, 0.72, 1.59, '#152239', false, '#8597a9');
  panel(-0.24, y, 0.97, 0.48, 0.47, '#a57556');
  circle(project([0.2, y, 0.72]), 0.032 * s, '#ebc68d');
  for (const x of [-1.06, 1.06]) {
    panel(x - 0.35, y, 0.55, 0.7, 0.94, fade([x, y, 0.55], [x, y, 1.49], '#975a46', '#dfac83'), false, '#a4a2ad');
    panel(x - 0.02, y, 0.55, 0.04, 0.94, '#343642');
    panel(x - 0.35, y, 1.02, 0.7, 0.04, '#343642');
    box(x - 0.4, y, 0.5, 0.8, 0.08, 0.05, 88);
    haze(project([x, y, 1]), s * 0.84, s, [255, 166, 97], 0.26);
  }
}

// Furniture, floor and architecture are cached until the camera moves.
function interior(ctx, cam, plan) {
  const { poly, line, panel, box, floor, circle, haze, ellipse, fade, project, scale: s } = brushes(ctx, cam);
  const a = -3.2,
    b = -2.3,
    W = 6.4,
    D = 4.6,
    H = 2.9;
  box(a, b, -0.12, W, D, 0.12, 28, '#868cb12e');
  floor(a, b, 0, W, D, fade([a, b, 0], [0, 2.3, 0], '#141526', '#343448'));
  for (let j = 0; j < 17; j++) {
    const y = b + (j * D) / 17;
    line([a, y, 0], [-a, y, 0], '#09081670', 0.55);
    for (let i = 0; i < 3; i++) {
      const x = a + ((j * 1.77 + i * 2.14) % W);
      line([x, y, 0], [x, y + D / 17, 0], '#0c0c1838', 0.5);
    }
  }
  if (!plan) {
    panel(a, b, 0, D, H, fade([a, b, 0], [a, 1, H], '#141329', '#26325a'), true, '#646987');
    panel(a, b, 0, W, H, fade([a, b, 0], [2, b, H], '#17142f', '#36274c'), false, '#6c6084');
    // A recessed window with a distant city at night.
    panel(a + 0.01, -1.44, 0.33, 2.86, 2.24, '#090e1b', true, '#46577a');
    panel(a + 0.02, -1.37, 0.4, 2.72, 2.1, fade([a, 0, 0.4], [a, 0, 2.5], '#3d6495', '#080b27'), true);
    for (let i = 0; i < 29; i++) {
      const top = 0.58 + 0.87 * (0.5 + 0.5 * Math.sin(i * 31.9 + Math.cos(i * 5.4) * 8));
      const y = -1.37 + (i * 2.72) / 29;
      panel(a + 0.024, y, 0.4, 0.098, top - 0.4, '#0c182e', true);
      for (let j = 0.49; j < top - 0.04; j += 0.105)
        if (Math.sin(i * j * 134) > 0.45)
          circle(project([a + 0.04, y + 0.05, j]), s * 0.009, i % 3 ? '#f5d2a4ad' : '#89cbfd');
    }
    for (let i = 0; i <= 4; i++) panel(a + 0.05, -1.38 + i * 0.68, 0.4, 0.03, 2.1, '#0e1324', true);
    panel(a + 0.05, -1.37, 1.88, 2.72, 0.035, '#0e1324', true);
    box(a, -1.46, 0.33, 0.12, 2.91, 0.055, 56);
    // Slatted wood and a framed landscape on the far wall.
    for (let i = 0; i < 12; i++) panel(1.81 + 0.115 * i, b + 0.02, 0, 0.056, H, '#130f23a8');
    box(-0.48, b, 0.96, 1.97, 0.06, 1.38, 13, '#847597');
    panel(-0.4, b + 0.064, 1.04, 1.81, 1.22, fade([0, b, 1.05], [0, b, 2.26], '#ed928c', '#31215b'));
    circle(project([0.78, b + 0.068, 1.84]), s * 0.135, '#ffcdad');
    for (let k = 0; k < 3; k++) {
      const hills = [[-0.4, b + 0.08, 1.04]];
      for (let i = 0; i <= 34; i++)
        hills.push([
          -0.4 + (i * 1.81) / 34,
          b + 0.08,
          1.61 - k * 0.17 + 0.1 * Math.sin(i * 0.27 + 2 * k) + 0.03 * Math.cos(i * 0.43),
        ]);
      poly([...hills, [1.41, b + 0.08, 1.04]], ['#653369', '#442953', '#25183d'][k]);
    }
    box(a, b, 0, W, 0.04, 0.08, 29);
    box(a, b, 0, 0.04, D, 0.08, 29);
    line([a, b, H], [a, -b, H], '#aebdea80', 1.7);
    line([a, b, H], [-a, b, H], '#a295ce70', 1.7);
    line([a, -b, 0], [a, -b, H], '#91a8d17d', 1.3);
    line([-a, b, 0], [-a, b, H], '#9787aa7d', 1.3);
  }
  // Woven rug.
  floor(-1.05, -0.73, 0.012, 3.83, 2.38, '#323451', '#65617f');
  for (let i = 0; i < 4; i++) {
    const v = 0.052 + i * 0.028;
    floor(-1.05 + v, -0.73 + v, 0.014, 3.83 - 2 * v, 2.38 - 2 * v, null, '#9792aa65');
  }
  for (let i = 0; i < 18; i++) {
    const x = -0.76 + i * 0.18;
    line([x, -0.52, 0.016], [x, 1.43, 0.016], '#acafdb1c', 0.65);
  }
  const soft = '#9c94c139';
  // Sofa and shadow.
  haze(project([0.74, -1.25, 0.02]), 2.26 * s, 0.64 * s, [0, 0, 8], 0.95);
  box(-0.49, -2.02, 0.08, 2.68, 1.04, 0.28, 38, soft);
  box(-0.47, -2.03, 0.29, 2.64, 0.22, 0.6, 63, soft);
  for (let i = 0; i < 3; i++) {
    const x = -0.28 + i * 0.755;
    box(x, -1.8, 0.35, 0.74, 0.8, 0.15, 76, soft);
    box(x, -1.86, 0.5, 0.74, 0.21, 0.32, 69, soft);
  }
  for (const x of [-0.51, 1.99]) box(x, -2.01, 0.29, 0.21, 1.04, 0.36, 59, soft);
  for (const [x, n] of [
    [-0.2, 92],
    [1.49, 109],
  ]) {
    const y = -1.57;
    poly(
      [
        [x, y, 0.52],
        [x + 0.36, y, 0.5],
        [x + 0.42, y - 0.14, 0.78],
        [x + 0.07, y - 0.13, 0.88],
      ],
      hex(n),
      '#b2b2cf66',
    );
  }
  // Round table with books.
  const x = 0.73,
    y = 0.27;
  haze(project([x, y, 0.04]), 0.94 * s, 0.36 * s, [3, 2, 11], 0.95);
  for (let j = 0; j < 3; j++) {
    const u = x + 0.39 * Math.cos((j * tau) / 3),
      v = y + 0.39 * Math.sin((j * tau) / 3);
    line([u, v, 0.03], [u, v, 0.36], '#151222', s * 0.056);
  }
  ellipse(x, y, 0.34, 0.6, '#140e19');
  ellipse(x, y, 0.4, 0.6, '#694b50', '#98797d');
  box(0.48, 0.16, 0.4, 0.44, 0.28, 0.048, 27);
  box(0.51, 0.14, 0.45, 0.36, 0.26, 0.04, 111);
  ellipse(1.04, 0.2, 0.43, 0.092, '#1a1b2c');
  ellipse(1.04, 0.2, 0.54, 0.085, '#9395ab');
  box(-1.16, -1.84, 0.02, 0.66, 0.67, 0.48, 38, soft);
  box(-1.18, -1.87, 0.49, 0.7, 0.71, 0.07, 65, soft);
  // Broad leaves by the window.
  haze(project([-2.71, 1.62, 0.03]), 0.71 * s, 0.23 * s, [0, 0, 10], 0.82);
  box(-2.96, 1.26, 0.04, 0.48, 0.51, 0.45, 58, soft);
  for (let i = 0; i < 23; i++) {
    const phi = i * 2.4,
      z = 0.66 + 0.76 * (((i * 13) % 23) / 23),
      r = 0.23 + 0.29 * Math.abs(Math.cos(i * 5));
    const X = -2.72 + r * Math.cos(phi),
      Y = 1.52 + r * Math.sin(phi);
    const root = [-2.72, 1.52, 0.47],
      mid = [(X - 2.72) / 2, (Y + 1.52) / 2, z - 0.11];
    line(root, mid, '#1c4949', 1.1);
    poly(
      [mid, [X - 0.09, Y - 0.08, z], [X, Y, z + 0.15], [X + 0.09, Y + 0.09, z]],
      ['#246960', '#328577', '#1c5354'][i % 3],
    );
  }
  line([a, -b, 0], [-a, -b, 0], '#b0b5ed4a', 1.2);
  line([-a, -b, 0], [-a, b, 0], '#b0b5ed3b', 1.2);
}

function spruce(b, origin) {
  const { project, scale: s, haze, ellipse, box } = b;
  const [x, y, z] = origin;
  haze(project([x, y, 0]), s * 1.14, s * 0.42, [0, 0, 6], 0.95);
  box(x - 0.09, y - 0.09, z, 0.18, 0.18, 0.31, 32);
  ellipse(x, y, z, 0.43, '#141621', '#455056');
  for (let k = 0; k < 10; k++) {
    const r = 0.8 - k * 0.073;
    const base = z + 0.16 + k * 0.221;
    const tip = project([x, y, Math.min(z + 2.58, base + r * 0.68 + 0.45)]);
    const ring = [];
    for (let j = 0; j < 60; j++) {
      const a = (tau * j) / 60 + k * 1.251;
      const rr = r * (0.78 + 0.22 * (j % 2) + 0.1 * Math.sin(a * 7));
      ring.push(project([x + rr * Math.cos(a), y + rr * Math.sin(a), base + 0.065 * Math.sin(23 * a)]));
    }
    const faces = ring.map((p, i) => [p, ring[(i + 1) % ring.length]]).sort(([a], [b]) => a[2] - b[2]);
    faces.forEach(([p, q], j) => {
      const v = j % 5;
      polyScreen(b, [tip, p, q], 'rgb(' + (10 + v) + ',' + (30 + v * 4) + ',' + (34 + v * 3) + ')');
    });
  }
}

function polyScreen(b, pts, color) {
  const ctx = b.ctx;
  ctx.beginPath();
  pts.forEach(([u, v], i) => (i ? ctx.lineTo(u, v) : ctx.moveTo(u, v)));
  ctx.closePath();
  ctx.fillStyle = color;
  ctx.fill();
}

const glowSprites = new Map();
function sprite(c) {
  const v = c.map((n) => Math.round(n / 32) * 32),
    key = v.join();
  if (glowSprites.has(key)) return glowSprites.get(key);
  const item = document.createElement('canvas');
  item.width = item.height = 40;
  const ctx = item.getContext('2d');
  const g = ctx.createRadialGradient(20, 20, 0, 20, 20, 20);
  for (const [t, a] of [
    [0, 1],
    [0.16, 0.88],
    [0.35, 0.28],
    [0.66, 0.056],
    [1, 0],
  ])
    g.addColorStop(t, ink(v, a));
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 40, 40);
  glowSprites.set(key, item);
  return item;
}

function lamp(b, position, index, color, plan, outdoor) {
  const { ctx, project, scale: s, line, circle, haze, ellipse, poly } = b;
  const { c, gain } = color,
    [x, y, z] = position,
    p = project(position);
  const base = project([x, y, 0]);
  const freestanding = !plan && (index === 5 || index === 6);
  if (freestanding) {
    ellipse(x, y, 0.035, 0.18, '#1e1925', '#857696');
    line([x, y, 0], position, '#292239', 0.049 * s);
    line([x, y, 0], position, '#a596b1', 0.015 * s);
  }
  ctx.globalCompositeOperation = 'lighter';
  if (!plan && index < 5) {
    const side = index > 2;
    const low = Math.max(0, z - 2.1);
    const foot = project([x, y, low]);
    const a = side ? [x, y - 0.97, low] : [x - 0.97, y, low];
    const d = side ? [x, y + 0.97, low] : [x + 0.97, y, low];
    const g = ctx.createLinearGradient(p[0], p[1], foot[0], foot[1]);
    g.addColorStop(0, ink(c, 0.53 * gain));
    g.addColorStop(1, ink(c, 0));
    poly([position, a, d], g);
  }
  haze(base, 1.64 * s, 0.69 * s, c, 0.37 * gain);
  haze(p, s * 1.46, s * 1.48, c, 0.53 * gain);
  haze(p, s * 0.62, s * 0.62, c, 0.63 * gain);
  ctx.globalCompositeOperation = 'source-over';
  if (freestanding && outdoor) {
    circle(p, s * 0.16, gain ? ink(color.light) : '#635772', '#e2e1ff99');
    ellipse(x, y, z - 0.14, 0.11, '#21273c', '#657188');
  } else if (freestanding) {
    const r = index === 5 ? 0.165 : 0.24;
    const top = project([x, y, z + 0.16]),
      bot = project([x, y, z - 0.16]);
    polyScreen(
      b,
      [
        [top[0] - r * s * 0.76, top[1]],
        [top[0] + r * s * 0.76, top[1]],
        [bot[0] + r * s, bot[1]],
        [bot[0] - r * s, bot[1]],
      ],
      gain ? ink(color.light) : '#635772',
    );
    ellipse(x, y, z + 0.16, r * 0.76, gain ? ink(c) : '#746688');
    haze(p, s * 0.28, s * 0.29, [255, 248, 235], gain);
  } else {
    circle(p, s * 0.084, '#272534');
    circle(p, s * 0.068, gain ? ink(color.light) : '#5a5969');
    circle(p, s * 0.039, ink([255, 255, 255], gain));
  }
  ctx.globalCompositeOperation = 'lighter';
  haze(p, s * 0.27, s * 0.27, c, 0.62 * gain);
  ctx.globalCompositeOperation = 'source-over';
}

function soloStage(ctx, cam, tree) {
  const b = { ctx, ...brushes(ctx, cam) };
  const { ellipse, scale: s, haze, circle, project } = b;
  const w = project([0, 0, 1.45])[0] * 2,
    h = project([0, 0, 1.45])[1] * 2;
  for (let i = 0; i < 148; i++) {
    const xy = [(((i * 73.3) % 149) / 149) * w, (((i * 33.571) % 151) / 151) * h];
    const light = 0.2 + 0.16 * Math.sin(6.65 * i);
    circle(xy, 0.5 + (i % 7) * 0.09, ink([188, 205, 255], light));
    if (i % 5 === 0) haze(xy, s * 0.095, s * 0.095, [158, 159, 244], light * 0.46);
  }
  const base = project([0, 0, 0.09]);
  haze(base, 2 * s, 0.36 * s, [78, 69, 161], 0.52);
  for (let i = 0; i < 3; i++) ellipse(0, 0, 0.05, 0.92 + i * 0.16, null, '#978cff36');
  ellipse(0, 0, 0.055, 0.89, '#18182c', '#696291');
  ellipse(0, 0, 0.09, 0.89, '#32324e', '#9591c0');
  if (tree) spruce(b, [0, 0, 0.1]);
}
function soloLamp(b, color) {
  const { ctx, project, haze, scale: s, ellipse, line } = b;
  const { c, gain, light } = color;
  const p = project([0, 0, 1.96]),
    base = project([0, 0, 0.12]);
  ellipse(0, 0, 0.15, 0.37, '#18192e', '#64627b');
  ellipse(0, 0, 0.2, 0.33, '#494568', '#7f789c');
  line([0, 0, 0.2], [0, 0, 2], '#86869c', s * 0.074);
  line([0, 0, 0.2], [0, 0, 2], '#e7dcdb', s * 0.019);
  ctx.globalCompositeOperation = 'lighter';
  haze(p, 2.15 * s, 2.05 * s, c, 0.69 * gain);
  haze(base, 1.49 * s, 0.41 * s, c, 0.67 * gain);
  const fill = ctx.createLinearGradient(0, p[1], 0, base[1]);
  fill.addColorStop(0, ink(c, 0.76 * gain));
  fill.addColorStop(1, ink(c, 0.03 * gain));
  polyScreen(
    b,
    [
      [p[0] - 0.36 * s, p[1]],
      [p[0] + 0.36 * s, p[1]],
      [base[0] + 1.14 * s, base[1]],
      [base[0] - 1.14 * s, base[1]],
    ],
    fill,
  );
  const a = project([0, 0, 2.4]),
    d = project([0, 0, 1.61]);
  const shade = ctx.createLinearGradient(p[0] - 0.6 * s, 0, p[0] + 0.6 * s, 0);
  shade.addColorStop(0, ink(light, 0.52));
  shade.addColorStop(0.45, ink(light));
  shade.addColorStop(1, ink(light, 0.47));
  ellipse(0, 0, 1.61, 0.63, ink(light, 0.5), '#aea6c8');
  polyScreen(
    b,
    [
      [a[0] - 0.46 * s, a[1]],
      [a[0] + 0.46 * s, a[1]],
      [d[0] + 0.63 * s, d[1]],
      [d[0] - 0.63 * s, d[1]],
    ],
    shade,
  );
  ellipse(0, 0, 2.4, 0.46, ink(light, 0.83), '#c7c5df');
  haze(p, s * 0.76, s * 0.75, [255, 249, 228], 0.8 * gain);
  ctx.globalCompositeOperation = 'source-over';
}

export class Scene {
  constructor(canvas, tree) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.tree = tree;
    this.backdrop = document.createElement('canvas');
    this.view = defaults();
    this.key = '';
  }
  render(scene) {
    const { canvas, ctx, backdrop } = this;
    const w = canvas.clientWidth,
      h = canvas.clientHeight;
    if (!w || !h) return;
    const { scope, outdoor, plan, layout, selection, samples, active, highlight, markers } = scene;
    const tree = samples[0] || samples[11];
    const visible = (i) => (i === 0 ? !!tree : !!samples[i]);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const view = plan
      ? { yaw: 0, pitch: Math.PI / 2 }
      : scope === 'space'
        ? this.view
        : { ...this.view, pitch: this.view.pitch * 0.55 };
    const key = [w, h, dpr, scope, outdoor, !!tree, plan, view.yaw, view.pitch, layout.tree.join()].join('/');
    const cam = (this.cam = camera(w, h, view, scope));
    const b = { ctx, ...brushes(ctx, cam) };
    const { project, scale: s, haze, circle, line } = b;
    if (this.key !== key) {
      this.key = key;
      canvas.width = backdrop.width = Math.round(w * dpr);
      canvas.height = backdrop.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const bg = backdrop.getContext('2d');
      bg.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (scope === 'space') {
        if (outdoor) yard(bg, cam, plan);
        else interior(bg, cam, plan);
        if (!plan && tree) spruce({ ctx: bg, ...brushes(bg, cam) }, layout.tree);
      } else {
        soloStage(bg, cam, scope === 'tree');
      }
      const o = scope === 'tree' ? [0, 0, 0.1] : layout.tree;
      this.leds = this.tree
        .map(([x, y, z], i) => {
          const xyz = [o[0] + x * 1.18, o[1] + (y + 0.26) * 0.92, o[2] + 0.15 + z * 2.26];
          const world = xyz.map((v, j) => v + layout.tree[j] - o[j]);
          return { xyz: world, p: project(xyz), i };
        })
        .sort((a, b) => a.p[2] - b.p[2]);
    }
    ctx.clearRect(0, 0, w, h);
    ctx.drawImage(backdrop, 0, 0, w, h);
    if (scope === 'lamp') {
      this.handles = [];
      const channel = active[0];
      soloLamp(b, samples[channel](...layout.hue[channel - 1], channel - 1));
      return;
    }
    const positions = [layout.tree, ...layout.hue];
    this.handles = positions.map((pos, i) => project(i === 0 && !plan ? [pos[0], pos[1], pos[2] + 1.2] : pos));
    if (scope !== 'tree')
      layout.hue.forEach((pos, i) => {
        if (!samples[i + 1]) return;
        const color = samples[i + 1](...pos, i);
        if (plan) color.gain *= 0.34;
        lamp(b, pos, i, color, plan, outdoor);
      });
    if (tree) {
      const [x, y, z] = scope === 'tree' ? [0, 0, 0.1] : layout.tree;
      ctx.globalCompositeOperation = 'lighter';
      const light = tree(...layout.tree, 0);
      haze(project([x, y, z]), s * 1.45, s * 0.52, light.c, light.gain * 0.48);
      haze(project([x, y, z + 1.12]), s * 1.21, s * 1.92, light.c, light.gain * 0.27);
      for (const { xyz, p, i } of this.leds) {
        const strand = samples[i < 250 ? 0 : 11];
        if (!strand) continue;
        const { c, gain } = strand(...xyz, i);
        const radius = clamp(s * (scope === 'tree' ? 0.061 : 0.092), 2.4, 10) * (1 + 0.18 * Math.sin(i * 768.32));
        if (gain) {
          ctx.globalAlpha = clamp(
            gain * (plan ? 0.23 : scope === 'tree' ? 0.74 : 0.84) * (0.98 + 0.16 * Math.cos(i * 85.2)),
          );
          ctx.drawImage(sprite(c), p[0] - radius, p[1] - radius, radius * 2, radius * 2);
          ctx.fillStyle = '#a7c7e0';
          const a = radius * 0.28;
          ctx.fillRect(p[0] - a / 2, p[1] - a / 2, a, a);
        } else if (scope === 'tree') circle(p, 1.2, '#686579');
      }
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = 'source-over';
      if (!plan) {
        const v = project([x, y, z + 2.62]),
          star = [];
        for (let i = 0; i < 10; i++) {
          const t = (i * Math.PI) / 5,
            r = s * (i % 2 ? 0.078 : 0.183);
          star.push([v[0] + Math.sin(t) * r, v[1] - Math.cos(t) * r]);
        }
        haze(v, s * 0.53, s * 0.53, [255, 203, 123], light.gain * 0.76);
        polyScreen(b, star, light.gain ? '#ffe9b0' : '#70645e');
      }
    }
    if (markers) {
      const entries = new Map();
      positions.forEach((xyz, i) => {
        if (!visible(i)) return;
        const k = xyz.join();
        if (!entries.has(k)) entries.set(k, []);
        entries.get(k).push(i);
      });
      for (const ids of entries.values()) {
        const active = ids.includes(selection),
          i = active ? selection : ids[0],
          p = this.handles[i];
        circle(p, active ? 13 : 10, active ? '#e3dfff' : '#131723df', active ? '#fff' : '#ffffff99', 1.3);
        ctx.fillStyle = active ? '#1b1729' : '#fff';
        ctx.font = 'bold 11px system-ui';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(ids.length > 1 ? '×' + ids.length : i || 'T', p[0], p[1]);
      }
    }
    if (highlight !== null) {
      this.handles.forEach((p, i) => {
        if (!visible(i) || (i === 0) !== (highlight !== 2)) return;
        circle(p, 17, null, 'white', 1.7);
      });
    }
  }
}
