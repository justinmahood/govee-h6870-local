(() => {
  'use strict';

  /**
   * Continuous Handheld Live-Video 3D LED Mapper
   *
   * Zero-ceremony AR scanning pipeline:
   * 1. Engine cycles a GF(3) error-correcting RGB beacon (Sync White + 9-10 RGB slots, ~1.7s/burst)
   *    with redundant UDP delivery so every LED stays brightly lit on every frame.
   * 2. Browser runs 4-point-median local-contrast blob detection with auto-adaptive thresholding
   *    and unclipped halo chroma extraction at 30 FPS.
   * 3. 4-DOF similarity optical flow (translation + scale + roll) keeps LED tracks persistently
   *    glued to physical bulbs across bursts while GF(3) ECC continuously verifies & discovers IDs.
   * 4. Every physical LED paints itself live on the video (white -> sky blue -> glowing emerald)
   *    as its 3D coordinates lock in.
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

  /** Fast median of 4 numbers (average of middle two, zero allocations). */
  function median4(a, b, c, d) {
    let t;
    if (a > b) { t = a; a = b; b = t; }
    if (c > d) { t = c; c = d; d = t; }
    const lo = a > c ? a : c;
    const hi = b < d ? b : d;
    return (lo + hi) * 0.5;
  }

  /**
   * Auto-adaptive local-contrast point-source blob detector + unclipped halo chroma extractor.
   * Uses 4-point ring median to reject bright window edges, walls, and large lamps while keeping
   * tightly packed tree LEDs even when one ring point lands on an adjacent bulb.
   */
  function detectBlobs(data, w, h, manualThresh) {
    const n = w * h;
    const lum = new Uint8Array(n);
    for (let i = 0, p = 0; i < n; i++, p += 4) {
      const r = data[p], g = data[p + 1], b = data[p + 2];
      lum[i] = r >= g ? (r >= b ? r : b) : (g >= b ? g : b);
    }

    const ring = 7;
    const ringW = ring * w;

    // Auto-calibrate threshold from sparse local-contrast noise floor when manualThresh <= 0
    let thresh = manualThresh;
    if (!thresh || thresh <= 0) {
      const samples = [];
      for (let y = ring; y < h - ring; y += 16) {
        const row = y * w;
        for (let x = ring; x < w - ring; x += 16) {
          const idx = row + x;
          const bg = median4(lum[idx - ring], lum[idx + ring], lum[idx - ringW], lum[idx + ringW]);
          const diff = lum[idx] - bg;
          if (diff > 0) samples.push(diff);
        }
      }
      if (samples.length >= 16) {
        samples.sort((a, b) => a - b);
        const p85 = samples[Math.floor(samples.length * 0.85)];
        thresh = Math.max(20, Math.min(44, Math.round(p85 * 2.1 + 10)));
      } else {
        thresh = 26;
      }
    }

    const cands = [];
    const peakFloor = thresh + 18;
    for (let y = ring; y < h - ring; y += 2) {
      const row = y * w;
      for (let x = ring; x < w - ring; x += 2) {
        const idx = row + x;
        const v = lum[idx];
        if (v < peakFloor) continue;
        const bg = median4(lum[idx - ring], lum[idx + ring], lum[idx - ringW], lum[idx + ringW]);
        const contrast = v - bg;
        if (contrast < thresh) continue;

        // Refine to exact local maximum within 5x5 neighborhood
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

    const blobs = [];
    const minDist2 = 32;
    const maxBlobs = 560;
    const ringOffsets = [
      [-7, 0], [7, 0], [0, -7], [0, 7],
      [-5, -5], [5, -5], [-5, 5], [5, 5],
    ];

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

      // Sub-pixel centroid (r=3) & unclipped halo chroma (r=6 so bloomed LEDs keep pure hue)
      let sx = 0, sy = 0, sw = 0;
      let hR = 0, hG = 0, hB = 0, hW = 0;
      let aR = 0, aG = 0, aB = 0, aW = 0;

      for (let dy = -6; dy <= 6; dy++) {
        const py = cy0 + dy;
        if (py < 0 || py >= h) continue;
        const row = py * w;
        for (let dx = -6; dx <= 6; dx++) {
          const d2 = dx * dx + dy * dy;
          if (d2 > 37) continue;
          const px = cx0 + dx;
          if (px < 0 || px >= w) continue;
          const p = (row + px) * 4;
          const r = data[p], g = data[p + 1], b = data[p + 2];
          const dr = Math.max(0, r - bgR);
          const dg = Math.max(0, g - bgG);
          const db = Math.max(0, b - bgB);
          const dm = Math.max(dr, dg, db);
          if (dm < 11) continue;

          if (d2 <= 10) {
            sx += px * dm;
            sy += py * dm;
            sw += dm;
          }

          aR += dr; aG += dg; aB += db; aW += 1;

          const maxCh = Math.max(r, g, b);
          const sat = maxCh - Math.min(r, g, b);
          if (maxCh < 248 || sat > 30) {
            const wgt = 0.4 + sat / 170.0;
            hR += dr * wgt;
            hG += dg * wgt;
            hB += db * wgt;
            hW += wgt;
          }
        }
      }

      const fx = sw > 0 ? sx / sw : cx0;
      const fy = sw > 0 ? sy / sw : cy0;
      const useHalo = hW >= 1.4;
      const dR = useHalo ? hR / hW : (aW > 0 ? aR / aW : 0);
      const dG = useHalo ? hG / hW : (aW > 0 ? aG / aW : 0);
      const dB = useHalo ? hB / hW : (aW > 0 ? aB / aW : 0);

      blobs.push({ x: fx, y: fy, score: c.score, dR, dG, dB });
    }
    return blobs;
  }

  /**
   * 4-DOF Similarity Optical Flow (translation + scale + roll) between existing tracks and new blobs.
   * Handles fast handheld sweeps (up to 72px/frame), stepping closer/farther, and wrist tilt.
   */
  function estimateMotion(tracks, blobs) {
    const dxs = [];
    const dys = [];
    const coarseR2 = 72 * 72;
    const coarsePairs = [];

    for (let ti = 0; ti < tracks.length; ti++) {
      const tr = tracks[ti];
      if (tr.missed > 3) continue;
      let bestD2 = coarseR2, bx = 0, by = 0, bestB = null;
      for (let bi = 0; bi < blobs.length; bi++) {
        const dx = blobs[bi].x - tr.x;
        const dy = blobs[bi].y - tr.y;
        const d2 = dx * dx + dy * dy;
        if (d2 < bestD2) { bestD2 = d2; bx = dx; by = dy; bestB = blobs[bi]; }
      }
      if (bestB) {
        dxs.push(bx);
        dys.push(by);
        coarsePairs.push([tr, bestB, bx, by]);
      }
    }

    const gx = dxs.length >= 5 ? median(dxs) : 0;
    const gy = dys.length >= 5 ? median(dys) : 0;

    // Refine 4-DOF similarity around median translation using inliers within 28px
    const inliers = [];
    const inlR2 = 28 * 28;
    for (let i = 0; i < coarsePairs.length; i++) {
      const [tr, b, bx, by] = coarsePairs[i];
      const rx = bx - gx, ry = by - gy;
      if (rx * rx + ry * ry <= inlR2) inliers.push([tr.x, tr.y, b.x, b.y]);
    }

    if (inliers.length < 10) {
      return {
        tx: gx,
        ty: gy,
        predict: (x, y) => [x + gx, y + gy],
      };
    }

    let mx0 = 0, my0 = 0, mx1 = 0, my1 = 0;
    for (const [x0, y0, x1, y1] of inliers) {
      mx0 += x0; my0 += y0; mx1 += x1; my1 += y1;
    }
    const invN = 1 / inliers.length;
    mx0 *= invN; my0 *= invN; mx1 *= invN; my1 *= invN;

    let den = 0, numA = 0, numB = 0;
    for (const [x0, y0, x1, y1] of inliers) {
      const dx0 = x0 - mx0, dy0 = y0 - my0;
      const dx1 = x1 - mx1, dy1 = y1 - my1;
      den += dx0 * dx0 + dy0 * dy0;
      numA += dx0 * dx1 + dy0 * dy1;
      numB += dx0 * dy1 - dy0 * dx1;
    }

    if (den < 250) {
      return {
        tx: gx,
        ty: gy,
        predict: (x, y) => [x + gx, y + gy],
      };
    }

    let a = numA / den;
    let b = numB / den;
    const sc = Math.hypot(a, b);
    const rot = Math.atan2(b, a);
    // Clamp to physically plausible per-frame scale & rotation
    if (sc < 0.92 || sc > 1.08 || Math.abs(rot) > 0.14) {
      return {
        tx: gx,
        ty: gy,
        predict: (x, y) => [x + gx, y + gy],
      };
    }

    return {
      tx: mx1 - mx0,
      ty: my1 - my0,
      predict: (x, y) => {
        const dx = x - mx0, dy = y - my0;
        return [mx1 + a * dx - b * dy, my1 + b * dx + a * dy];
      },
    };
  }

  /**
   * Creates a LiveVideoMapper controller wired to the fullscreen viewfinder & callbacks.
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
      onProgress,
      onPreviewMap,
      onSavedMap,
      onStateChange,
    } = opts;

    const lctx = liveCanvas.getContext('2d', { willReadFrequently: true });
    const grabCanvas = document.createElement('canvas');
    const gctx = grabCanvas.getContext('2d', { willReadFrequently: true });

    let ws = null;
    let running = false;
    let rafId = 0;
    let decoder = null;
    let totalSlots = 10;
    let totalRazer = 243;
    let curBurst = -1;
    let curSlot = -1;
    let curSlotAt = 0;
    let curSlotMs = 170;
    let tracks = [];
    let nextTrackId = 1;
    let totalKeyframes = 0;
    let ledViews = new Map(); // razerIdx -> number of keyframes seen
    let latestArcDeg = 0;
    let latestMultiView = 0;
    let flowAccumX = 0;
    let flowAccumY = 0;
    let lastKeyframeSentAt = 0;
    let lastProgressEmitAt = 0;

    function makeTrack(b) {
      return {
        id: nextTrackId++,
        x: b.x,
        y: b.y,
        midX: b.x,
        midY: b.y,
        midSet: false,
        missed: 0,
        knownId: null,
        verifiedAt: 0,
        verifyConf: 0,
        wR: Math.max(14, b.dR),
        wG: Math.max(14, b.dG),
        wB: Math.max(14, b.dB),
        wN: 1,
        slotR: new Float32Array(totalSlots),
        slotG: new Float32Array(totalSlots),
        slotB: new Float32Array(totalSlots),
        slotN: new Uint16Array(totalSlots),
      };
    }

    function resetBurstAccumulators() {
      const surviving = [];
      for (let i = 0; i < tracks.length; i++) {
        const tr = tracks[i];
        if (tr.missed > 6) continue;
        tr.midX = tr.x;
        tr.midY = tr.y;
        tr.midSet = false;
        tr.wR = 0; tr.wG = 0; tr.wB = 0; tr.wN = 0;
        tr.slotR.fill(0);
        tr.slotG.fill(0);
        tr.slotB.fill(0);
        tr.slotN.fill(0);
        surviving.push(tr);
      }
      tracks = surviving;
    }

    function updateTracksWithBlobs(blobs, slot, settled, now, w, h) {
      if (!tracks.length) {
        if (blobs.length) {
          for (let bi = 0; bi < blobs.length; bi++) tracks.push(makeTrack(blobs[bi]));
        }
        return;
      }

      const motion = estimateMotion(tracks, blobs);
      flowAccumX += motion.tx;
      flowAccumY += motion.ty;

      const usedBlob = new Uint8Array(blobs.length);
      const matchR2 = 18 * 18;
      const midSlot = Math.ceil((totalSlots - 1) / 2);

      // Match verified tracks first so known LEDs never get stolen by new noise blobs
      const order = new Array(tracks.length);
      for (let i = 0; i < tracks.length; i++) order[i] = i;
      order.sort((ia, ib) => {
        const aKnown = tracks[ia].knownId !== null ? 1 : 0;
        const bKnown = tracks[ib].knownId !== null ? 1 : 0;
        if (aKnown !== bKnown) return bKnown - aKnown;
        return tracks[ia].missed - tracks[ib].missed;
      });

      for (let oi = 0; oi < order.length; oi++) {
        const tr = tracks[order[oi]];
        if (tr.missed > 6) continue;
        const [px, py] = motion.predict(tr.x, tr.y);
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
          tr.x = px;
          tr.y = py;
          tr.missed++;
          // Drop stale unverified ID if occluded for too long
          if (tr.missed > 4 && tr.knownId !== null && (now - tr.verifiedAt) > 2500) {
            tr.knownId = null;
          }
        }
      }

      // Seed newly revealed bulbs during Sync White (slot 0) or whenever track list is sparse
      if ((slot === 0 && settled) || tracks.length < 20) {
        for (let bi = 0; bi < blobs.length; bi++) {
          if (usedBlob[bi]) continue;
          if (tracks.length >= 640) break;
          tracks.push(makeTrack(blobs[bi]));
        }
      }

      // Mid-motion bonus keyframe: if user moves smoothly with >= 28 freshly ECC-verified tracks,
      // emit a tracked intermediate viewpoint so brisk walks still produce dense 3D overlap!
      const shiftDist = Math.hypot(flowAccumX, flowAccumY);
      if (
        ws && ws.readyState === 1 &&
        totalKeyframes >= 1 &&
        (now - lastKeyframeSentAt) >= 750 &&
        shiftDist >= w * 0.085
      ) {
        const byIdx = new Map();
        for (let i = 0; i < tracks.length; i++) {
          const tr = tracks[i];
          if (tr.knownId === null || tr.missed > 0) continue;
          if ((now - tr.verifiedAt) > 2200) continue;
          if (tr.x < 4 || tr.x > w - 4 || tr.y < 4 || tr.y > h - 4) continue;
          if (!byIdx.has(tr.knownId)) {
            byIdx.set(tr.knownId, {
              index: tr.knownId,
              u: Number(((tr.x / w) * 2 - 1).toFixed(5)),
              v: Number((1 - (tr.y / h)).toFixed(5)),
              conf: 0.72,
            });
          }
        }
        if (byIdx.size >= 28) {
          totalKeyframes++;
          lastKeyframeSentAt = now;
          flowAccumX = 0;
          flowAccumY = 0;
          ws.send(JSON.stringify({
            type: 'keyframe',
            burst: curBurst,
            aspect: w / h,
            points: Array.from(byIdx.values()),
          }));
        }
      }
    }

    function finalizeBurst(burstId, w, h, now) {
      if (!decoder || !tracks.length || !ws || ws.readyState !== 1) return;
      const numSlots = decoder.slots;

      const allWR = [], allWG = [], allWB = [];
      for (const tr of tracks) {
        if (tr.wN > 0) {
          allWR.push(tr.wR / tr.wN);
          allWG.push(tr.wG / tr.wN);
          allWB.push(tr.wB / tr.wN);
        }
      }
      const gWR = Math.max(16, median(allWR) || 100);
      const gWG = Math.max(16, median(allWG) || 100);
      const gWB = Math.max(16, median(allWB) || 100);

      const bestByIndex = new Map();
      for (const tr of tracks) {
        const wR = tr.wN > 0 ? 0.55 * Math.max(14, tr.wR / tr.wN) + 0.45 * gWR : gWR;
        const wG = tr.wN > 0 ? 0.55 * Math.max(14, tr.wG / tr.wN) + 0.45 * gWG : gWG;
        const wB = tr.wN > 0 ? 0.55 * Math.max(14, tr.wB / tr.wN) + 0.45 * gWB : gWB;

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
          if (hiVal >= 0.16 && hiVal / (secVal + 0.02) >= 1.14) {
            syms[s - 1] = hi;
          } else {
            syms[s - 1] = null;
            missing++;
          }
        }
        if (missing > 1) continue;
        const dec = decoder.decode(syms);
        if (!dec) continue;

        // Glue the verified LED identity directly onto this persistent track!
        tr.knownId = dec.index;
        tr.verifiedAt = now;
        tr.verifyConf = dec.conf;

        const px = tr.midSet ? tr.midX : tr.x;
        const py = tr.midSet ? tr.midY : tr.y;
        const prev = bestByIndex.get(dec.index);
        if (!prev || dec.conf > prev.conf) {
          bestByIndex.set(dec.index, {
            index: dec.index,
            u: Number(((px / w) * 2 - 1).toFixed(5)),
            v: Number((1 - (py / h)).toFixed(5)),
            conf: dec.conf,
          });
        }
      }

      const decoded = Array.from(bestByIndex.values());
      if (decoded.length >= 8) {
        totalKeyframes++;
        lastKeyframeSentAt = now;
        flowAccumX = 0;
        flowAccumY = 0;
        // Optimistically update local view counts so pins turn blue/emerald immediately
        for (const p of decoded) {
          ledViews.set(p.index, (ledViews.get(p.index) || 0) + 1);
        }
        ws.send(JSON.stringify({
          type: 'keyframe',
          burst: burstId,
          aspect: w / h,
          points: decoded,
        }));
        onLog?.(`View #${totalKeyframes}: ${decoded.length} LEDs decoded.`);
      } else {
        onLog?.(`Burst #${burstId + 1}: ${decoded.length} LEDs decoded.`);
      }
    }

    function computeProgressInfo(visibleBlobs) {
      // Corner trees only expose ~55-75% of all bulbs, so scale progress cleanly against visible half+
      const targetLocked = Math.max(40, Math.round(totalRazer * 0.52));
      const locked = Math.max(
        latestMultiView,
        Array.from(ledViews.values()).filter(v => v >= 2).length
      );
      const seenAny = ledViews.size;
      const pct = Math.max(0, Math.min(100, Math.round((locked / targetLocked) * 100)));
      const ready = totalKeyframes >= 3 && (locked >= Math.round(totalRazer * 0.28) || (latestArcDeg >= 30 && locked >= 35));

      let label;
      let phase = 'scanning';
      if (curSlot < 0) {
        label = 'Starting tree lights…';
        phase = 'arming';
      } else if (visibleBlobs < 8 && seenAny === 0) {
        label = 'Point camera at your tree';
        phase = 'aim';
      } else if (totalKeyframes < 2) {
        label = 'Locking onto tree lights…';
        phase = 'locking';
      } else if (ready) {
        label = `Looking great · ${pct}% — tap Done anytime`;
        phase = 'ready';
      } else {
        label = `Move around to paint lights green · ${pct}%`;
        phase = 'painting';
      }

      return { phase, label, pct, ready, keyframes: totalKeyframes, locked, seenAny, totalRazer, arcDeg: latestArcDeg };
    }

    function drawAROverlay(w, h, now) {
      lctx.clearRect(0, 0, w, h);

      // 1. Subtle glowing strand constellation connecting consecutively-numbered locked LEDs
      const visibleById = new Map();
      for (let i = 0; i < tracks.length; i++) {
        const tr = tracks[i];
        if (tr.missed > 2 || tr.knownId === null) continue;
        const views = ledViews.get(tr.knownId) || 0;
        if (views >= 2) visibleById.set(tr.knownId, tr);
      }

      if (visibleById.size >= 4) {
        lctx.save();
        lctx.strokeStyle = 'rgba(16, 185, 129, 0.26)';
        lctx.lineWidth = 1.1;
        lctx.beginPath();
        const maxJump2 = (w * 0.14) * (w * 0.14);
        for (const [id, tr] of visibleById) {
          // Connect to nearest next LED within 3 indices on the same 243-LED strand
          const strandEnd = (Math.floor(id / 243) + 1) * 243;
          for (let step = 1; step <= 3 && id + step < strandEnd; step++) {
            const nxt = visibleById.get(id + step);
            if (nxt) {
              const dx = nxt.x - tr.x, dy = nxt.y - tr.y;
              if (dx * dx + dy * dy <= maxJump2) {
                lctx.moveTo(tr.x, tr.y);
                lctx.lineTo(nxt.x, nxt.y);
              }
              break;
            }
          }
        }
        lctx.stroke();
        lctx.restore();
      }

      // 2. Paint each physical bulb live: soft white ring -> sky blue (1 view) -> glowing emerald (3D locked!)
      const pulse = 0.5 + 0.5 * Math.sin(now * 0.008);
      for (let i = 0; i < tracks.length; i++) {
        const tr = tracks[i];
        if (tr.missed > 2) continue;
        const views = tr.knownId !== null ? (ledViews.get(tr.knownId) || 1) : 0;

        if (views >= 2) {
          // 3D-locked emerald gem
          lctx.fillStyle = 'rgba(16, 185, 129, 0.28)';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 7.2, 0, Math.PI * 2);
          lctx.fill();

          lctx.fillStyle = '#10b981';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 3.4, 0, Math.PI * 2);
          lctx.fill();

          lctx.fillStyle = '#ecfdf5';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 1.3, 0, Math.PI * 2);
          lctx.fill();
        } else if (views === 1) {
          // Seen once: luminous sky blue
          lctx.fillStyle = 'rgba(56, 189, 248, 0.24)';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 6.0, 0, Math.PI * 2);
          lctx.fill();

          lctx.fillStyle = '#38bdf8';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 2.7, 0, Math.PI * 2);
          lctx.fill();
        } else {
          // Detected & reading code: delicate white shimmer ring
          lctx.strokeStyle = `rgba(255, 255, 255, ${(0.28 + 0.24 * pulse).toFixed(2)})`;
          lctx.lineWidth = 1.2;
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 4.0, 0, Math.PI * 2);
          lctx.stroke();
        }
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
      const manualThresh = Number(getThresh?.()) || 0;
      const blobs = detectBlobs(imgData, w, h, manualThresh);

      const now = performance.now();
      const settleMs = Math.min(82, Math.max(52, curSlotMs * 0.36));
      const settled = curSlot >= 0 && (now - curSlotAt) >= settleMs;

      if (curSlot >= 0) {
        updateTracksWithBlobs(blobs, curSlot, settled, now, w, h);
      }

      drawAROverlay(w, h, now);

      if (now - lastProgressEmitAt >= 180) {
        lastProgressEmitAt = now;
        onProgress?.(computeProgressInfo(blobs.length));
      }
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
      ledViews.clear();
      curBurst = -1;
      curSlot = -1;
      onStateChange?.({ running: false, keyframes: totalKeyframes, ready: false });
    }

    return {
      isRunning: () => running,
      start() {
        if (running) return;
        const target = getTarget();
        if (!target) {
          onLog?.('Select a strand or unified group first.');
          return;
        }
        if (!video.srcObject) {
          onLog?.('Camera not ready.');
          return;
        }
        running = true;
        tracks = [];
        ledViews.clear();
        totalKeyframes = 0;
        latestArcDeg = 0;
        latestMultiView = 0;
        flowAccumX = 0;
        flowAccumY = 0;
        lastKeyframeSentAt = 0;
        curBurst = -1;
        curSlot = -1;
        curSlotMs = Number(getSlotMs?.()) || 170;
        totalRazer = target.razer_count || 243;

        onStateChange?.({ running: true, keyframes: 0, ready: false });
        onProgress?.(computeProgressInfo(0));
        onLog?.(`Starting live 3D scan on ${target.name}…`);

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
            totalRazer = msg.razer_count || totalRazer;
            curSlotMs = msg.slot_ms || curSlotMs;
            tickVideo();
          } else if (msg.type === 'slot') {
            const now = performance.now();
            const w = grabCanvas.width || video.videoWidth || 480;
            const h = grabCanvas.height || video.videoHeight || 360;
            if (msg.slot === 0 && curBurst >= 0 && msg.burst > curBurst) {
              finalizeBurst(curBurst, w, h, now);
              resetBurstAccumulators();
            }
            curBurst = msg.burst;
            curSlot = msg.slot;
            curSlotAt = now;
            curSlotMs = msg.slot_ms || curSlotMs;
          } else if (msg.type === 'keyframe_ack') {
            if (msg.led_views && typeof msg.led_views === 'object') {
              for (const [k, v] of Object.entries(msg.led_views)) {
                ledViews.set(Number(k), Number(v));
              }
            }
            const info = computeProgressInfo(tracks.length);
            onProgress?.(info);
            onStateChange?.({ running: true, keyframes: msg.keyframes, ready: info.ready });
          } else if (msg.type === 'preview_3d' && msg.map) {
            const st = msg.map.stats || {};
            latestArcDeg = Number(st.arc_deg || 0);
            latestMultiView = Number(st.multi_view_leds || 0);
            const info = computeProgressInfo(tracks.length);
            onProgress?.(info);
            onStateChange?.({ running: true, keyframes: totalKeyframes, ready: info.ready });
            onPreviewMap?.(msg.map);
          } else if (msg.type === 'saved' && msg.map) {
            const st = msg.map.stats || {};
            onLog?.(
              `Saved 3D Map (${st.multi_view_leds} 3D locked · ${st.arc_deg}° arc · ${st.reproj_err_pct}% err).`
            );
            cleanup();
            onSavedMap?.(msg.map);
          } else if (msg.type === 'error') {
            onLog?.('Scan error: ' + msg.message);
            onProgress?.({ phase: 'error', label: msg.message, pct: 0, ready: false, keyframes: totalKeyframes });
            cleanup();
          } else if (msg.type === 'cancelled') {
            cleanup();
          }
        };
        ws.onerror = () => {
          onLog?.('Live scan connection failed.');
          cleanup();
        };
        ws.onclose = () => {
          if (running) cleanup();
        };
      },
      finish() {
        if (!running || !ws || ws.readyState !== 1) return;
        onProgress?.({ phase: 'solving', label: 'Finishing 3D map…', pct: 100, ready: false, keyframes: totalKeyframes });
        ws.send(JSON.stringify({ type: 'finish' }));
      },
      cancel() {
        if (ws && ws.readyState === 1) {
          try { ws.send(JSON.stringify({ type: 'cancel' })); } catch {}
        }
        cleanup();
      },
      setSlotMs(ms) {
        curSlotMs = Number(ms) || 170;
        if (ws && ws.readyState === 1) {
          ws.send(JSON.stringify({ type: 'set_speed', slot_ms: curSlotMs }));
        }
      },
    };
  };
})();
