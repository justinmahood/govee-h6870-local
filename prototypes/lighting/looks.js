// Shared colors for the effect artwork, 3D lamps and palette editor.
export const looks = [
  ['Aurora', 'Wave', ['#26e7d4', '#348cfc', '#7954ff', '#d670ff', '#6154ff']],
  ['Embers', 'Shimmer', ['#9f152e', '#f3391c', '#ff8127', '#ffce64', '#f44812']],
  ['Dusk', 'Rise', ['#4920ad', '#a641e4', '#fc699f', '#ffab65', '#fe537f']],
  ['Lagoon', 'Wave', ['#112dba', '#0974fe', '#1af9fa', '#47eca3', '#16a1ca']],
  ['Sakura', 'Shimmer', ['#891553', '#ef439e', '#ffb7d6', '#ff807f', '#ac266f']],
  ['Solstice', 'Orbit', ['#954319', '#d68f49', '#ffeb9d', '#fff5cd', '#ffa044']],
  ['Glacier', 'Rise', ['#264de4', '#41c5ff', '#d9f9ff', '#86afff', '#607aee']],
  ['Iris', 'Orbit', ['#4022a4', '#9540ff', '#f19afe', '#df47ed', '#6535f7']],
].map(([name, motion, colors], i) => ({ id: 'look' + i, name, motion, colors }));
export const colors = [
  '#ff614d',
  '#ff9e4d',
  '#ffce5d',
  '#fff6d8',
  '#77ef96',
  '#2febcc',
  '#31b8ff',
  '#385bff',
  '#a167ff',
  '#eb68f7',
  '#ff568c',
  '#ffffff',
];
export const clamp = (v, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));
export const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
export const ink = (c, a = 1) => 'rgba(' + c.join(',') + ',' + a + ')';
const tau = Math.PI * 2;
function mix(p, t) {
  const x = (t - Math.floor(t)) * p.length,
    i = Math.floor(x);
  const a = p[i],
    b = p[(i + 1) % p.length];
  return a.map((v, k) => Math.round(v + (b[k] - v) * (x - i)));
}
export function sampler(look, time, brightness) {
  const p = look.colors.map(rgb);
  return (x, y, z, i) => {
    let pos = 0,
      gain = brightness;
    switch (look.motion) {
      case 'Wave':
        pos = 0.36 + 0.105 * x + 0.15 * z + 0.04 * y + 0.13 * Math.sin(y + z * 1.6 + time * 0.9) - time * 0.055;
        break;
      case 'Rise':
        pos = 0.17 + z * 0.28 - time * 0.1;
        break;
      case 'Orbit':
        pos = Math.atan2(y, x) / tau + z * 0.095 - time * 0.1;
        break;
      case 'Shimmer':
        pos = i * 0.429 + time * 0.062;
        gain *= 0.32 + 0.68 * Math.pow(0.5 + 0.5 * Math.sin(i * 41.9 + time * 2.1), 2);
        break;
    }
    const c = mix(p, pos);
    return { c, light: c.map((v) => Math.round(v * gain)), gain };
  };
}

// Draw original, deterministic miniature landscapes using the selected palette.
export function artwork(canvas, look) {
  const W = (canvas.width = 360),
    H = (canvas.height = 224),
    ctx = canvas.getContext('2d');
  const palette = look.colors.map(rgb);
  let seed = 109;
  function rnd() {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  }
  const mode = look.motion;
  const img = ctx.createImageData(W, H);
  for (let j = 0; j < H; j++)
    for (let i = 0; i < W; i++) {
      const u = i / W,
        v = j / H;
      const t = 0.54 + 0.165 * Math.sin(u * 5.2 + 1.5) + 0.075 * Math.sin(u * 8.3 + 0.1) - 0.12 * u;
      let value,
        phase,
        shine = 0;
      if (mode === 'Wave') {
        const d = v - t;
        phase = 0.2 + u * 0.67 + d * 0.44;
        value = 0.14 + Math.exp(-Math.abs(d) * 6) * 0.85;
        value +=
          0.43 * Math.exp(-Math.abs(d - 0.085 * Math.sin(u * 8)) * 61) +
          0.22 * Math.exp(-Math.abs(d + 0.11 * Math.cos(u * 7)) * 90);
        if (d < 0) value += 0.34 * Math.exp(6 * d) * rnd();
        shine = Math.exp(-Math.abs(d) * 65) * 0.74;
      } else if (mode === 'Rise') {
        const d = Math.hypot(((u - 0.6) * W) / H, v - 0.49);
        phase = 0.12 + 0.71 * v + 0.045 * Math.sin(12 * u);
        value = 0.44 + 0.56 * v + 0.52 * Math.exp(-d * 4);
        shine = d < 0.145 ? 0.9 : 0.24 * Math.exp(-6 * d);
        for (let k = 0; k < 4; k++)
          if (v > 0.62 + 0.09 * k + 0.056 * Math.sin(u * 5 + k) + 0.04 * Math.sin(8 * u + k * 3)) {
            phase = 0.18 - 0.045 * k;
            value = 0.59 - k * 0.12;
            shine = 0;
          }
      } else {
        const radius = Math.hypot(u - 0.53, (v - 0.5) * 0.72);
        const a =
          mode === 'Orbit'
            ? radius * 29 + Math.atan2(v - 0.5, u - 0.5) * 2
            : (v + 0.58 * u - 0.24 * Math.sin(5 * u + v)) * 12;
        phase = 0.18 + 0.36 * (Math.sin(a) * 0.5 + 0.5) + v * 0.16;
        value =
          0.15 +
          0.35 * Math.exp(-radius * 2) +
          0.38 * Math.pow(0.5 + 0.5 * Math.cos(a), 4) +
          0.42 * Math.pow(0.5 + 0.5 * Math.cos(a * 2.08 + 0.3), 18);
        shine = 0.46 * Math.pow(0.5 + 0.5 * Math.cos(a * 2.08 + 0.3), 58);
      }
      const color = mix(palette, phase),
        noise = (rnd() - 0.5) * 12;
      const idx = 4 * (j * W + i);
      for (let k = 0; k < 3; k++) img.data[idx + k] = color[k] * value + shine * 130 + noise;
      img.data[idx + 3] = 255;
    }
  ctx.putImageData(img, 0, 0);
  ctx.globalCompositeOperation = 'lighter';
  for (let i = 0; i < 160; i++) {
    const x = rnd() * W,
      y = rnd() * H;
    if (mode === 'Rise' && y > H * 0.49) continue;
    const radius = (mode === 'Shimmer' ? 3.6 : 1.35) * rnd() ** 2 + 0.35;
    const glow = ctx.createRadialGradient(x, y, 0, x, y, radius * 4);
    const c = palette[2];
    glow.addColorStop(0, ink(c, 0.8));
    glow.addColorStop(0.25, ink(c, 0.28));
    glow.addColorStop(1, ink(c, 0));
    ctx.fillStyle = glow;
    ctx.fillRect(x - radius * 4, y - radius * 4, radius * 8, radius * 8);
  }
}
