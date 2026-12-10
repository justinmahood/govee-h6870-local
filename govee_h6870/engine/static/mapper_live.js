(() => {
  'use strict';

  /**
   * Continuous Handheld Live-Video 3D LED Mapper
   *
   * Pipeline:
   * 1. Engine cycles a GF(3) error-correcting RGB structured-light beacon (Sync White + 9-10 RGB slots)
   *    over /ws/mapper so every visible LED stays brightly lit on every frame.
   * 2. Browser detects local-contrast LED blobs at 30 FPS, extracts unclipped halo chroma (R, G, B),
   *    calibrates per-bulb white balance from Sync White, and tracks moving LEDs via median optical flow.
   * 3. Every ~2s burst produces an instantaneous midpoint-timestamped keyframe with 1-error Hamming
   *    correction & 1-erasure recovery, streamed to the engine's live SfM + Bundle Adjustment solver.
   */

  function buildDecoder(cb) {
    const slots = cb.slots;
    const words = cb.codewords || [];
    const exact = new Map();
    const oneErr = new Map();
    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      exact.set(w, i);
      for (let pos = 0; pos < slots; pos++) {
        const orig = w[pos];
        for (const alt of ['0', '1', '2']) {
          if (alt === orig) continue;
          const mut = w.slice(0, pos) + alt + w.slice(pos + 1);
          oneErr.set(mut, i);
        }
      }
    }

    function decode(syms) {
      if (!syms || syms.length !== slots) return null;
      let erasures = 0;
      let erasePos = -1;
      for (let i = 0; i < slots; i++) {
        if (syms[i] === null || syms[i] === undefined) {
          erasures++;
          erasePos = i;
        }
      }
      if (erasures > 1) return null;
      if (erasures === 1) {
        let hit = -1;
        let hitCount = 0;
        for (const alt of ['0', '1', '2']) {
          let key = '';
          for (let i = 0; i < slots; i++) key += i === erasePos ? alt : String(syms[i]);
          const idx = exact.get(key);
          if (idx !== undefined) {
            hit = idx;
            hitCount++;
          }
        }
        return hitCount === 1 ? { index: hit, conf: 0.9 } : null;
      }
      const key = syms.join('');
      const ex = exact.get(key);
      if (ex !== undefined) return { index: ex, conf: 1.0 };
      const e1 = oneErr.get(key);
      if (e1 !== undefined) return { index: e1, conf: 0.8 };
      return null;
    }

    return { slots, decode };
  }

  function median(arr) {
    if (!arr.length) return 0;
    const s = Float32Array.from(arr).sort();
    return s[s.length >> 1];
  }

  /**
   * Local-contrast point-source blob detector + unclipped halo chroma extractor.
   * Uses max(R, G, B) so pure Red, Green, Blue, and White LEDs all have equal peak strength.
   */
  function detectBlobs(data, w, h, thresh) {
    const n = w * h;
    const lum = new Uint8Array(n);
    for (let i = 0, p = 0; i < n; i++, p += 4) {
      const r = data[p], g = data[p + 1], b = data[p + 2];
      lum[i] = r >= g ? (r >= b ? r : b) : (g >= b ? g : b);
    }

    const ring = 7;
    const cands = [];
    // Step by 2 pixels for speed (< 3ms on 480x360), then refine to exact 1px local peak
    for (let y = ring; y < h - ring; y += 2) {
      const row = y * w;
      for (let x = ring; x < w - ring; x += 2) {
        const idx = row + x;
        const v = lum[idx];
        if (v < thresh + 22) continue;
        // Local background floor from 4 cardinal ring points (rejects bright walls & large lamps)
        const b1 = lum[idx - ring];
        const b2 = lum[idx + ring];
        const b3 = lum[idx - ring * w];
        const b4 = lum[idx + ring * w];
        const bg = Math.min(b1, b2, b3, b4);
        const contrast = v - bg;
        if (contrast < thresh) continue;

        // Refine to exact local maximum within 3x3 neighborhood
        let bx = x, by = y, bv = v;
        for (let dy = -2; dy <= 2; dy++) {
          const r2 = (y + dy) * w;
          for (let dx = -2; dx <= 2; dx++) {
            const tv = lum[r2 + x + dx];
            if (tv > bv) { bv = tv; bx = x + dx; by = y + dy; }
          }
        }
        cands.push({ x: bx, y: by, score: bv - bg, peak: bv });
      }
    }

    cands.sort((a, b) => b.score - a.score);

    // Non-maximum suppression (minimum spacing 6px) + sub-pixel centroid + unclipped halo chroma
    const blobs = [];
    const minDist2 = 36;
    const maxBlobs = 560;
    for (let ci = 0; ci < cands.length && blobs.length < maxBlobs; ci++) {
      const c = cands[ci];
      let dup = false;
      for (let bi = 0; bi < blobs.length; bi++) {
        const dx = c.x - blobs[bi].x;
        const dy = c.y - blobs[bi].y;
        if (dx * dx + dy * dy < minDist2) { dup = true; break; }
      }
      if (dup) continue;

      const cx0 = c.x, cy0 = c.y;
      // 8-point background ring RGB at r=7
      const ringOffsets = [
        [-7, 0], [7, 0], [0, -7], [0, 7],
        [-5, -5], [5, -5], [-5, 5], [5, 5],
      ];
      let bgR = 0, bgG = 0, bgB = 0, bgN = 0;
      for (const [ox, oy] of ringOffsets) {
        const rx = cx0 + ox, ry = cy0 + oy;
        if (rx >= 0 && rx < w && ry >= 0 && ry < h) {
          const p = (ry * w + rx) * 4;
          bgR += data[p]; bgG += data[p + 1]; bgB += data[p + 2];
          bgN++;
        }
      }
      bgR /= Math.max(1, bgN);
      bgG /= Math.max(1, bgN);
      bgB /= Math.max(1, bgN);

      // Sub-pixel centroid (r=3) & unclipped halo chroma (r=5)
      let sx = 0, sy = 0, sw = 0;
      let hR = 0, hG = 0, hB = 0, hW = 0;
      let aR = 0, aG = 0, aB = 0, aW = 0;

      for (let dy = -5; dy <= 5; dy++) {
        const py = cy0 + dy;
        if (py < 0 || py >= h) continue;
        const row = py * w;
        for (let dx = -5; dx <= 5; dx++) {
          const d2 = dx * dx + dy * dy;
          if (d2 > 26) continue;
          const px = cx0 + dx;
          if (px < 0 || px >= w) continue;
          const p = (row + px) * 4;
          const r = data[p], g = data[p + 1], b = data[p + 2];
          const dr = Math.max(0, r - bgR);
          const dg = Math.max(0, g - bgG);
          const db = Math.max(0, b - bgB);
          const dm = Math.max(dr, dg, db);
          if (dm < 12) continue;

          if (d2 <= 10) {
            sx += px * dm;
            sy += py * dm;
            sw += dm;
          }

          aR += dr; aG += dg; aB += db; aW += 1;

          // Prefer unclipped halo pixels where sensor didn't saturate all channels to 255
          const maxCh = Math.max(r, g, b);
          const sat = maxCh - Math.min(r, g, b);
          if (maxCh < 246 || sat > 35) {
            const wgt = 0.4 + sat / 180.0;
            hR += dr * wgt;
            hG += dg * wgt;
            hB += db * wgt;
            hW += wgt;
          }
        }
      }

      const fx = sw > 0 ? sx / sw : cx0;
      const fy = sw > 0 ? sy / sw : cy0;
      const useHalo = hW >= 1.5;
      const dR = useHalo ? hR / hW : (aW > 0 ? aR / aW : 0);
      const dG = useHalo ? hG / hW : (aW > 0 ? aG / aW : 0);
      const dB = useHalo ? hB / hW : (aW > 0 ? aB / aW : 0);

      blobs.push({ x: fx, y: fy, score: c.score, dR, dG, dB });
    }
    return blobs;
  }

  /**
   * Creates a LiveVideoMapper controller wired to the UI's video, overlay, and callbacks.
   */
  window.createLiveVideoMapper = function createLiveVideoMapper(opts) {
    const {
      video,
      liveCanvas,
      relWsUrl,
      getTarget,
      getThresh,
      getSlotMs,
      onLog,
      onStats,
      onPreviewMap,
      onSavedMap,
      onStateChange,
    } = opts;

    const lctx = liveCanvas.getContext('2d', { willReadFrequently: true });
    // Offscreen work canvas for fast pixel readback without drawing HUD markers into detection buffer
    const grabCanvas = document.createElement('canvas');
    const gctx = grabCanvas.getContext('2d', { willReadFrequently: true });

    let ws = null;
    let running = false;
    let rafId = 0;
    let decoder = null;
    let totalSlots = 10;
    let curBurst = -1;
    let curSlot = -1;
    let curSlotAt = 0;
    let curSlotMs = 210;
    let tracks = [];
    let nextTrackId = 1;
    let lastDecoded = [];
    let totalKeyframes = 0;
    let lastAck = null;

    function resetTracksFromBlobs(blobs) {
      tracks = blobs.map(b => ({
        id: nextTrackId++,
        x: b.x,
        y: b.y,
        midX: b.x,
        midY: b.y,
        midSet: false,
        missed: 0,
        wR: Math.max(15, b.dR),
        wG: Math.max(15, b.dG),
        wB: Math.max(15, b.dB),
        wN: 1,
        slotR: new Float32Array(totalSlots),
        slotG: new Float32Array(totalSlots),
        slotB: new Float32Array(totalSlots),
        slotN: new Uint16Array(totalSlots),
      }));
    }

    function updateTracksWithBlobs(blobs, slot, settled) {
      if (!tracks.length) {
        if (slot === 0 && settled) resetTracksFromBlobs(blobs);
        return;
      }

      // 1. Estimate global 2D frame-to-frame camera motion (dx, dy) via median nearest neighbor
      const dxs = [];
      const dys = [];
      const coarseR2 = 34 * 34;
      for (let ti = 0; ti < tracks.length; ti++) {
        const tr = tracks[ti];
        if (tr.missed > 2) continue;
        let bestD2 = coarseR2, bx = 0, by = 0, hit = false;
        for (let bi = 0; bi < blobs.length; bi++) {
          const dx = blobs[bi].x - tr.x;
          const dy = blobs[bi].y - tr.y;
          const d2 = dx * dx + dy * dy;
          if (d2 < bestD2) { bestD2 = d2; bx = dx; by = dy; hit = true; }
        }
        if (hit) { dxs.push(bx); dys.push(by); }
      }
      const gx = dxs.length >= 6 ? median(dxs) : 0;
      const gy = dys.length >= 6 ? median(dys) : 0;

      // 2. Greedy 1-to-1 association around motion-predicted positions
      const usedBlob = new Uint8Array(blobs.length);
      const matchR2 = 15 * 15;
      const midSlot = Math.ceil((totalSlots - 1) / 2);

      for (let ti = 0; ti < tracks.length; ti++) {
        const tr = tracks[ti];
        if (tr.missed > 4) continue;
        const px = tr.x + gx;
        const py = tr.y + gy;
        let bestD2 = matchR2, bestBi = -1;
        for (let bi = 0; bi < blobs.length; bi++) {
          if (usedBlob[bi]) continue;
          const dx = blobs[bi].x - px;
          const dy = blobs[bi].y - py;
          const d2 = dx * dx + dy * dy;
          if (d2 < bestD2) { bestD2 = d2; bestBi = bi; }
        }
        if (bestBi >= 0) {
          usedBlob[bestBi] = 1;
          const b = blobs[bestBi];
          tr.x = b.x;
          tr.y = b.y;
          tr.missed = 0;
          if (slot === midSlot && settled && !tr.midSet) {
            tr.midX = b.x;
            tr.midY = b.y;
            tr.midSet = true;
          }
          if (settled && slot === 0) {
            tr.wR += b.dR; tr.wG += b.dG; tr.wB += b.dB; tr.wN += 1;
          } else if (settled && slot >= 1 && slot < totalSlots) {
            tr.slotR[slot] += b.dR;
            tr.slotG[slot] += b.dG;
            tr.slotB[slot] += b.dB;
            tr.slotN[slot] += 1;
          }
        } else {
          // Coast track forward with global camera flow for up to 4 frames (brief flicker/occlusion)
          tr.x = px;
          tr.y = py;
          tr.missed++;
        }
      }

      // During slot 0 (Sync White), also seed any newly visible LEDs into the burst
      if (slot === 0 && settled) {
        for (let bi = 0; bi < blobs.length; bi++) {
          if (usedBlob[bi]) continue;
          const b = blobs[bi];
          tracks.push({
            id: nextTrackId++,
            x: b.x,
            y: b.y,
            midX: b.x,
            midY: b.y,
            midSet: false,
            missed: 0,
            wR: Math.max(15, b.dR),
            wG: Math.max(15, b.dG),
            wB: Math.max(15, b.dB),
            wN: 1,
            slotR: new Float32Array(totalSlots),
            slotG: new Float32Array(totalSlots),
            slotB: new Float32Array(totalSlots),
            slotN: new Uint16Array(totalSlots),
          });
        }
      }
    }

    function finalizeBurst(burstId, w, h) {
      if (!decoder || !tracks.length || !ws || ws.readyState !== 1) return;
      const numSlots = decoder.slots;

      // Global white-balance fallback across all tracks in this burst
      const allWR = [], allWG = [], allWB = [];
      for (const tr of tracks) {
        if (tr.wN > 0) {
          allWR.push(tr.wR / tr.wN);
          allWG.push(tr.wG / tr.wN);
          allWB.push(tr.wB / tr.wN);
        }
      }
      const gWR = Math.max(18, median(allWR) || 100);
      const gWG = Math.max(18, median(allWG) || 100);
      const gWB = Math.max(18, median(allWB) || 100);

      const bestByIndex = new Map();
      for (const tr of tracks) {
        // Blend per-bulb white balance with global median so noisy single bulbs stay stable
        const wR = tr.wN > 0 ? 0.55 * Math.max(15, tr.wR / tr.wN) + 0.45 * gWR : gWR;
        const wG = tr.wN > 0 ? 0.55 * Math.max(15, tr.wG / tr.wN) + 0.45 * gWG : gWG;
        const wB = tr.wN > 0 ? 0.55 * Math.max(15, tr.wB / tr.wN) + 0.45 * gWB : gWB;

        const syms = new Array(numSlots);
        let missing = 0;
        for (let s = 1; s <= numSlots; s++) {
          const n = tr.slotN[s];
          if (n === 0) {
            syms[s - 1] = null;
            missing++;
            continue;
          }
          const nr = (tr.slotR[s] / n) / wR;
          const ng = (tr.slotG[s] / n) / wG;
          const nb = (tr.slotB[s] / n) / wB;
          const vals = [nr, ng, nb];
          let hi = 0;
          if (vals[1] > vals[hi]) hi = 1;
          if (vals[2] > vals[hi]) hi = 2;
          const hiVal = vals[hi];
          const secVal = Math.max(vals[(hi + 1) % 3], vals[(hi + 2) % 3]);
          // Require clear color dominance so washed-out / transition samples become erasures
          if (hiVal >= 0.18 && hiVal / (secVal + 0.02) >= 1.15) {
            syms[s - 1] = hi;
          } else {
            syms[s - 1] = null;
            missing++;
          }
        }
        if (missing > 1) continue;
        const dec = decoder.decode(syms);
        if (!dec) continue;

        const px = tr.midSet ? tr.midX : tr.x;
        const py = tr.midSet ? tr.midY : tr.y;
        const prev = bestByIndex.get(dec.index);
        if (!prev || dec.conf > prev.conf) {
          bestByIndex.set(dec.index, {
            index: dec.index,
            u: (px / w) * 2 - 1,
            v: 1 - (py / h),
            cx: tr.x,
            cy: tr.y,
            conf: dec.conf,
          });
        }
      }

      const decoded = Array.from(bestByIndex.values());
      lastDecoded = decoded;
      if (decoded.length >= 8) {
        totalKeyframes++;
        ws.send(JSON.stringify({
          type: 'keyframe',
          burst: burstId,
          aspect: w / h,
          points: decoded.map(({ index, u, v, conf }) => ({
            index,
            u: Number(u.toFixed(5)),
            v: Number(v.toFixed(5)),
            conf,
          })),
        }));
        onLog(`Burst #${burstId + 1}: decoded ${decoded.length} LEDs (keyframe #${totalKeyframes}). Keep moving smoothly...`);
      } else {
        onLog(`Burst #${burstId + 1}: only ${decoded.length} LEDs decoded — move slower or lower detection threshold.`);
      }
    }

    function tickVideo() {
      if (!running) return;
      rafId = requestAnimationFrame(tickVideo);

      if (!video.videoWidth || !video.videoHeight) return;
      const scale = Math.min(1, 640 / Math.max(video.videoWidth, video.videoHeight));
      const w = Math.max(160, Math.round(video.videoWidth * scale));
      const h = Math.max(120, Math.round(video.videoHeight * scale));
      if (grabCanvas.width !== w || grabCanvas.height !== h) {
        grabCanvas.width = w;
        grabCanvas.height = h;
      }
      if (liveCanvas.width !== w || liveCanvas.height !== h) {
        liveCanvas.width = w;
        liveCanvas.height = h;
      }

      gctx.drawImage(video, 0, 0, w, h);
      const imgData = gctx.getImageData(0, 0, w, h).data;
      const thresh = Math.max(10, Math.min(120, Number(getThresh()) || 35));
      const blobs = detectBlobs(imgData, w, h, thresh);

      const now = performance.now();
      // Skip first ~80ms after each slot switch so Wi-Fi UDP + Govee MCU + rolling shutter settle
      const settleMs = Math.min(95, Math.max(60, curSlotMs * 0.40));
      const settled = curSlot >= 0 && (now - curSlotAt) >= settleMs;

      if (curSlot >= 0) {
        updateTracksWithBlobs(blobs, curSlot, settled);
      }

      // Draw crisp live AR HUD overlay on liveCanvas
      lctx.clearRect(0, 0, w, h);

      // Subtle cyan rings on active tracked LEDs
      lctx.lineWidth = 1.4;
      for (let i = 0; i < tracks.length; i++) {
        const tr = tracks[i];
        if (tr.missed > 2) continue;
        lctx.strokeStyle = curSlot === 0 ? 'rgba(255,255,255,0.65)' : 'rgba(56,189,248,0.55)';
        lctx.beginPath();
        lctx.arc(tr.x, tr.y, 4.2, 0, Math.PI * 2);
        lctx.stroke();
      }

      // Emerald glow on recently decoded LEDs from last completed burst
      for (let i = 0; i < lastDecoded.length; i++) {
        const p = lastDecoded[i];
        lctx.fillStyle = p.conf >= 0.95 ? 'rgba(16,185,129,0.9)' : 'rgba(56,189,248,0.85)';
        lctx.beginPath();
        lctx.arc(p.cx, p.cy, 2.8, 0, Math.PI * 2);
        lctx.fill();
      }

      // Top HUD pill bar inside live video feed
      const slotPct = totalSlots > 0 ? Math.max(0, Math.min(1, (curSlot + 1) / totalSlots)) : 0;
      lctx.fillStyle = 'rgba(6, 10, 18, 0.72)';
      lctx.fillRect(8, 8, Math.min(w - 16, 310), 42);
      lctx.fillStyle = '#e2e8f0';
      lctx.font = '600 11px -apple-system, BlinkMacSystemFont, sans-serif';
      const slotLabel = curSlot === 0 ? 'SYNC WHITE' : (curSlot > 0 ? `CODE ${curSlot}/${totalSlots - 1}` : 'ARMING...');
      lctx.fillText(`LIVE 3D SCAN · ${slotLabel} · ${blobs.length} blobs · ${lastDecoded.length} decoded`, 16, 25);
      // Mini burst progress bar
      lctx.fillStyle = 'rgba(148,163,184,0.25)';
      lctx.fillRect(16, 33, Math.min(w - 32, 294), 6);
      lctx.fillStyle = curSlot === 0 ? '#f8fafc' : '#10b981';
      lctx.fillRect(16, 33, Math.min(w - 32, 294) * slotPct, 6);
    }

    function cleanup() {
      running = false;
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      lctx.clearRect(0, 0, liveCanvas.width, liveCanvas.height);
      if (ws) {
        try { ws.close(); } catch {}
        ws = null;
      }
      tracks = [];
      lastDecoded = [];
      curBurst = -1;
      curSlot = -1;
      onStateChange({ running: false, keyframes: totalKeyframes });
    }

    return {
      isRunning: () => running,
      start() {
        if (running) return;
        const target = getTarget();
        if (!target) {
          onLog('Select a strand or unified group first.');
          return;
        }
        if (!video.srcObject) {
          onLog('Click Start Camera first.');
          return;
        }
        running = true;
        tracks = [];
        lastDecoded = [];
        totalKeyframes = 0;
        lastAck = null;
        curBurst = -1;
        curSlot = -1;
        curSlotMs = Number(getSlotMs()) || 210;
        onStateChange({ running: true, keyframes: 0 });
        onStats('Connecting live 3D scan...');
        onLog(`Starting Live Video 3D Scan on ${target.name} (${target.led_count || 250} LEDs)...`);

        ws = new WebSocket(relWsUrl('./ws/mapper'));
        ws.onopen = () => {
          const isGrp = target.kind === 'unified_group';
          ws.send(JSON.stringify({
            type: 'start',
            device_id: isGrp ? '' : target.id,
            group_id: isGrp ? target.id : '',
            slot_ms: curSlotMs,
          }));
        };
        ws.onmessage = ev => {
          let msg;
          try { msg = JSON.parse(ev.data); } catch { return; }
          if (msg.type === 'started') {
            decoder = buildDecoder(msg.codebook);
            totalSlots = msg.codebook.total_frames;
            curSlotMs = msg.slot_ms || curSlotMs;
            onLog(`Beacon armed (${msg.led_count} LEDs, ${decoder.slots}-slot ECC RGB, ~${((totalSlots * curSlotMs) / 1000).toFixed(1)}s/keyframe). Walk smoothly around the tree!`);
            onStats(`Scanning · 0 keyframes · walk slowly in an arc around the tree`);
            tickVideo();
          } else if (msg.type === 'slot') {
            const w = grabCanvas.width || video.videoWidth || 480;
            const h = grabCanvas.height || video.videoHeight || 360;
            // When slot 0 of a new burst starts, finalize & decode the previous burst!
            if (msg.slot === 0 && curBurst >= 0 && msg.burst > curBurst) {
              finalizeBurst(curBurst, w, h);
              tracks = [];
            }
            curBurst = msg.burst;
            curSlot = msg.slot;
            curSlotAt = performance.now();
            curSlotMs = msg.slot_ms || curSlotMs;
          } else if (msg.type === 'keyframe_ack') {
            lastAck = msg;
            onStats(`Live Scan · ${msg.keyframes} views · ${msg.unique_razer} LEDs seen (${msg.multi_view_razer} in 2+ views)`);
            onStateChange({ running: true, keyframes: msg.keyframes });
          } else if (msg.type === 'preview_3d' && msg.map) {
            const st = msg.map.stats || {};
            onStats(
              `3D LIVE · ${msg.map.captures_used} views · ${st.arc_deg ?? 0}° arc · ` +
              `${st.multi_view_leds ?? 0}/${msg.map.led_count} 3D locked · err ${st.reproj_err_pct ?? '?'}%`
            );
            onPreviewMap(msg.map);
          } else if (msg.type === 'preview_status' && msg.message) {
            onLog(msg.message);
          } else if (msg.type === 'saved' && msg.map) {
            const st = msg.map.stats || {};
            onLog(
              `Saved 3D Map! ${st.multi_view_leds} 3D triangulated · ${st.single_view_leds} ray-locked · ` +
              `${st.interpolated_leds} wrapped · ${st.arc_deg}° arc · ${st.reproj_err_pct}% err.`
            );
            onStats(`Saved! ${st.multi_view_leds}/${msg.map.led_count} 3D locked (${st.arc_deg}° arc)`);
            cleanup();
            onSavedMap(msg.map);
          } else if (msg.type === 'error') {
            onLog('Live scan error: ' + msg.message);
            onStats('Error: ' + msg.message);
            cleanup();
          } else if (msg.type === 'cancelled') {
            onLog('Live scan cancelled.');
            cleanup();
          }
        };
        ws.onerror = () => {
          onLog('Live scan WebSocket connection failed.');
          cleanup();
        };
        ws.onclose = () => {
          if (running) cleanup();
        };
      },
      finish() {
        if (!running || !ws || ws.readyState !== 1) return;
        onLog('Finalizing high-precision Bundle Adjustment & saving 3D map...');
        onStats('Solving final 3D bundle adjustment...');
        ws.send(JSON.stringify({ type: 'finish' }));
      },
      cancel() {
        if (ws && ws.readyState === 1) {
          try { ws.send(JSON.stringify({ type: 'cancel' })); } catch {}
        }
        cleanup();
      },
      setSlotMs(ms) {
        curSlotMs = Number(ms) || 210;
        if (ws && ws.readyState === 1) {
          ws.send(JSON.stringify({ type: 'set_speed', slot_ms: curSlotMs }));
        }
      },
    };
  };
})();
