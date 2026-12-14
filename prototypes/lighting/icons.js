const paths = {
  setup: 'M3 4h7v7H3zM14 4h7v7h-7zM3 15h7v6H3zM14 18h7m-3.5-3.5v7',
  lamp: 'M7 3h10l4 10H3zM12 13v8m-4 0h8m-3-8v3',
  music: 'M9 17V5l12-2v12M9 9l12-2M9 17a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0M21 15a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0',
  next: 'M5 5l10 7-10 7ZM19 5v14',
  volume: 'M3 9h4l5-5v16l-5-5H3ZM16 8q4 4 0 8m3-11q7 7 0 14',
  muted: 'M3 9h4l5-5v16l-5-5H3Zm13 0 6 6m0-6-6 6',
  audio: 'M2 11v2m4-6v10M10 3v18m4-14v10m4-12v14m4-9v4',
  file: 'M6 3h8l5 5v13H6zM13 3v6h6m-9 5h5m-5 3h4',
  control:
    'M3 6h4m4 0h10M3 12h10m4 0h4M3 18h4m4 0h10 M11 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M17 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M11 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  spaces: 'M12 2 2.8 7v10L12 22l9.2-5V7L12 2ZM3 7l9 5 9-5m-9 5v10',
  displays: 'm12 2 10 5-10 5L2 7l10-5ZM2 12l10 5 10-5M2 17l10 5 10-5',
  designer: 'm3 21 12-12m-3-3 6 6m-9-3 6 6m4-13v5m-2.5-2.5h5M4 2v5M1.5 4.5h5M19 16v6m-3-3h6',
  devices: 'M8.5 17h7m-7 3h7m-5 2h3M8.5 17c0-4-3.5-4.2-3.5-9A7 7 0 0 1 19 8c0 4.8-3.5 5-3.5 9',
  power: 'M12 2v9m6-6.2A9 9 0 1 1 6 4.8',
  sun: 'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0',
  play: 'M6 4.2a1 1 0 0 1 1.5-.9L21 11a1.1 1.1 0 0 1 0 2L7.5 20.7a1 1 0 0 1-1.5-.9Z',
  pause: 'M6 5h3v14H6zM15 5h3v14h-3z',
  expand: 'M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5',
  shrink: 'M3 9h6V3m6 0v6h6M3 15h6v6m6 0v-6h6',
  down: 'm6 9 6 6 6-6',
  right: 'm9 6 6 6-6 6',
  close: 'm6 6 12 12M6 18 18 6',
  check: 'm4 12 5 5L20 6',
  plus: 'M5 12h14M12 5v14',
  minus: 'M5 12h14',
  heart: 'M12 21 3.4 12.3C-1.2 6.5 6 0 11 5l1 1 1-1c5-5 12.2 1.5 7.6 7.3Z',
  settings:
    'm10 2-.6 2.2-2 .9-2.1-1.2L2.7 7l1.2 2.1-.8 2.1-2 .7.7 3.8 2.3.3 1.2 1.8-.6 2.3 3.4 1.8 1.7-1.7 2.2.3 1.2 2 3.6-1.3v-2.4l1.7-1.4 2.4.3 1.4-3.7-1.9-1.4-.3-2.2 1.7-1.7-2-3.4-2.3.6-1.9-1.1-.5-2.2Z M15.8 12a3.8 3.8 0 1 1-7.6 0 3.8 3.8 0 1 1 7.6 0',
  reset: 'M4 10a8.4 8.4 0 1 1 1 7M4 4v6h6',
  tree: 'M12 2 5 11h3l-5 7h18l-5-7h3L12 2Zm0 16v4',
  bridge: 'M8 3h8q5 0 5 5v8q0 5-5 5H8q-5 0-5-5V8q0-5 5-5ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0',
  speed: 'M4.5 19a10 10 0 1 1 15 0zM12 14l5-6M7 10l-1-1m6-3V4',
  move: 'M12 2v20M2 12h20M8.5 5.5 12 2l3.5 3.5M8.5 18.5 12 22l3.5-3.5M5.5 8.5 2 12l3.5 3.5m13-7L22 12l-3.5 3.5',
  orbit: 'M17 3C9-1 0 15 5 20s19-4 16-12S-2 9 3 16c2 3 7 2 10 1m0-5a1 1 0 1 1-2 0 1 1 0 1 1 2 0',
  palette: 'M21 11c0-6-5-9-10-9A10 10 0 1 0 13 22c6-1-3-7 3-7 3 0 5-1 5-4ZM7 11v.6M10 7v.6M15 7v.6M17 11v.6',
  info: 'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0ZM12 11v6m0-10v.3',
  grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
};
export const icon = (name, size = 22, filled = false) =>
  '<svg aria-hidden="true" width="' +
  size +
  '" height="' +
  size +
  '" viewBox="0 0 24 24" fill="' +
  (filled ? 'currentColor' : 'none') +
  '" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="' +
  paths[name] +
  '"/></svg>';
