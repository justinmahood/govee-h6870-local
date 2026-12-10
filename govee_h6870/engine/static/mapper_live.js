(() => {
  'use strict';

  /**
   * Continuous Handheld Live-Video 3D LED Mapper
   *
   * Zero-ceremony AR scanning pipeline:
   * 1. Engine cycles a Green-Sync + Balanced Red/Blue Binary Hamming [n, k, d=3]_2 beacon
   *    (1 pure-Green Sync slot + 13-14 pure Red/Blue data slots, ~2.6s/burst) with steady
   *    monotonic pacing and moderate RGB intensity to prevent sensor bloom.
   * 2. Browser detects bright point-source LEDs with tight Gaussian-weighted unclipped core
   *    chroma (zero bookshelf/wall false positives, zero dense-neighbor color bleed) and tracks
   *    them continuously at 30 FPS via 4-DOF similarity optical flow.
   * 3. Each completed burst auto-calibrates exact camera + Wi-Fi + proxy latency (20-420ms)
   *    by cross-correlating the pure-Green Sync flash in the video stream, then retro-slices
   *    every track's history using self-calibrating per-bulb log(R/B) midpoint decoding.
   * 4. Every physical LED paints itself live on the video (white -> sky blue -> glowing emerald)
   *    as its 3D coordinates lock in.
   */

  function buildDecoder(cb) {
    const slots = cb.slots;
    const words = cb.codewords || [];
    const isBinary = cb.scheme === 'rb_green_sync';
    const alphabet = isBinary ? ['0', '1'] : ['0', '1', '2'];
    const exact = new Map();
    const oneErr = new Map();

    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      exact.set(w, i);
      for (let pos = 0; pos < slots; pos++) {
        const orig = w[pos];
        for (const alt of alphabet) {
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
        for (const alt of alphabet) {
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

    return { slots, isBinary, decode };
  }

  function median(arr) {
    if (!arr.length) return 0;
    const s = Float32Array.from(arr).sort();
    return s[s.length >> 1];
  }

  function median4(a, b, c, d) {
    let t;
    if (a > b) { t = a; a = b; b = t; }
    if (c > d) { t = c; c = d; d = t; }
    const lo = a > c ? a : c;
    const hi = b < d ? b : d;
    return (lo + hi) * 0.5;
  }

  /**
   * Bright point-source LED detector + tight Gaussian-weighted unclipped core chroma extractor.
   * Rejects dim room edges/bookshelves (peak >= 100) and avoids dense-neighbor color bleed (r <= 4).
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
        thresh = Math.max(36, Math.min(58, Math.round(p85 * 2.4 + 20)));
      } else {
        thresh = 42;
      }
    }

    const cands = [];
    // Real lit LEDs are crisp bright pinpoints (>125); dim needle glare & room spill stay below
    const peakFloor = Math.max(125, thresh + 50);
    for (let y = ring; y < h - ring; y += 2) {
      const row = y * w;
      for (let x = ring; x < w - ring; x += 2) {
        const idx = row + x;
        const v = lum[idx];
        if (v < peakFloor) continue;
        const bg = median4(lum[idx - ring], lum[idx + ring], lum[idx - ringW], lum[idx + ringW]);
        const contrast = v - bg;
        if (contrast < thresh) continue;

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
    // 9px NMS prevents one bright LED bloom/halo from splitting into 2-3 adjacent blobs on phones
    const minDist2 = 81;
    const maxBlobs = 480;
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

      // Sub-pixel centroid (r=3) + tight Gaussian-weighted unclipped chroma (r <= 4)
      let sx = 0, sy = 0, sw = 0;
      let hR = 0, hG = 0, hB = 0, hW = 0;
      let aR = 0, aG = 0, aB = 0, aW = 0;

      for (let dy = -4; dy <= 4; dy++) {
        const py = cy0 + dy;
        if (py < 0 || py >= h) continue;
        const row = py * w;
        for (let dx = -4; dx <= 4; dx++) {
          const d2 = dx * dx + dy * dy;
          if (d2 > 17) continue;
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

          const gw = 1.0 / (1.0 + d2 * 0.35);
          aR += dr * gw; aG += dg * gw; aB += db * gw; aW += gw;

          const maxCh = Math.max(r, g, b);
          const sat = maxCh - Math.min(r, g, b);
          if (maxCh < 248 || sat > 28) {
            const wgt = gw * (0.4 + sat / 160.0);
            hR += dr * wgt;
            hG += dg * wgt;
            hB += db * wgt;
            hW += wgt;
          }
        }
      }

      const fx = sw > 0 ? sx / sw : cx0;
      const fy = sw > 0 ? sy / sw : cy0;
      const useHalo = hW >= 0.6;
      const dR = useHalo ? hR / hW : (aW > 0 ? aR / aW : 0);
      const dG = useHalo ? hG / hW : (aW > 0 ? aG / aW : 0);
      const dB = useHalo ? hB / hW : (aW > 0 ? aB / aW : 0);

      blobs.push({ x: fx, y: fy, score: c.score, peak: c.peak, dR, dG, dB });
    }
    return blobs;
  }

  /**
   * 4-DOF Similarity Optical Flow (translation + scale + roll) between existing tracks and new blobs.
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

    const inliers = [];
    const inlR2 = 28 * 28;
    for (let i = 0; i < coarsePairs.length; i++) {
      const [tr, b, bx, by] = coarsePairs[i];
      const rx = bx - gx, ry = by - gy;
      if (rx * rx + ry * ry <= inlR2) inliers.push([tr.x, tr.y, b.x, b.y]);
    }

    if (inliers.length < 10) {
      return { tx: gx, ty: gy, predict: (x, y) => [x + gx, y + gy] };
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
      return { tx: gx, ty: gy, predict: (x, y) => [x + gx, y + gy] };
    }

    const a = numA / den;
    const b = numB / den;
    const sc = Math.hypot(a, b);
    const rot = Math.atan2(b, a);
    if (sc < 0.92 || sc > 1.08 || Math.abs(rot) > 0.14) {
      return { tx: gx, ty: gy, predict: (x, y) => [x + gx, y + gy] };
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
    let totalSlots = 15;
    let totalRazer = 243;
    let curBurst = -1;
    let curSlot = -1;
    let curSlotMs = 185;
    let clockOffsetMs = null; // min(localNow - serverMs) removes WS/proxy jitter
    let slotHistory = [];     // { burst, slot, at }
    let frameGreenness = [];  // { t, score } for Green-Sync auto-lag calibration
    let finalizedBursts = new Set();
    let calibratedLagMs = 135;

    let tracks = [];
    let nextTrackId = 1;
    let totalKeyframes = 0;
    let ledViews = new Map();
    let latestArcDeg = 0;
    let latestMultiView = 0;
    let flowAccumX = 0;
    let flowAccumY = 0;
    let lastKeyframeSentAt = 0;
    let lastProgressEmitAt = 0;
    let lastFrameSampleAt = 0;

    function makeTrack(b, now) {
      return {
        id: nextTrackId++,
        x: b.x,
        y: b.y,
        missed: 0,
        peakScore: b.score || 50,
        knownId: null,
        verifiedAt: 0,
        verifyConf: 0,
        seenRed: false,
        seenBlue: false,
        seenGreen: false,
        isDynamic: false,
        // Time-windowed history of [t, x, y, dR, dG, dB] over last 6 seconds
        hist: [[now, b.x, b.y, b.dR, b.dG, b.dB]],
      };
    }

    function updateTracksWithBlobs(blobs, now, w, h) {
      // Record global greenness across top saturated blobs (ignores white daylight background spots)
      if (blobs.length >= 4) {
        let sumG = 0;
        let gCnt = 0;
        for (let i = 0; i < blobs.length; i++) {
          const b = blobs[i];
          const mx = Math.max(b.dR, b.dG, b.dB);
          const mn = Math.min(b.dR, b.dG, b.dB);
          if (mx >= 28 && (mx - mn) / mx >= 0.25) {
            sumG += b.dG - Math.max(b.dR, b.dB);
            gCnt++;
          }
        }
        if (gCnt >= 4) {
          frameGreenness.push({ t: now, score: sumG / gCnt });
          const cutoffG = now - 6500;
          while (frameGreenness.length > 600 || (frameGreenness.length && frameGreenness[0].t < cutoffG)) {
            frameGreenness.shift();
          }
        }
      }

      if (!tracks.length) {
        for (let bi = 0; bi < blobs.length; bi++) tracks.push(makeTrack(blobs[bi], now));
        return;
      }

      const motion = estimateMotion(tracks, blobs);
      flowAccumX += motion.tx;
      flowAccumY += motion.ty;

      const usedBlob = new Uint8Array(blobs.length);
      const matchR2 = 18 * 18;

      const order = new Array(tracks.length);
      for (let i = 0; i < tracks.length; i++) order[i] = i;
      order.sort((ia, ib) => {
        const aK = tracks[ia].knownId !== null ? 2 : (tracks[ia].isDynamic ? 1 : 0);
        const bK = tracks[ib].knownId !== null ? 2 : (tracks[ib].isDynamic ? 1 : 0);
        if (aK !== bK) return bK - aK;
        return tracks[ia].missed - tracks[ib].missed;
      });

      const histCutoff = now - 6000;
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
          tr.peakScore = tr.peakScore * 0.85 + (b.score || 50) * 0.15;
          tr.hist.push([now, b.x, b.y, b.dR, b.dG, b.dB]);
          while (tr.hist.length > 500 || (tr.hist.length && tr.hist[0][0] < histCutoff)) {
            tr.hist.shift();
          }
          // Only mark as a real LED once it exhibits >= 2 distinct primary colors (rejects static spill!)
          const mx = Math.max(b.dR, b.dG, b.dB);
          if (mx >= 32) {
            if (b.dR > b.dB * 1.45 && b.dR > b.dG * 1.25) tr.seenRed = true;
            else if (b.dB > b.dR * 1.45 && b.dB > b.dG * 1.15) tr.seenBlue = true;
            else if (b.dG > b.dR * 1.35 && b.dG > b.dB * 1.25) tr.seenGreen = true;
            if ((tr.seenRed && tr.seenBlue) || (tr.seenGreen && (tr.seenRed || tr.seenBlue))) {
              tr.isDynamic = true;
            }
          }
        } else {
          tr.x = px;
          tr.y = py;
          tr.missed++;
          if (tr.missed > 5 && tr.knownId !== null && (now - tr.verifiedAt) > 3000) {
            tr.knownId = null;
          }
        }
      }

      // Prune dead tracks & seed newly visible bulbs
      if (tracks.length > 420) {
        tracks = tracks.filter(tr => tr.missed <= 6);
      }
      for (let bi = 0; bi < blobs.length; bi++) {
        if (usedBlob[bi]) continue;
        if (tracks.length >= 640) break;
        tracks.push(makeTrack(blobs[bi], now));
      }

      // Mid-motion tracked keyframe when moving briskly with >= 28 freshly verified LEDs
      const shiftDist = Math.hypot(flowAccumX, flowAccumY);
      if (
        ws && ws.readyState === 1 &&
        totalKeyframes >= 1 &&
        (now - lastKeyframeSentAt) >= 850 &&
        shiftDist >= w * 0.085
      ) {
        const byIdx = new Map();
        for (let i = 0; i < tracks.length; i++) {
          const tr = tracks[i];
          if (tr.knownId === null || tr.missed > 0) continue;
          if ((now - tr.verifiedAt) > 3200) continue;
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

    /**
     * Retro-slice a completed burst using auto-calibrated Green-Sync lag + exact slot timestamps.
     */
    function finalizeBurst(burstId, w, h, now) {
      if (!decoder || !tracks.length || !ws || ws.readyState !== 1) return;
      if (finalizedBursts.has(burstId)) return;
      finalizedBursts.add(burstId);

      // Gather exact slot start/end timestamps for burstId (slots 0..totalSlots-1)
      const bSlots = slotHistory.filter(s => s.burst === burstId).sort((a, b) => a.slot - b.slot);
      if (bSlots.length < totalSlots) return;
      const nextS0 = slotHistory.find(s => s.burst === burstId + 1 && s.slot === 0);
      const nextS1 = slotHistory.find(s => s.burst === burstId + 1 && s.slot === 1);
      const endOfBurst = nextS0 ? nextS0.at : (bSlots[bSlots.length - 1].at + curSlotMs);

      const bounds = [];
      for (let i = 0; i < bSlots.length; i++) {
        const ts = bSlots[i].at;
        const te = i + 1 < bSlots.length ? bSlots[i + 1].at : endOfBurst;
        bounds.push({ slot: bSlots[i].slot, ts, te, dur: Math.max(60, te - ts) });
      }
      const bStart = bounds[0].ts;
      const bEnd = bounds[bounds.length - 1].te;
      const nextS0End = nextS1 ? nextS1.at : (endOfBurst + curSlotMs);

      // Step 1: Auto-calibrate exact cameraLagMs by cross-correlating global Greenness against Slot 0 (opening + closing)!
      let bestLag = calibratedLagMs;
      let bestScore = -1e9;
      for (let lag = 20; lag <= 420; lag += 10) {
        let inSum = 0, inN = 0, outSum = 0, outN = 0;
        const s0aStart = bounds[0].ts + lag + 0.18 * bounds[0].dur;
        const s0aEnd = bounds[0].te + lag - 0.10 * bounds[0].dur;
        const s0bStart = endOfBurst + lag + 0.18 * Math.max(60, nextS0End - endOfBurst);
        const s0bEnd = nextS0End + lag - 0.10 * Math.max(60, nextS0End - endOfBurst);
        const dataStart = bounds[1].ts + lag + 0.15 * bounds[1].dur;
        const dataEnd = bEnd + lag - 0.10 * bounds[bounds.length - 1].dur;

        for (let i = 0; i < frameGreenness.length; i++) {
          const fg = frameGreenness[i];
          if ((fg.t >= s0aStart && fg.t <= s0aEnd) || (fg.t >= s0bStart && fg.t <= s0bEnd)) {
            inSum += fg.score;
            inN++;
          } else if (fg.t >= dataStart && fg.t <= dataEnd) {
            outSum += fg.score;
            outN++;
          }
        }
        if (inN >= 2 && outN >= 6) {
          const sc = (inSum / inN) - (outSum / outN);
          if (sc > bestScore) {
            bestScore = sc;
            bestLag = lag;
          }
        }
      }
      if (bestScore > 6) {
        calibratedLagMs = bestLag;
      }

      const lag = calibratedLagMs;
      const midTime = 0.5 * (bStart + bEnd) + lag;
      const numSlots = decoder.slots;
      const bestByIndex = new Map();

      for (let ti = 0; ti < tracks.length; ti++) {
        const tr = tracks[ti];
        const hist = tr.hist;
        if (hist.length < numSlots) continue;

        const sR = new Float32Array(numSlots + 1);
        const sG = new Float32Array(numSlots + 1);
        const sB = new Float32Array(numSlots + 1);
        const sN = new Uint16Array(numSlots + 1);
        let midX = tr.x, midY = tr.y, bestMidDt = 1e9;

        for (let hi = 0; hi < hist.length; hi++) {
          const [ft, fx, fy, dr, dg, db] = hist[hi];
          if (ft < bStart + lag - 20 || ft > bEnd + lag + 20) continue;
          const dtMid = Math.abs(ft - midTime);
          if (dtMid < bestMidDt) {
            bestMidDt = dtMid;
            midX = fx;
            midY = fy;
          }
          // Find matching slot interior
          for (let bi = 0; bi < bounds.length; bi++) {
            const bd = bounds[bi];
            if (ft >= bd.ts + lag + 0.22 * bd.dur && ft <= bd.te + lag - 0.10 * bd.dur) {
              const s = bd.slot;
              sR[s] += dr;
              sG[s] += dg;
              sB[s] += db;
              sN[s] += 1;
              break;
            }
          }
        }

        // Self-calibrating per-bulb Red/Blue binary Hamming decoder
        const scores = new Array(numSlots);
        const validScores = [];
        let missing = 0;
        for (let s = 1; s <= numSlots; s++) {
          const cnt = sN[s];
          if (cnt === 0) {
            scores[s - 1] = null;
            missing++;
          } else {
            const sc = Math.log((sR[s] / cnt + 8.0) / (sB[s] / cnt + 8.0));
            scores[s - 1] = sc;
            validScores.push(sc);
          }
        }
        if (missing > 1 || validScores.length < numSlots - 1) continue;

        validScores.sort((a, b) => a - b);
        const k = Math.min(3, Math.floor(validScores.length / 3));
        let loSum = 0, hiSum = 0;
        for (let i = 0; i < k; i++) {
          loSum += validScores[i];
          hiSum += validScores[validScores.length - 1 - i];
        }
        const loMean = loSum / k;
        const hiMean = hiSum / k;
        const span = hiMean - loMean;
        // Static objects (bookshelf, lamp, wall) have near-zero Red<->Blue swing!
        if (span < 0.42) continue;

        const mid = 0.5 * (loMean + hiMean);
        const deadband = 0.08 * span;
        const syms = new Array(numSlots);
        let lowMarginIdx = -1;
        let lowMarginVal = 1e9;
        let erasures = 0;

        for (let i = 0; i < numSlots; i++) {
          const sc = scores[i];
          if (sc === null) {
            syms[i] = null;
            erasures++;
            continue;
          }
          const margin = Math.abs(sc - mid);
          if (margin < lowMarginVal) {
            lowMarginVal = margin;
            lowMarginIdx = i;
          }
          if (margin < deadband) {
            syms[i] = null;
            erasures++;
          } else {
            // 0 = Red (sc > mid), 1 = Blue (sc < mid)
            syms[i] = sc > mid ? 0 : 1;
          }
        }

        let dec = erasures <= 1 ? decoder.decode(syms) : null;
        // Soft-decision fallback: if 0 erasures failed exact/1-err, try hard bits without deadband
        if (!dec && erasures > 1 && missing <= 1) {
          const hard = scores.map(sc => (sc === null ? null : (sc > mid ? 0 : 1)));
          dec = decoder.decode(hard);
        }
        // Soft-decision erasure on single weakest-margin bit if exact/1-err failed
        if (!dec && erasures === 0 && lowMarginIdx >= 0) {
          const soft = syms.slice();
          soft[lowMarginIdx] = null;
          dec = decoder.decode(soft);
        }
        if (!dec) continue;

        const prev = bestByIndex.get(dec.index);
        const rank = dec.conf * 1000 + tr.peakScore;
        if (!prev || rank > prev.rank) {
          // If a dimmer reflection track previously held this same LED ID, demote it
          if (prev && prev.track && prev.track !== tr) {
            prev.track.knownId = null;
          }
          tr.knownId = dec.index;
          tr.verifiedAt = now;
          tr.verifyConf = dec.conf;
          tr.isDynamic = true;
          bestByIndex.set(dec.index, {
            index: dec.index,
            u: Number(((midX / w) * 2 - 1).toFixed(5)),
            v: Number((1 - (midY / h)).toFixed(5)),
            conf: dec.conf,
            rank,
            track: tr,
          });
        } else if (tr !== prev.track) {
          // This track is a dimmer reflection of an already-decoded brighter bulb — clear its ID
          tr.knownId = null;
        }
      }

      // Prune old slot history
      const slotCut = now - 7000;
      if (slotHistory.length > 80) {
        slotHistory = slotHistory.filter(s => s.at >= slotCut);
      }

      const decoded = Array.from(bestByIndex.values());
      if (decoded.length >= 8) {
        totalKeyframes++;
        lastKeyframeSentAt = now;
        flowAccumX = 0;
        flowAccumY = 0;
        for (const p of decoded) {
          ledViews.set(p.index, (ledViews.get(p.index) || 0) + 1);
        }
        ws.send(JSON.stringify({
          type: 'keyframe',
          burst: burstId,
          aspect: w / h,
          points: decoded.map(({ index, u, v, conf }) => ({ index, u, v, conf })),
        }));
        onLog?.(`View #${totalKeyframes}: ${decoded.length} LEDs decoded (auto-lag ${lag}ms, green-sync ${bestScore.toFixed(0)}).`);
      } else {
        onLog?.(`Burst #${burstId + 1}: ${decoded.length} LEDs decoded (auto-lag ${lag}ms, green-sync ${bestScore.toFixed(0)}).`);
      }
    }

    function computeProgressInfo(visibleLeds) {
      const targetLocked = Math.max(40, Math.round(totalRazer * 0.50));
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
      } else if (visibleLeds < 8 && seenAny === 0) {
        label = 'Point camera at your tree';
        phase = 'aim';
      } else if (totalKeyframes < 1) {
        label = 'Locking onto tree lights…';
        phase = 'locking';
      } else if (totalKeyframes < 2) {
        label = `Locked ${seenAny} lights — move slowly to map depth`;
        phase = 'painting';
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

      // 1. Keep only the single brightest track per known LED ID (suppresses twin reflection dots!)
      const bestTrackById = new Map();
      for (let i = 0; i < tracks.length; i++) {
        const tr = tracks[i];
        if (tr.missed > 2 || tr.knownId === null) continue;
        const prev = bestTrackById.get(tr.knownId);
        if (!prev || tr.peakScore > prev.peakScore) {
          bestTrackById.set(tr.knownId, tr);
        }
      }

      // Subtle glowing strand constellation connecting consecutively-numbered locked LEDs
      const visibleById = new Map();
      for (const [id, tr] of bestTrackById) {
        const views = ledViews.get(id) || 0;
        if (views >= 2) visibleById.set(id, tr);
      }

      if (visibleById.size >= 4) {
        lctx.save();
        lctx.strokeStyle = 'rgba(16, 185, 129, 0.28)';
        lctx.lineWidth = 1.1;
        lctx.beginPath();
        const maxJump2 = (w * 0.14) * (w * 0.14);
        for (const [id, tr] of visibleById) {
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

      // 2. Paint physical LEDs live (deduplicated per known LED ID — zero twin reflection dots!)
      const pulse = 0.5 + 0.5 * Math.sin(now * 0.008);
      for (let i = 0; i < tracks.length; i++) {
        const tr = tracks[i];
        if (tr.missed > 2) continue;
        if (tr.knownId !== null && bestTrackById.get(tr.knownId) !== tr) continue;
        const views = tr.knownId !== null ? (ledViews.get(tr.knownId) || 1) : 0;

        if (views >= 2) {
          lctx.fillStyle = 'rgba(16, 185, 129, 0.30)';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 7.2, 0, Math.PI * 2);
          lctx.fill();

          lctx.fillStyle = '#10b981';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 3.5, 0, Math.PI * 2);
          lctx.fill();

          lctx.fillStyle = '#ecfdf5';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 1.3, 0, Math.PI * 2);
          lctx.fill();
        } else if (views === 1) {
          lctx.fillStyle = 'rgba(56, 189, 248, 0.26)';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 6.2, 0, Math.PI * 2);
          lctx.fill();

          lctx.fillStyle = '#38bdf8';
          lctx.beginPath();
          lctx.arc(tr.x, tr.y, 2.8, 0, Math.PI * 2);
          lctx.fill();
        } else if (tr.isDynamic) {
          lctx.strokeStyle = `rgba(255, 255, 255, ${(0.30 + 0.24 * pulse).toFixed(2)})`;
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

      const now = performance.now();
      // Cap pixel readback & tracking to ~30 FPS (avoids 4x duplicate work on 120Hz ProMotion displays!)
      if (now - lastFrameSampleAt < 30) {
        drawAROverlay(liveCanvas.width, liveCanvas.height, now);
        return;
      }
      lastFrameSampleAt = now;

      gctx.drawImage(video, 0, 0, w, h);
      const imgData = gctx.getImageData(0, 0, w, h).data;
      const manualThresh = Number(getThresh?.()) || 0;
      const blobs = detectBlobs(imgData, w, h, manualThresh);

      if (curSlot >= 0) {
        updateTracksWithBlobs(blobs, now, w, h);
      }

      drawAROverlay(w, h, now);

      if (now - lastProgressEmitAt >= 180) {
        lastProgressEmitAt = now;
        const dynCount = tracks.reduce((acc, tr) => acc + (tr.isDynamic && tr.missed <= 2 ? 1 : 0), 0);
        onProgress?.(computeProgressInfo(dynCount));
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
      slotHistory = [];
      frameGreenness = [];
      finalizedBursts.clear();
      ledViews.clear();
      curBurst = -1;
      curSlot = -1;
      clockOffsetMs = null;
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
        slotHistory = [];
        frameGreenness = [];
        finalizedBursts.clear();
        ledViews.clear();
        totalKeyframes = 0;
        latestArcDeg = 0;
        latestMultiView = 0;
        flowAccumX = 0;
        flowAccumY = 0;
        lastKeyframeSentAt = 0;
        lastFrameSampleAt = 0;
        curBurst = -1;
        curSlot = -1;
        clockOffsetMs = null;
        calibratedLagMs = 135;
        curSlotMs = Number(getSlotMs?.()) || 185;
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
            let slotAt = now;
            if (typeof msg.server_ms === 'number') {
              const off = now - msg.server_ms;
              if (clockOffsetMs === null || off < clockOffsetMs) {
                clockOffsetMs = off;
              } else {
                clockOffsetMs += 0.1;
              }
              slotAt = msg.server_ms + clockOffsetMs;
            }
            slotHistory.push({ burst: msg.burst, slot: msg.slot, at: slotAt });
            curBurst = msg.burst;
            curSlot = msg.slot;
            curSlotMs = msg.slot_ms || curSlotMs;

            // Finalize previous burst on slot === 2 (~370ms drain) so even 300ms camera lag
            // captures ALL data slots + the closing Green Sync pulse cleanly!
            if (msg.slot === 2 && msg.burst > 0) {
              const w = grabCanvas.width || video.videoWidth || 480;
              const h = grabCanvas.height || video.videoHeight || 360;
              finalizeBurst(msg.burst - 1, w, h, now);
            }
          } else if (msg.type === 'keyframe_ack') {
            if (msg.led_views && typeof msg.led_views === 'object') {
              for (const [k, v] of Object.entries(msg.led_views)) {
                ledViews.set(Number(k), Number(v));
              }
            }
            const dynCount = tracks.reduce((acc, tr) => acc + (tr.isDynamic && tr.missed <= 2 ? 1 : 0), 0);
            const info = computeProgressInfo(dynCount);
            onProgress?.(info);
            onStateChange?.({ running: true, keyframes: msg.keyframes, ready: info.ready });
          } else if (msg.type === 'preview_3d' && msg.map) {
            const st = msg.map.stats || {};
            latestArcDeg = Number(st.arc_deg || 0);
            latestMultiView = Number(st.multi_view_leds || 0);
            const dynCount = tracks.reduce((acc, tr) => acc + (tr.isDynamic && tr.missed <= 2 ? 1 : 0), 0);
            const info = computeProgressInfo(dynCount);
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
        curSlotMs = Number(ms) || 185;
        if (ws && ws.readyState === 1) {
          ws.send(JSON.stringify({ type: 'set_speed', slot_ms: curSlotMs }));
        }
      },
    };
  };
})();
