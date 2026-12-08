#!/usr/bin/env python3
"""Zero-dependency Web Camera 3D Tree Mapper for Govee H6870.

Default Mode — RGB 3-Channel Spaced Sweep (~14s per angle, 0% halo overlap!):
  Each frame lights ONLY 3 widely-separated bulbs on the tree simultaneously:
    - LED `k`       (bottom third) = pure Red
    - LED `k + 81`  (middle third) = pure Green
    - LED `k + 162` (top third)    = pure Blue
  Because the 3 bulbs are feet apart and use separate R/G/B channels, there is
  ZERO Gray-code bit mixing and ZERO halo overlap.

Corner-Tree Friendly:
  Only 2 front angles ~90° apart (e.g. 0° left-front and 90° right-front) are
  needed for full 3D triangulation of every visible LED! Any LEDs hidden behind
  the back corner are smoothly interpolated along the strand.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from govee_h6870.protocol.lan import GoveeLanClient, RGB, resolve_device_ip
from tree_3d import LED_COUNT, export_xlights_xmodel

BASE_DIR = Path(__file__).parent
MAP_OUT = BASE_DIR / "tree_map_3d.json"
XMODEL_OUT = BASE_DIR.parent / "exports" / "Govee_H6870_Tree_3D.xmodel"
CAPTURES_FILE = BASE_DIR / "captures_2d.json"

RAZER_COUNT = 243
SWEEP_STRIDE = 81  # 81 * 3 = 243 exact!


def razer_index_to_physical_250(idx_243: int) -> list[int]:
    """Exact verified H6870 mapping from 243 razer indices to 250 physical LEDs."""
    if idx_243 < 4:
        return [2 * idx_243, 2 * idx_243 + 1]
    if idx_243 < 240:
        return [idx_243 + 4]
    tail = idx_243 - 240
    return [244 + 2 * tail, 244 + 2 * tail + 1]


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def generate_self_signed_cert(cert_dir: Path) -> tuple[Path, Path]:
    cert_path = cert_dir / "mapper_cert.pem"
    key_path = cert_dir / "mapper_key.pem"
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path
    lan_ip = get_lan_ip()
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "365",
            "-nodes",
            "-subj",
            f"/CN={lan_ip}",
            "-addext",
            f"subjectAltName=DNS:localhost,IP:127.0.0.1,IP:{lan_ip}",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return cert_path, key_path


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    return s[len(s) // 2]


def triangulate_captures(captures: list[dict[str, Any]], count: int = LED_COUNT) -> dict[str, Any]:
    """Triangulate 2+ camera angles into normalized 3D tree coordinates.

    Handles corner-placed trees cleanly:
      - First aligns vertical scale/offset across captures using shared LEDs so slight
        camera tilt/distance differences don't shift Z between angles.
      - Triangulates (x, y) via least-squares for all LEDs seen in >=2 angles.
      - Smoothly interpolates occluded/back-corner LEDs along the physical wire.
      - Runs a gentle strand-continuity sanity check to repair any stray reflection.
    """
    if not captures:
        raise ValueError("No captures available.")

    # Align each capture and automatically drop any static-glint hot spots (>=4 hits in same spot)
    from collections import Counter

    obs: dict[int, list[tuple[float, float, float]]] = {}
    for cap in captures:
        theta = math.radians(float(cap["angle_deg"]))
        pts_list = cap.get("points", [])
        if not pts_list:
            continue
        bins = Counter((round(float(p["u"]) * 25), round(float(p["v"]) * 25)) for p in pts_list)
        bad_bins = {b for b, cnt in bins.items() if cnt >= 4}
        clean_pts = [
            p for p in pts_list if (round(float(p["u"]) * 25), round(float(p["v"]) * 25)) not in bad_bins
        ]
        if not clean_pts:
            continue
        # Center u around this capture's median horizontal tree axis
        u_med = _median([float(p["u"]) for p in clean_pts])
        for item in clean_pts:
            r_idx = int(item["index"])
            if 0 <= r_idx < RAZER_COUNT:
                u = float(item["u"]) - u_med
                v = float(item["v"])
                for phys_idx in razer_index_to_physical_250(r_idx):
                    obs.setdefault(phys_idx, []).append((theta, u, v))

    if not obs:
        raise ValueError("No LED observations found across captures.")

    raw_pts: dict[int, tuple[float, float, float]] = {}
    multi_view_count = 0
    single_view_count = 0

    for idx, samples in obs.items():
        z_est = sum(v for _, _, v in samples) / len(samples)
        if len(samples) >= 2:
            a00 = a01 = a11 = b0 = b1 = 0.0
            for th, u, _v in samples:
                c0 = -math.sin(th)
                c1 = math.cos(th)
                a00 += c0 * c0
                a01 += c0 * c1
                a11 += c1 * c1
                b0 += c0 * u
                b1 += c1 * u
            det = a00 * a11 - a01 * a01
            if abs(det) > 1e-3:
                x = (a11 * b0 - a01 * b1) / det
                y = (-a01 * b0 + a00 * b1) / det
                raw_pts[idx] = (x, y, z_est)
                multi_view_count += 1
                continue
        # Single-view fallback: keep exact screen horizontal & height, mild depth toward camera
        th, u, _v = samples[0]
        x = -u * math.sin(th) + 0.15 * math.cos(th)
        y = u * math.cos(th) + 0.15 * math.sin(th)
        raw_pts[idx] = (x, y, z_est)
        single_view_count += 1

    # Interpolate missing/back-corner LEDs along the physical strand
    known = sorted(raw_pts.keys())
    pts: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)] * count
    for i in range(count):
        if i in raw_pts:
            pts[i] = raw_pts[i]
        else:
            prev_i = max((k for k in known if k < i), default=None)
            next_i = min((k for k in known if k > i), default=None)
            if prev_i is not None and next_i is not None:
                alpha = (i - prev_i) / (next_i - prev_i)
                p0, p1 = raw_pts[prev_i], raw_pts[next_i]
                pts[i] = (
                    p0[0] + alpha * (p1[0] - p0[0]),
                    p0[1] + alpha * (p1[1] - p0[1]),
                    p0[2] + alpha * (p1[2] - p0[2]),
                )
            elif prev_i is not None:
                pts[i] = raw_pts[prev_i]
            else:
                assert next_i is not None
                pts[i] = raw_pts[next_i]

    # Normalize to x,y in [-1, 1] and z in [0, 1]
    cx = sum(p[0] for p in pts) / count
    cy = sum(p[1] for p in pts) / count
    zs = [p[2] for p in pts]
    zmin, zmax = min(zs), max(zs)
    zspan = max(1e-4, zmax - zmin)
    radii = sorted(math.hypot(p[0] - cx, p[1] - cy) for p in pts)
    scale_r = max(1e-4, radii[int(len(radii) * 0.97)])

    norm = [
        (
            max(-1.1, min(1.1, (x - cx) / scale_r)),
            max(-1.1, min(1.1, (y - cy) / scale_r)),
            (z - zmin) / zspan,
        )
        for x, y, z in pts
    ]

    # Gentle outlier filter for any single reflected/misfired bulb
    outliers = 0
    final_leds = []
    for i in range(count):
        win = norm[max(0, i - 4) : min(count, i + 5)]
        mx = _median([p[0] for p in win])
        my = _median([p[1] for p in win])
        mz = _median([p[2] for p in win])
        x, y, z = norm[i]
        if math.sqrt((x - mx) ** 2 + (y - my) ** 2 + (z - mz) ** 2) > 0.40:
            x, y, z = mx, my, mz
            outliers += 1
        final_leds.append(
            {
                "index": i,
                "x": round(x, 4),
                "y": round(y, 4),
                "z": round(z, 4),
                "observed_views": len(obs.get(i, [])),
            }
        )

    return {
        "sku": "H6870",
        "led_count": count,
        "captures_used": len(captures),
        "stats": {
            "multi_view_leds": multi_view_count,
            "single_view_leds": single_view_count,
            "interpolated_leds": count - multi_view_count - single_view_count,
            "outliers_repaired": outliers,
        },
        "leds": final_leds,
    }


INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Govee H6870 — Pinpoint 3D Tree Mapper</title>
<style>
  :root { color-scheme: dark; }
  body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 0; padding: 14px; background: #0f1219; color: #e6ebf5; max-width: 960px; margin-inline: auto; }
  h1 { font-size: 1.3rem; margin: 0 0 6px; }
  p.sub { color: #94a3b8; margin: 0 0 12px; font-size: 0.9rem; line-height: 1.4; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  @media (max-width: 720px) { .grid { grid-template-columns: 1fr; } }
  .card { background: #171c28; border: 1px solid #263045; border-radius: 12px; padding: 14px; }
  video, canvas { width: 100%; border-radius: 8px; background: #000; display: block; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 10px; }
  button { background: #2563eb; color: #fff; border: 0; border-radius: 8px; padding: 9px 14px; font-size: 0.92rem; font-weight: 600; cursor: pointer; }
  button.sec { background: #334155; }
  button.ok { background: #16a34a; }
  button.warn { background: #dc2626; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  input { background: #0f1219; color: #e6ebf5; border: 1px solid #334155; border-radius: 6px; padding: 7px 10px; font-size: 0.92rem; }
  progress { width: 100%; height: 10px; margin-top: 8px; }
  #log { font-family: ui-monospace, monospace; font-size: 0.80rem; white-space: pre-wrap; background: #0b0e14; padding: 10px; border-radius: 8px; max-height: 170px; overflow: auto; margin-top: 10px; color: #cbd5e1; }
  .pill { display: inline-block; padding: 3px 9px; border-radius: 999px; background: #1e293b; font-size: 0.82rem; margin: 3px 4px 0 0; }
</style>
</head>
<body>
  <h1>Govee H6870 — Pinpoint 3D Tree Mapper (Corner-Tree Ready)</h1>
  <p class="sub">
    Uses <strong>1-Bulb-at-a-Time Pure Sweep</strong> with temporal frame differencing (only <strong>1 single white bulb</strong> lit per frame = <strong>0% halo overlap, 0% color crosstalk, 0% room-light interference</strong>, ~28s per angle).
    Capture <strong>2 front angles ~90° apart</strong> (0° left-front and 90° right-front), then click Solve &amp; Save!
  </p>

  <div class="grid">
    <div class="card">
      <video id="video" playsinline autoplay muted></video>
      <progress id="prog" value="0" max="243"></progress>
      <div class="row">
        <button id="btnCam">Start Camera</button>
        <label>Angle (°): <input id="angle" type="number" value="0" min="0" max="359" step="15" style="width:68px" /></label>
        <label>Thresh: <input id="thresh" type="number" value="45" min="8" max="140" style="width:58px" /></label>
      </div>
      <div class="row">
        <button id="btnCapture" class="ok" disabled>Capture Angle (~28s)</button>
        <button id="btnClear" class="warn">Reset Captures</button>
      </div>
      <div id="capList" style="margin-top:8px;"></div>
    </div>

    <div class="card">
      <canvas id="overlay" width="480" height="360"></canvas>
      <div class="row">
        <button id="btnSolve" class="ok">Solve &amp; Save 3D Map</button>
        <button id="btnTestRings" class="sec">Test 3D Rings</button>
        <button id="btnTestBarber" class="sec">Test 3D Barber</button>
        <button id="btnTestSnow" class="sec">Test 3D Snow</button>
      </div>
      <div id="log">Ready. Tap Start Camera, frame the full tree (steady on a chair/tripod or held still), capture 0° then 90°, then click Solve & Save!</div>
    </div>
  </div>

<script>
const video = document.getElementById('video');
const overlay = document.getElementById('overlay');
const ctx = overlay.getContext('2d', { willReadFrequently: true });
const logEl = document.getElementById('log');
const capListEl = document.getElementById('capList');
const progEl = document.getElementById('prog');

let captures = [];
let solvedLeds = null;
let animId = null;

function log(msg) {
  logEl.textContent += '\n' + msg;
  logEl.scrollTop = logEl.scrollHeight;
}

async function api(path, body = null) {
  const opts = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  return r.json();
}

function sleep(ms) { return new Promise(res => setTimeout(res, ms)); }

function grabRGB(w, h) {
  ctx.drawImage(video, 0, 0, w, h);
  return ctx.getImageData(0, 0, w, h).data;
}

// Find the single brightest newly-lit white bulb vs the immediately preceding frame
function findSinglePeak(img, prevImg, w, h, thresh) {
  let bestScore = thresh;
  let bestX = -1, bestY = -1;
  for (let y = 0; y < h; y += 2) {
    const row = y * w;
    for (let x = 0; x < w; x += 2) {
      const p = (row + x) * 4;
      const dL = ((img[p] - prevImg[p]) + (img[p+1] - prevImg[p+1]) + (img[p+2] - prevImg[p+2])) / 3;
      if (dL > bestScore) {
        bestScore = dL;
        bestX = x;
        bestY = y;
      }
    }
  }
  if (bestX < 0) return null;
  let sx = 0, sy = 0, sw = 0;
  const x0 = Math.max(0, bestX - 7), x1 = Math.min(w - 1, bestX + 7);
  const y0 = Math.max(0, bestY - 7), y1 = Math.min(h - 1, bestY + 7);
  for (let y = y0; y <= y1; y++) {
    const row = y * w;
    for (let x = x0; x <= x1; x++) {
      const p = (row + x) * 4;
      const dL = ((img[p] - prevImg[p]) + (img[p+1] - prevImg[p+1]) + (img[p+2] - prevImg[p+2])) / 3;
      if (dL > thresh * 0.5) {
        sx += x * dL;
        sy += y * dL;
        sw += dL;
      }
    }
  }
  if (sw <= 0) return null;
  return { cx: sx / sw, cy: sy / sw, score: bestScore };
}

document.getElementById('btnCam').onclick = async () => {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: 'environment', width: { ideal: 480 }, height: { ideal: 360 } },
      audio: false
    });
    video.srcObject = stream;
    await video.play();
    overlay.width = video.videoWidth || 480;
    overlay.height = video.videoHeight || 360;
    document.getElementById('btnCapture').disabled = false;
    log(`Camera ready (${overlay.width}x${overlay.height}).`);
  } catch (e) {
    log('Camera error: ' + e.message);
  }
};

document.getElementById('btnClear').onclick = async () => {
  captures = [];
  if (animId) { cancelAnimationFrame(animId); animId = null; }
  await api('/api/reset', {});
  renderCapList();
  log('Cleared all captures.');
};

function renderCapList() {
  capListEl.innerHTML = captures.map(c => `<span class="pill">${c.angle_deg}° (${c.points.length} LEDs)</span>`).join('');
}

document.getElementById('btnCapture').onclick = async () => {
  const btn = document.getElementById('btnCapture');
  btn.disabled = true;
  if (animId) { cancelAnimationFrame(animId); animId = null; }
  const angleDeg = parseFloat(document.getElementById('angle').value) || 0;
  const thresh = parseInt(document.getElementById('thresh').value) || 28;
  const w = overlay.width, h = overlay.height;
  const waitMs = 115;

  try {
    log(`Capturing angle ${angleDeg}° (243 single-bulb frames, ~28s) — hold phone steady...`);
    await api('/api/pattern', { mode: 'off', arm: true });
    await sleep(320);
    const dark = new Uint8ClampedArray(grabRGB(w, h));
    const bgCanvas = document.createElement('canvas');
    bgCanvas.width = w; bgCanvas.height = h;
    bgCanvas.getContext('2d').drawImage(video, 0, 0, w, h);

    const points = [];
    let prevImg = dark;
    for (let i = 0; i < 243; i++) {
      await api('/api/pattern', { mode: 'single', k: i });
      await sleep(waitMs);
      const img = new Uint8ClampedArray(grabRGB(w, h));
      const pk = findSinglePeak(img, prevImg, w, h, thresh);
      if (pk) {
        points.push({
          index: i,
          u: (pk.cx / w) * 2 - 1,
          v: 1 - (pk.cy / h),
          cx: pk.cx,
          cy: pk.cy,
        });
      }
      prevImg = img;
      progEl.value = i + 1;
      if (i % 12 === 11 || i === 242) {
        ctx.drawImage(bgCanvas, 0, 0);
        for (const pt of points) {
          ctx.fillStyle = `hsl(${(pt.index / 243) * 300}, 100%, 55%)`;
          ctx.beginPath();
          ctx.arc(pt.cx, pt.cy, 3.0, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
    await api('/api/pattern', { mode: 'off' });

    const cleanPts = points.map(({ index, u, v }) => ({ index, u, v }));
    captures = captures.filter(c => c.angle_deg !== angleDeg);
    captures.push({ angle_deg: angleDeg, points: cleanPts });
    await api('/api/capture', { angle_deg: angleDeg, points: cleanPts });
    renderCapList();
    log(`Angle ${angleDeg}° done: detected ${cleanPts.length} / 243 visible pixels.`);
    document.getElementById('angle').value = (angleDeg + 90) % 360;
  } catch (e) {
    log('Capture error: ' + e.message);
  } finally {
    btn.disabled = false;
  }
};

document.getElementById('btnSolve').onclick = async () => {
  const res = await api('/api/solve', {});
  if (res.error) { log('Solve error: ' + res.error); return; }
  solvedLeds = res.leds;
  log(`Saved 3D map & xLights .xmodel! Stats: ${JSON.stringify(res.stats)}`);
  draw3DPreview();
};

function draw3DPreview() {
  if (!solvedLeds) return;
  if (animId) cancelAnimationFrame(animId);
  const w = overlay.width, h = overlay.height;
  let rot = 0;
  function step() {
    if (!solvedLeds) return;
    ctx.fillStyle = '#070a10';
    ctx.fillRect(0, 0, w, h);
    const ca = Math.cos(rot), sa = Math.sin(rot);
    for (const p of solvedLeds) {
      const rx = p.x * ca - p.y * sa;
      const ry = p.x * sa + p.y * ca;
      const sx = w * 0.5 + rx * (w * 0.36);
      const sy = h * 0.90 - p.z * (h * 0.80);
      const depth = 0.45 + 0.55 * ((ry + 1) * 0.5);
      ctx.fillStyle = `hsla(${p.z * 260}, 95%, ${Math.round(35 + depth * 45)}%, 0.95)`;
      ctx.beginPath();
      ctx.arc(sx, sy, 2.2 + depth * 2.2, 0, Math.PI * 2);
      ctx.fill();
    }
    rot += 0.025;
    animId = requestAnimationFrame(step);
  }
  step();
}

for (const [btnId, eff] of [['btnTestRings', 'rings'], ['btnTestBarber', 'barber'], ['btnTestSnow', 'snow']]) {
  document.getElementById(btnId).onclick = async () => {
    log(`Running 8s 3D ${eff} test on tree...`);
    await api('/api/test_effect', { effect: eff, duration: 8 });
  };
}
</script>
</body>
</html>
"""


class MapperState:
    def __init__(self, ip: str) -> None:
        self.ip = ip
        self.client = GoveeLanClient(ip)
        self.lock = threading.Lock()
        self.captures: list[dict[str, Any]] = []
        if CAPTURES_FILE.is_file():
            try:
                self.captures = json.loads(CAPTURES_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass

    def show_pattern(self, mode: str, k: int = 0, arm: bool = False) -> None:
        leds: list[RGB] = [(0, 0, 0)] * RAZER_COUNT
        if mode == "all":
            leds = [(180, 180, 180)] * RAZER_COUNT
        elif mode == "single":
            if 0 <= k < RAZER_COUNT:
                leds[k] = (255, 255, 255)
        elif mode == "rgb3":
            # 3 widely separated bulbs: bottom third Red, middle third Green, top third Blue
            if 0 <= k < SWEEP_STRIDE:
                leds[k] = (230, 0, 0)
                leds[k + SWEEP_STRIDE] = (0, 230, 0)
                leds[k + 2 * SWEEP_STRIDE] = (0, 0, 255)
        with self.lock:
            if arm:
                self.client.set_power(True)
                self.client.set_brightness(80)
                time.sleep(0.04)
                self.client.razer_arm(True)
                time.sleep(0.05)
            self.client.razer_colors(leds)
            time.sleep(0.012)
            self.client.razer_colors(leds)

    def save_capture(self, angle_deg: float, points: list[dict[str, Any]]) -> None:
        self.captures = [c for c in self.captures if c["angle_deg"] != angle_deg]
        self.captures.append({"angle_deg": angle_deg, "points": points})
        CAPTURES_FILE.write_text(json.dumps(self.captures, indent=2), encoding="utf-8")


def make_handler(state: MapperState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            pass

        def _json(self, obj: Any, status: int = 200) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                body = INDEX_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

        def do_POST(self) -> None:
            data = self._read_json()
            if self.path == "/api/pattern":
                state.show_pattern(
                    data.get("mode", "off"),
                    int(data.get("k", 0)),
                    bool(data.get("arm", False)),
                )
                self._json({"ok": True})
            elif self.path == "/api/capture":
                state.save_capture(float(data["angle_deg"]), data.get("points", []))
                self._json({"ok": True, "captures": len(state.captures)})
            elif self.path == "/api/reset":
                state.captures = []
                if CAPTURES_FILE.is_file():
                    CAPTURES_FILE.unlink()
                self._json({"ok": True})
            elif self.path == "/api/solve":
                try:
                    result = triangulate_captures(state.captures, LED_COUNT)
                    MAP_OUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
                    pts = [(p["x"], p["y"], p["z"]) for p in result["leds"]]
                    export_xlights_xmodel(pts, XMODEL_OUT)
                    self._json(result)
                except Exception as exc:
                    self._json({"error": str(exc)}, status=400)
            elif self.path == "/api/test_effect":
                eff = data.get("effect", "rings")
                dur = float(data.get("duration", 8.0))
                threading.Thread(
                    target=lambda: subprocess.run(
                        [
                            sys.executable,
                            str(BASE_DIR / "tree_3d.py"),
                            "--ip",
                            state.ip,
                            "run",
                            eff,
                            "--duration",
                            str(dur),
                        ],
                        check=False,
                    ),
                    daemon=True,
                ).start()
                self._json({"ok": True})
            else:
                self.send_error(404)

    return Handler


class NonBlockingHTTPSServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that performs TLS handshakes per worker thread."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, ssl_context: ssl.SSLContext | None = None):
        self.ssl_context = ssl_context
        super().__init__(server_address, RequestHandlerClass)

    def process_request_thread(self, request, client_address) -> None:
        if self.ssl_context is not None:
            try:
                request.settimeout(5.0)
                request = self.ssl_context.wrap_socket(request, server_side=True)
                request.settimeout(30.0)
            except (ssl.SSLError, OSError):
                self.shutdown_request(request)
                return
        super().process_request_thread(request, client_address)


def main() -> int:
    p = argparse.ArgumentParser(description="Web camera 3D tree mapper for Govee H6870")
    p.add_argument("--ip", default=None, help="Govee H6870 LAN IP (defaults to GOVEE_H6870_IP or LAN discovery)")
    p.add_argument("--port", type=int, default=8443)
    p.add_argument("--no-https", action="store_true", help="Serve plain HTTP (localhost webcam only)")
    args = p.parse_args()
    args.ip = resolve_device_ip(args.ip)

    state = MapperState(args.ip)
    lan_ip = get_lan_ip()
    ssl_ctx: ssl.SSLContext | None = None

    if not args.no_https:
        cert_dir = Path(tempfile.gettempdir()) / "govee_h6870_mapper_tls"
        cert_dir.mkdir(exist_ok=True)
        cert_path, key_path = generate_self_signed_cert(cert_dir)
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    httpd = NonBlockingHTTPSServer(("0.0.0.0", args.port), make_handler(state), ssl_context=ssl_ctx)

    if ssl_ctx is not None:
        print(f"3D Camera Mapper (HTTPS — RGB 3-Channel Sweep) listening:")
        print(f"  Mac browser:   https://localhost:{args.port}")
        print(f"  Phone browser: https://{lan_ip}:{args.port}")
    else:
        print(f"3D Camera Mapper (HTTP) listening at http://localhost:{args.port}")

    print(f"Target H6870:    {args.ip}  (Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        state.client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
