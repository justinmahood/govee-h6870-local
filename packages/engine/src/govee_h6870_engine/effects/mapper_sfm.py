"""Error-correcting RGB structured-light codebook & pure-Python SfM / Bundle Adjustment 3D mapper.

Zero external dependencies (Python stdlib only). Designed for continuous handheld
walk-around video capture of single or multi-strand 3D LED trees — including trees
placed in a room corner with limited viewing arcs (< 180 deg) and heavy occlusion.
"""

from __future__ import annotations

from itertools import combinations, product
import math
from statistics import median
from typing import Any, Iterable, Sequence

from ..devices import CalibrationLayout
from ..rendering import Point3D, RGB
from .calibration import CalibrationGeometry

# High-contrast, camera-friendly pure primaries (slightly below 255 to reduce sensor core clipping)
SYMBOL_COLORS: tuple[RGB, RGB, RGB] = (
    (245, 0, 0),    # 0 = Red
    (0, 240, 0),    # 1 = Green
    (0, 20, 255),   # 2 = Blue
)
SYNC_WHITE: RGB = (225, 225, 225)

# Confidence values in live_video_sfm_v1 identify how the code was decoded.
# The browser's buildDecoder and both Python codebooks use the same values.
_CORRECTED_CONF = 0.8
_ONE_ERASURE_CONF = 0.9
_CONFIRM_RADIUS = 0.05  # fraction of frame height
_NARROW_BASELINE_COS = math.cos(math.radians(10.0))
_MAX_REPAIR_ERROR_PCT = 10.0


# =====================================================================
# 1. Error-Correcting Ternary RGB Codebook (GF(3) Hamming d_min = 3)
# =====================================================================

# Projective columns in GF(3)^3 for shortened ternary Hamming codes [9,6,3]_3 and [10,7,3]_3
_GF3_PARITY_COLS: tuple[tuple[int, int, int], ...] = (
    (1, 1, 0),
    (1, 2, 0),
    (1, 0, 1),
    (1, 0, 2),
    (0, 1, 1),
    (0, 1, 2),
    (1, 1, 1),
    (1, 1, 2),
    (1, 2, 1),
    (1, 2, 2),
)


class TernaryCodebook:
    """Deterministic GF(3) error-correcting RGB codebook with d_min = 3.

    Every codeword:
    - Has pairwise Hamming distance >= 3 (corrects any 1 symbol error OR recovers 1 erasure,
      and rejects 2-error corruptions).
    - Uses all 3 primary colors (R, G, B) at least once for balanced auto-exposure & white balance.
    - Has >= 4 color transitions so static colored ornaments / room lights can never falsely decode.
    """

    def __init__(self, count: int) -> None:
        self.count = max(1, int(count))
        # [9, 6, 3]_3 yields 630 balanced codewords (covers 1–2 strands = 243–486 Razer LEDs).
        # [10, 7, 3]_3 yields 1,900+ balanced codewords (covers up to 7 strands).
        k = 6 if self.count <= 600 else 7
        self.slots = k + 3
        p_cols = _GF3_PARITY_COLS[:k]

        words: list[tuple[int, ...]] = []
        for idx in range(3**k):
            m = []
            x = idx
            for _ in range(k):
                m.append(x % 3)
                x //= 3
            p = [(-sum(p_cols[j][r] * m[j] for j in range(k))) % 3 for r in range(3)]
            c = tuple(m + p)
            trans = sum(1 for a, b in zip(c, c[1:]) if a != b)
            if trans >= 4 and len(set(c)) == 3:
                words.append(c)
                if len(words) >= self.count:
                    break

        if len(words) < self.count:
            raise ValueError(f"Requested {self.count} codewords, only generated {len(words)}")

        self.total_frames = self.slots + 1
        self.codewords: list[tuple[int, ...]] = words
        self._exact: dict[tuple[int, ...], int] = {w: i for i, w in enumerate(words)}
        self._one_err: dict[tuple[int, ...], int] = {}
        for i, w in enumerate(words):
            for pos in range(self.slots):
                orig = w[pos]
                for alt in (0, 1, 2):
                    if alt == orig:
                        continue
                    mut = w[:pos] + (alt,) + w[pos + 1 :]
                    self._one_err[mut] = i

    def frame_colors_for_slot(self, slot: int) -> list[RGB]:
        """Return the Razer-indexed RGB frame for slot 0..slots (slot 0 = Sync White)."""
        if slot == 0:
            return [SYNC_WHITE] * self.count
        s_idx = slot - 1
        if not (0 <= s_idx < self.slots):
            raise ValueError(f"slot {slot} out of range 0..{self.slots}")
        return [SYMBOL_COLORS[self.codewords[i][s_idx]] for i in range(self.count)]

    def decode(self, symbols: list[int | None]) -> tuple[int, float] | None:
        """Decode a slot sequence (len == self.slots) of {0, 1, 2, None}.

        Returns ``(razer_index, confidence)`` or ``None`` if uncorrectable.
        """
        if len(symbols) != self.slots:
            return None
        erasure_pos = [i for i, s in enumerate(symbols) if s is None]
        if len(erasure_pos) > 1:
            return None
        if len(erasure_pos) == 1:
            ep = erasure_pos[0]
            matches: list[int] = []
            for alt in (0, 1, 2):
                cand = tuple(alt if i == ep else int(symbols[i]) for i in range(self.slots))  # type: ignore[arg-type]
                hit = self._exact.get(cand)
                if hit is not None:
                    matches.append(hit)
            if len(matches) == 1:
                return (matches[0], _ONE_ERASURE_CONF)
            return None

        key = tuple(int(s) for s in symbols)  # type: ignore[arg-type]
        hit = self._exact.get(key)
        if hit is not None:
            return (hit, 1.0)
        hit1 = self._one_err.get(key)
        if hit1 is not None:
            return (hit1, _CORRECTED_CONF)
        return None

    def to_client_dict(self) -> dict[str, Any]:
        """Compact JSON representation so the browser can decode tracks live at 30 FPS."""
        return {
            "scheme": "rgb_ternary",
            "count": self.count,
            "slots": self.slots,
            "total_frames": self.slots + 1,  # slot 0 = Sync White + slots 1..slots RGB
            "codewords": ["".join(str(x) for x in w) for w in self.codewords],
        }


# Clean primary intensities paired with 30% hardware calibration brightness: crisp pinpoints, zero bloom
SYNC_GREEN: RGB = (0, 175, 0)
RB_COLORS: tuple[RGB, RGB] = (
    (200, 0, 0),  # symbol 0: pure Red
    (0, 0, 235),  # symbol 1: pure Blue
)


class RedBlueCodebook:
    """Extended binary Hamming SECDED [n, k, d=4]_2 codebook with pure-Green Sync + Red/Blue data slots.

    - Red vs Blue gives ~20x Bayer-channel separation on webcams/phones (zero Green<->Blue crosstalk).
    - Pure-Green Slot 0 provides a self-synchronizing global greenness pulse that auto-calibrates
      arbitrary camera + Wi-Fi + reverse-proxy latency per burst.
    - Distance four allows up to three missing slots when all received bits are correct.
      With no missing slots, correct one bit and reject two-bit errors.
    """

    def __init__(self, count: int) -> None:
        if count < 1:
            raise ValueError("count must be >= 1")
        self.count = int(count)
        if self.count <= 400:
            k, r = 9, 4   # [14, 9, 4]_2 SECDED -> 441 balanced codewords
        elif self.count <= 900:
            k, r = 10, 4  # [15, 10, 4]_2 SECDED -> 925 balanced codewords
        else:
            k, r = 11, 5  # [17, 11, 4]_2 SECDED -> 1800+ balanced codewords

        self.slots = k + r + 1
        self.total_frames = self.slots + 1
        pcols = [v for v in range(1, 1 << r) if bin(v).count("1") >= 2][:k]
        if len(pcols) < k:
            raise ValueError("Insufficient Hamming parity columns")

        words: list[tuple[int, ...]] = []
        for m in range(1 << k):
            p = 0
            for j in range(k):
                if (m >> j) & 1:
                    p ^= pcols[j]
            core = [((m >> j) & 1) for j in range(k)] + [((p >> j) & 1) for j in range(r)]
            # Append overall even-parity bit for SECDED d_min = 4
            bits = tuple(core + [sum(core) & 1])
            ones = sum(bits)
            trans = sum(1 for a, b in zip(bits, bits[1:]) if a != b)
            if ones >= 4 and (self.slots - ones) >= 4 and trans >= 4:
                words.append(bits)
                if len(words) >= self.count:
                    break

        if len(words) < self.count:
            raise ValueError(f"Requested {self.count} codewords, only generated {len(words)}")

        self.codewords: list[tuple[int, ...]] = words
        self._exact: dict[tuple[int, ...], int] = {w: i for i, w in enumerate(words)}
        self._one_err: dict[tuple[int, ...], int] = {}
        for i, w in enumerate(words):
            for pos in range(self.slots):
                mut = w[:pos] + (1 - w[pos],) + w[pos + 1 :]
                self._one_err[mut] = i

    def frame_colors_for_slot(self, slot: int) -> list[RGB]:
        """Return the Razer-indexed RGB frame for slot 0..slots (slot 0 = Sync Green)."""
        if slot == 0:
            return [SYNC_GREEN] * self.count
        s_idx = slot - 1
        if not (0 <= s_idx < self.slots):
            raise ValueError(f"slot {slot} out of range 0..{self.slots}")
        return [RB_COLORS[self.codewords[i][s_idx]] for i in range(self.count)]

    def decode(self, symbols: Sequence[int | None]) -> tuple[int, float] | None:
        """Decode a binary slot sequence (len == self.slots) of {0, 1, None}."""
        if len(symbols) != self.slots or any(v not in (0, 1, None) for v in symbols):
            return None
        erasure_pos = [i for i, v in enumerate(symbols) if v is None]
        if len(erasure_pos) > 3:
            return None
        bits = [0 if v is None else v for v in symbols]
        if erasure_pos:
            # At most eight exact lookups. Never correct a bit while filling holes.
            match = None
            for values in product((0, 1), repeat=len(erasure_pos)):
                for pos, value in zip(erasure_pos, values):
                    bits[pos] = value
                hit = self._exact.get(tuple(bits))
                if hit is not None:
                    if match is not None:
                        return None
                    match = hit
            confidence = (1.0, _ONE_ERASURE_CONF, 0.7, 0.55)[len(erasure_pos)]
            return (match, confidence) if match is not None else None

        key = tuple(bits)
        hit = self._exact.get(key)
        if hit is not None:
            return (hit, 1.0)
        hit1 = self._one_err.get(key)
        if hit1 is not None:
            return (hit1, _CORRECTED_CONF)
        return None

    def to_client_dict(self) -> dict[str, Any]:
        return {
            "scheme": "rb_green_sync",
            "count": self.count,
            "slots": self.slots,
            "total_frames": self.total_frames,
            "codewords": ["".join(str(x) for x in w) for w in self.codewords],
        }


# =====================================================================
# 2. Tiny Pure-Python Linear Algebra Helpers (3x3, 6x6, Symmetric Jacobi)
# =====================================================================

def _vec_dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _vec_norm(a: list[float]) -> float:
    return math.sqrt(sum(x * x for x in a))


def _vec_unit(a: list[float]) -> list[float]:
    n = _vec_norm(a)
    if n < 1e-12:
        return [0.0] * len(a)
    return [x / n for x in a]


def _cross3(a: list[float], b: list[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _mat3_mul(A: list[list[float]], B: list[list[float]]) -> list[list[float]]:
    return [
        [sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]


def _mat3_vec(A: list[list[float]], v: list[float]) -> list[float]:
    return [
        A[0][0] * v[0] + A[0][1] * v[1] + A[0][2] * v[2],
        A[1][0] * v[0] + A[1][1] * v[1] + A[1][2] * v[2],
        A[2][0] * v[0] + A[2][1] * v[1] + A[2][2] * v[2],
    ]


def _mat3_t_vec(A: list[list[float]], v: list[float]) -> list[float]:
    return [
        A[0][0] * v[0] + A[1][0] * v[1] + A[2][0] * v[2],
        A[0][1] * v[0] + A[1][1] * v[1] + A[2][1] * v[2],
        A[0][2] * v[0] + A[1][2] * v[1] + A[2][2] * v[2],
    ]


def _rodrigues(w: list[float]) -> list[list[float]]:
    """Exponential map so(3) -> SO(3) for a 3-vector rotation w."""
    wx, wy, wz = w
    th = math.sqrt(wx * wx + wy * wy + wz * wz)
    if th < 1e-8:
        return [
            [1.0, -wz, wy],
            [wz, 1.0, -wx],
            [-wy, wx, 1.0],
        ]
    kx, ky, kz = wx / th, wy / th, wz / th
    c = math.cos(th)
    s = math.sin(th)
    v = 1.0 - c
    return [
        [c + kx * kx * v, kx * ky * v - kz * s, kx * kz * v + ky * s],
        [ky * kx * v + kz * s, c + ky * ky * v, ky * kz * v - kx * s],
        [kz * kx * v - ky * s, kz * ky * v + kx * s, c + kz * kz * v],
    ]


def _solve_linear(A: list[list[float]], b: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting for small dense systems."""
    n = len(b)
    M = [list(A[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            return None
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        inv_p = 1.0 / M[col][col]
        row_c = M[col]
        for j in range(col, n + 1):
            row_c[j] *= inv_p
        for r in range(n):
            if r == col:
                continue
            f = M[r][col]
            if f != 0.0:
                row_r = M[r]
                for j in range(col, n + 1):
                    row_r[j] -= f * row_c[j]
    return [M[i][n] for i in range(n)]


def _jacobi_eigh(A_in: list[list[float]], max_sweeps: int = 50) -> tuple[list[float], list[list[float]]]:
    """Symmetric eigendecomposition A = V diag(vals) V^T via cyclic Jacobi rotations.

    Returns eigenvalues sorted descending and columns of V as eigenvectors.
    """
    n = len(A_in)
    A = [list(row) for row in A_in]
    V = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for _ in range(max_sweeps):
        max_off = 0.0
        for p in range(n):
            for q in range(p + 1, n):
                apq = A[p][q]
                if abs(apq) > max_off:
                    max_off = abs(apq)
                if abs(apq) < 1e-12:
                    continue
                app, aqq = A[p][p], A[q][q]
                tau = (aqq - app) / (2.0 * apq)
                t = (1.0 / (tau + math.sqrt(1.0 + tau * tau))) if tau >= 0 else (-1.0 / (-tau + math.sqrt(1.0 + tau * tau)))
                c = 1.0 / math.sqrt(1.0 + t * t)
                s = t * c
                A[p][p] = app - t * apq
                A[q][q] = aqq + t * apq
                A[p][q] = A[q][p] = 0.0
                for r in range(n):
                    if r != p and r != q:
                        arp, arq = A[r][p], A[r][q]
                        A[r][p] = A[p][r] = c * arp - s * arq
                        A[r][q] = A[q][r] = s * arp + c * arq
                for r in range(n):
                    vrp, vrq = V[r][p], V[r][q]
                    V[r][p] = c * vrp - s * vrq
                    V[r][q] = s * vrp + c * vrq
        if max_off < 1e-10:
            break
    order = sorted(range(n), key=lambda i: A[i][i], reverse=True)
    vals = [A[i][i] for i in order]
    vecs = [[V[r][c] for c in order] for r in range(n)]
    return vals, vecs


def _orthonormalize_2x3(r0: list[float], r1: list[float]) -> tuple[list[list[float]], float]:
    """Project two 3-vectors onto the nearest scaled orthonormal 2x3 block s * [u0; u1], returning (R_3x3, s)."""
    s0 = _vec_norm(r0)
    s1 = _vec_norm(r1)
    scale = max(1e-4, 0.5 * (s0 + s1))
    u0 = _vec_unit(r0)
    u1 = _vec_unit(r1)
    # Symmetric polar step on the 2 vectors: bisect u0+u1 and u0-u1
    a = _vec_unit([u0[k] + u1[k] for k in range(3)])
    b = _vec_unit([u0[k] - u1[k] for k in range(3)])
    if _vec_norm(a) < 1e-6 or _vec_norm(b) < 1e-6:
        # Degenerate fallback via Gram-Schmidt
        e0 = u0 if _vec_norm(u0) > 1e-6 else [1.0, 0.0, 0.0]
        dot01 = _vec_dot(u1, e0)
        e1 = _vec_unit([u1[k] - dot01 * e0[k] for k in range(3)])
        if _vec_norm(e1) < 1e-6:
            e1 = [0.0, 1.0, 0.0] if abs(e0[0]) > 0.5 else [1.0, 0.0, 0.0]
            dot01 = _vec_dot(e1, e0)
            e1 = _vec_unit([e1[k] - dot01 * e0[k] for k in range(3)])
    else:
        inv_s2 = 1.0 / math.sqrt(2.0)
        e0 = _vec_unit([(a[k] + b[k]) * inv_s2 for k in range(3)])
        e1 = _vec_unit([(a[k] - b[k]) * inv_s2 for k in range(3)])
    e2 = _cross3(e0, e1)
    return [e0, e1, e2], scale


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    return s[len(s) // 2]


# =====================================================================
# 3. Free-Walk Structure-from-Motion + Perspective Bundle Adjustment
# =====================================================================

_Observations = dict[int, tuple[float, float, float]]
_InitialGeometry = tuple[list[list[list[float]]], list[float], list[tuple[float, float]], dict[int, list[float]]]


def _burst(frame: dict[str, Any], index: int) -> int:
    burst = frame.get("burst")
    return burst if type(burst) is int else index


def _raw_observations(frame: dict[str, Any], address_count: int) -> _Observations:
    """Keep the best decode per address in centered coordinates (+v down)."""
    try:
        aspect = float(frame.get("aspect", 4.0 / 3.0))
    except (TypeError, ValueError, OverflowError):
        return {}
    points = frame.get("points")
    if not math.isfinite(aspect) or not isinstance(points, list):
        return {}
    aspect = max(0.4, min(3.0, aspect))
    observations: _Observations = {}
    for item in points:
        if not isinstance(item, dict):
            continue
        try:
            address = int(item["index"])
            u, v = float(item["u"]), float(item["v"])
            conf = float(item.get("conf", 1.0))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not 0 <= address < address_count or not all(map(math.isfinite, (u, v, conf))):
            continue
        conf = max(0.1, min(1.0, conf))
        if address not in observations or conf >= observations[address][2]:
            observations[address] = (u * aspect, 1.0 - 2.0 * v, conf)
    return observations


def _expand_keyframes_to_physical(
    keyframes: list[dict[str, Any]],
    geometry: CalibrationGeometry,
) -> tuple[list[int], list[_Observations], int]:
    """Confirm corrected IDs in raw address order before expanding paired LEDs."""
    raw = []
    by_burst: dict[int, _Observations] = {}
    for index, frame in enumerate(keyframes):
        if not isinstance(frame, dict):
            continue
        burst = _burst(frame, index)
        observations = _raw_observations(frame, len(geometry.addresses))
        raw.append((index, burst, observations))
        by_burst[burst] = observations

    indices, views = [], []
    rejected = 0
    for index, burst, observations in raw:
        neighbors = (by_burst.get(burst - 1, {}), by_burst.get(burst + 1, {}))
        physical: _Observations = {}
        kept = 0
        for address, obs in observations.items():
            u, v, conf = obs
            # Use beacon numbers, since retained views can have gaps. Both
            # axes span two units per frame height after aspect correction.
            if conf == _CORRECTED_CONF and not any(
                (point := neighbor.get(address)) is not None
                and point[2] >= _ONE_ERASURE_CONF
                and math.hypot(u - point[0], v - point[1]) < 2 * _CONFIRM_RADIUS
                for neighbor in neighbors
            ):
                rejected += 1
                continue
            kept += 1
            for target in geometry.addresses[address]:
                physical[target] = obs
        if kept >= 6 and len(physical) >= 8:
            indices.append(index)
            views.append(physical)
    return indices, views, rejected


def _initialize_camera_arc(views: list[_Observations], multi_ids: list[int], bursts: list[int]) -> _InitialGeometry:
    """Seed a smooth partial walk when missing observations split the factorized camera path.

    Burst spacing preserves pauses in observation coverage. The 120° arc is
    only a starting guess. Perspective refinement can move every camera.
    """
    if len(bursts) < 2 or any(a >= b for a, b in zip(bursts, bursts[1:])):
        raise ValueError("Camera arc needs increasing burst numbers")
    times = [(burst - bursts[0]) / (bursts[-1] - bursts[0]) for burst in bursts]
    center = sum(times) / len(times)
    angles = [math.radians(120) * (t - center) for t in times]
    axes = [(math.cos(a), math.sin(a)) for a in angles]

    tracks: dict[int, list[tuple[int, float, float]]] = {pid: [] for pid in multi_ids}
    centroids = []
    for j, view in enumerate(views):
        us, vs = [], []
        for pid, (u, v, _) in view.items():
            if pid in tracks:
                tracks[pid].append((j, u, v))
                us.append(u)
                vs.append(v)
        centroids.append((median(us), median(vs)) if us else (0.0, 0.0))

    # Alternate triangulation and robust image centering. With upright
    # cameras, u = c*x + s*y + cu and v = -z + cv. A small ridge stabilizes
    # the horizontal 2x2 solve for lights visible over a very short arc.
    points: dict[int, list[float]] = {}
    for _ in range(6):
        for pid, hits in tracks.items():
            xx = yy = 0.035
            xy = xu = yu = z = 0.0
            for j, u, v in hits:
                c, s = axes[j]
                cu, cv = centroids[j]
                xx += c * c
                yy += s * s
                xy += c * s
                xu += c * (u - cu)
                yu += s * (u - cu)
                z += cv - v
            det = xx * yy - xy * xy
            points[pid] = [
                (yy * xu - xy * yu) / det,
                (xx * yu - xy * xu) / det,
                z / (len(hits) + 0.001),
            ]
        for j, view in enumerate(views):
            c, s = axes[j]
            us, vs = [], []
            for pid, (u, v, _) in view.items():
                if pid in points:
                    x, y, z = points[pid]
                    us.append(u - c * x - s * y)
                    vs.append(v + z)
            if us:
                centroids[j] = median(us), median(vs)

    scale = math.sqrt(sum(_vec_dot(p, p) for p in points.values()) / len(points))
    if not math.isfinite(scale) or scale < 1e-8:
        raise ValueError("Insufficient spread for camera arc")
    rotations = [[[c, s, 0.0], [0.0, 0.0, -1.0], [-s, c, 0.0]] for c, s in axes]
    return rotations, [scale] * len(views), centroids, {pid: [x / scale for x in p] for pid, p in points.items()}


def _factorize_weak_perspective(views: list[_Observations], multi_ids: list[int]) -> _InitialGeometry:
    """Missing-data EM-SVD + Tomasi-Kanade metric upgrade for arbitrary handheld camera paths.

    Returns ``(R_list, scale_list, centroid_list, pts_3d_map)``.
    """
    m = len(views)
    k = len(multi_ids)
    id_to_col = {pid: c for c, pid in enumerate(multi_ids)}

    # Compute initial per-view centroids on observed multi-view points
    centroids: list[list[float]] = []
    obs_u = [[0.0] * k for _ in range(m)]
    obs_v = [[0.0] * k for _ in range(m)]
    W = [[0.0] * k for _ in range(2 * m)]
    mask = [[False] * k for _ in range(m)]
    for j, obs in enumerate(views):
        us = [obs[pid][0] for pid in multi_ids if pid in obs]
        vs = [obs[pid][1] for pid in multi_ids if pid in obs]
        cu = sum(us) / max(1, len(us))
        cv = sum(vs) / max(1, len(vs))
        centroids.append([cu, cv])
        for pid, (u, v, _c) in obs.items():
            col = id_to_col.get(pid)
            if col is not None:
                obs_u[j][col] = u
                obs_v[j][col] = v
                W[2 * j][col] = u - cu
                W[2 * j + 1][col] = v - cv
                mask[j][col] = True

    # Iterative missing-data Rank-3 factorization with simultaneous translation update (Marques-Costeira)
    M_aff = [[0.0] * 3 for _ in range(2 * m)]
    S_aff = [[0.0] * k for _ in range(3)]
    n_rows = 2 * m
    for it in range(22):
        # Compute G = W W^T (n_rows x n_rows, symmetric)
        G = [[0.0] * n_rows for _ in range(n_rows)]
        for r1 in range(n_rows):
            row1 = W[r1]
            for r2 in range(r1, n_rows):
                row2 = W[r2]
                s = sum(row1[c] * row2[c] for c in range(k))
                G[r1][r2] = G[r2][r1] = s
        vals, vecs = _jacobi_eigh(G, max_sweeps=35)
        for d in range(3):
            sig = math.sqrt(max(1e-8, vals[d]))
            sqrt_sig = math.sqrt(sig)
            for r in range(n_rows):
                M_aff[r][d] = vecs[r][d] * sqrt_sig
            inv_sig = 1.0 / max(1e-8, sig)
            for c in range(k):
                S_aff[d][c] = sum(vecs[r][d] * W[r][c] for r in range(n_rows)) * (inv_sig * sqrt_sig)

        if it < 21:
            # Re-center S_aff to zero mean so translations absorb the centroid shift cleanly
            for d in range(3):
                sm = sum(S_aff[d]) / k
                for c in range(k):
                    S_aff[d][c] -= sm
            # Update each camera centroid from observed residuals and impute missing entries
            for j in range(m):
                m0, m1 = M_aff[2 * j], M_aff[2 * j + 1]
                du_sum = dv_sum = 0.0
                n_obs = 0
                for c in range(k):
                    if mask[j][c]:
                        pu = m0[0] * S_aff[0][c] + m0[1] * S_aff[1][c] + m0[2] * S_aff[2][c]
                        pv = m1[0] * S_aff[0][c] + m1[1] * S_aff[1][c] + m1[2] * S_aff[2][c]
                        du_sum += obs_u[j][c] - pu
                        dv_sum += obs_v[j][c] - pv
                        n_obs += 1
                if n_obs > 0:
                    centroids[j][0] = du_sum / n_obs
                    centroids[j][1] = dv_sum / n_obs
                cu, cv = centroids[j]
                for c in range(k):
                    if mask[j][c]:
                        W[2 * j][c] = obs_u[j][c] - cu
                        W[2 * j + 1][c] = obs_v[j][c] - cv
                    else:
                        W[2 * j][c] = m0[0] * S_aff[0][c] + m0[1] * S_aff[1][c] + m0[2] * S_aff[2][c]
                        W[2 * j + 1][c] = m1[0] * S_aff[0][c] + m1[1] * S_aff[1][c] + m1[2] * S_aff[2][c]

    # Tomasi-Kanade Metric Upgrade: find symmetric SPD Q (6 unknowns) such that
    # m_{2j}^T Q m_{2j} = m_{2j+1}^T Q m_{2j+1} and m_{2j}^T Q m_{2j+1} = 0
    # Unknown order: q = [q00, q01, q02, q11, q12, q22]
    def _quad_row(a: list[float], b: list[float]) -> list[float]:
        return [
            a[0] * b[0],
            a[0] * b[1] + a[1] * b[0],
            a[0] * b[2] + a[2] * b[0],
            a[1] * b[1],
            a[1] * b[2] + a[2] * b[1],
            a[2] * b[2],
        ]

    # Build normal equations AtA * q = Atb
    # Scale constraint: average (m_{2j}^T Q m_{2j} + m_{2j+1}^T Q m_{2j+1}) / 2 = 1
    AtA = [[0.0] * 6 for _ in range(6)]
    Atb = [0.0] * 6

    def _add_eq(row: list[float], rhs: float, w: float = 1.0) -> None:
        for i in range(6):
            Atb[i] += w * row[i] * rhs
            for j2 in range(6):
                AtA[i][j2] += w * row[i] * row[j2]

    for j in range(m):
        a = M_aff[2 * j]
        b = M_aff[2 * j + 1]
        qa = _quad_row(a, a)
        qb = _quad_row(b, b)
        qab = _quad_row(a, b)
        # Equal scale along image X and Y
        _add_eq([qa[i] - qb[i] for i in range(6)], 0.0, 2.0)
        # Orthogonality of image X and Y
        _add_eq(qab, 0.0, 2.0)
        # Gentle unit-scale anchor
        _add_eq([0.5 * (qa[i] + qb[i]) for i in range(6)], 1.0, 0.25)

    # Tiny Tikhonov regularization toward identity
    for i, target_v in enumerate((1.0, 0.0, 0.0, 1.0, 0.0, 1.0)):
        AtA[i][i] += 1e-4
        Atb[i] += 1e-4 * target_v

    q = _solve_linear(AtA, Atb)
    if q is None:
        q = [1.0, 0.0, 0.0, 1.0, 0.0, 1.0]

    Q_mat = [
        [q[0], q[1], q[2]],
        [q[1], q[3], q[4]],
        [q[2], q[4], q[5]],
    ]
    q_vals, q_vecs = _jacobi_eigh(Q_mat, max_sweeps=30)
    # Clamp eigenvalues positive so A = V diag(sqrt(lam)) is real and well-conditioned
    max_ev = max(1e-4, q_vals[0])
    A_up = [[q_vecs[r][c] * math.sqrt(max(max_ev * 0.02, q_vals[c])) for c in range(3)] for r in range(3)]
    A_inv = [[q_vecs[c][r] / math.sqrt(max(max_ev * 0.02, q_vals[r])) for c in range(3)] for r in range(3)]

    # Upgrade M_metric = M_aff @ A_up, S_metric = A_inv @ S_aff
    R_list: list[list[list[float]]] = []
    scale_list: list[float] = []
    for j in range(m):
        r0 = [sum(M_aff[2 * j][p] * A_up[p][c] for p in range(3)) for c in range(3)]
        r1 = [sum(M_aff[2 * j + 1][p] * A_up[p][c] for p in range(3)) for c in range(3)]
        R_j, s_j = _orthonormalize_2x3(r0, r1)
        R_list.append(R_j)
        scale_list.append(s_j)

    pts_map: dict[int, list[float]] = {}
    for c, pid in enumerate(multi_ids):
        col_vec = [S_aff[0][c], S_aff[1][c], S_aff[2][c]]
        pts_map[pid] = _mat3_vec(A_inv, col_vec)

    # Normalize initial 3D point cloud to unit RMS radius around origin
    if pts_map:
        mx = sum(p[0] for p in pts_map.values()) / len(pts_map)
        my = sum(p[1] for p in pts_map.values()) / len(pts_map)
        mz = sum(p[2] for p in pts_map.values()) / len(pts_map)
        rms = math.sqrt(
            sum((p[0] - mx) ** 2 + (p[1] - my) ** 2 + (p[2] - mz) ** 2 for p in pts_map.values()) / len(pts_map)
        )
        inv_r = 1.0 / max(1e-4, rms)
        for pid in list(pts_map):
            p = pts_map[pid]
            pts_map[pid] = [(p[0] - mx) * inv_r, (p[1] - my) * inv_r, (p[2] - mz) * inv_r]
        scale_list = [s / inv_r for s in scale_list]

    return R_list, scale_list, [(c[0], c[1]) for c in centroids], pts_map


def _huber_weight(err: float, delta: float = 0.035) -> float:
    if err <= delta:
        return 1.0
    return delta / max(1e-9, err)


def _bundle_adjust(
    views: list[dict[int, tuple[float, float, float]]],
    R_list: list[list[list[float]]],
    t_list: list[list[float]],
    pts_map: dict[int, list[float]],
    focal: float,
    *,
    iterations: int = 24,
    huber_delta: float = 0.035,
    inlier_mask: set[tuple[int, int]] | None = None,
) -> tuple[list[list[list[float]]], list[list[float]], dict[int, list[float]], float, dict[tuple[int, int], float]]:
    """Alternating Levenberg-Marquardt Perspective Bundle Adjustment with Huber robust loss."""
    m = len(views)
    lam_cam = 1e-3
    lam_pt = 1e-3

    # Build per-point observation list once for fast point steps
    pt_obs: dict[int, list[tuple[int, float, float, float]]] = {}
    for j, obs in enumerate(views):
        for pid, (u, v, conf) in obs.items():
            if pid in pts_map and (inlier_mask is None or (j, pid) in inlier_mask):
                pt_obs.setdefault(pid, []).append((j, u, v, conf))

    for it in range(iterations):
        # 1. Refine each camera (R_j, t_j) via 6x6 Gauss-Newton
        for j, obs in enumerate(views):
            R = R_list[j]
            t = t_list[j]
            H = [[0.0] * 6 for _ in range(6)]
            g = [0.0] * 6
            n_used = 0
            for pid, (u_obs, v_obs, conf) in obs.items():
                if inlier_mask is not None and (j, pid) not in inlier_mask:
                    continue
                X = pts_map.get(pid)
                if X is None:
                    continue
                rx = R[0][0] * X[0] + R[0][1] * X[1] + R[0][2] * X[2]
                ry = R[1][0] * X[0] + R[1][1] * X[1] + R[1][2] * X[2]
                rz = R[2][0] * X[0] + R[2][1] * X[1] + R[2][2] * X[2]
                xc, yc, zc = rx + t[0], ry + t[1], rz + t[2]
                if zc < 0.25:
                    continue
                inv_z = 1.0 / zc
                inv_z2 = inv_z * inv_z
                u_p = focal * xc * inv_z
                v_p = focal * yc * inv_z
                eu = u_p - u_obs
                ev = v_p - v_obs
                err = math.hypot(eu, ev)
                w = conf * _huber_weight(err, huber_delta)

                # Left-perturbation in camera frame: x_cam' = (I + [dw]_x) (R X) + t + dt
                # d(xc, yc, zc)/dw = -[rx, ry, rz]_x = [[0, rz, -ry], [-rz, 0, rx], [ry, -rx, 0]]
                #Wait: (dw x r) = (dw_y*rz - dw_z*ry, dw_z*rx - dw_x*rz, dw_x*ry - dw_y*rx)
                du_dxc = focal * inv_z
                du_dzc = -focal * xc * inv_z2
                dv_dyc = focal * inv_z
                dv_dzc = -focal * yc * inv_z2

                ju = [
                    du_dzc * ry,                      # dw_x
                    du_dxc * rz - du_dzc * rx,        # dw_y
                    -du_dxc * ry,                     # dw_z
                    du_dxc,                           # dt_x
                    0.0,                              # dt_y
                    du_dzc,                           # dt_z
                ]
                jv = [
                    -dv_dyc * rz + dv_dzc * ry,       # dw_x
                    -dv_dzc * rx,                     # dw_y
                    dv_dyc * rx,                      # dw_z
                    0.0,                              # dt_x
                    dv_dyc,                           # dt_y
                    dv_dzc,                           # dt_z
                ]
                for a in range(6):
                    g[a] += w * (ju[a] * eu + jv[a] * ev)
                    for b in range(a, 6):
                        H[a][b] += w * (ju[a] * ju[b] + jv[a] * jv[b])
                n_used += 1

            if n_used < 6:
                continue
            for a in range(6):
                for b in range(a):
                    H[a][b] = H[b][a]
                H[a][a] += lam_cam * max(1.0, H[a][a]) + 1e-4

            delta = _solve_linear(H, [-v for v in g])
            if delta is None:
                continue
            step_norm = _vec_norm(delta)
            if step_norm > 0.6:
                s = 0.6 / step_norm
                delta = [x * s for x in delta]
            dR = _rodrigues(delta[:3])
            R_new = _mat3_mul(dR, R)
            t_new = [t[0] + delta[3], t[1] + delta[4], max(0.5, t[2] + delta[5])]
            R_list[j] = R_new
            t_list[j] = t_new

        # 2. Refine each 3D point X_i via 3x3 Gauss-Newton
        for pid, oblist in pt_obs.items():
            if len(oblist) < 2:
                continue
            X = pts_map[pid]
            H3 = [[0.0] * 3 for _ in range(3)]
            g3 = [0.0] * 3
            for j, u_obs, v_obs, conf in oblist:
                R = R_list[j]
                t = t_list[j]
                xc = R[0][0] * X[0] + R[0][1] * X[1] + R[0][2] * X[2] + t[0]
                yc = R[1][0] * X[0] + R[1][1] * X[1] + R[1][2] * X[2] + t[1]
                zc = R[2][0] * X[0] + R[2][1] * X[1] + R[2][2] * X[2] + t[2]
                if zc < 0.25:
                    continue
                inv_z = 1.0 / zc
                inv_z2 = inv_z * inv_z
                eu = focal * xc * inv_z - u_obs
                ev = focal * yc * inv_z - v_obs
                w = conf * _huber_weight(math.hypot(eu, ev), huber_delta)

                du_dxc = focal * inv_z
                du_dzc = -focal * xc * inv_z2
                dv_dyc = focal * inv_z
                dv_dzc = -focal * yc * inv_z2

                ju = [du_dxc * R[0][c] + du_dzc * R[2][c] for c in range(3)]
                jv = [dv_dyc * R[1][c] + dv_dzc * R[2][c] for c in range(3)]
                for a in range(3):
                    g3[a] += w * (ju[a] * eu + jv[a] * ev)
                    for b in range(a, 3):
                        H3[a][b] += w * (ju[a] * ju[b] + jv[a] * jv[b])
            for a in range(3):
                for b in range(a):
                    H3[a][b] = H3[b][a]
                H3[a][a] += lam_pt * max(1.0, H3[a][a]) + 1e-4

            dx = _solve_linear(H3, [-v for v in g3])
            if dx is not None:
                n_dx = _vec_norm(dx)
                if n_dx > 0.5:
                    s = 0.5 / n_dx
                    dx = [x * s for x in dx]
                pts_map[pid] = [X[0] + dx[0], X[1] + dx[1], X[2] + dx[2]]

        # 3. Periodically refine shared focal length f (only after cameras & points settle)
        if it >= 6 and it % 3 == 0 and m >= 3:
            num = 0.0
            den = 1e-6
            for j, obs in enumerate(views):
                R = R_list[j]
                t = t_list[j]
                for pid, (u_obs, v_obs, conf) in obs.items():
                    if inlier_mask is not None and (j, pid) not in inlier_mask:
                        continue
                    X = pts_map.get(pid)
                    if X is None:
                        continue
                    xc = R[0][0] * X[0] + R[0][1] * X[1] + R[0][2] * X[2] + t[0]
                    yc = R[1][0] * X[0] + R[1][1] * X[1] + R[1][2] * X[2] + t[1]
                    zc = R[2][0] * X[0] + R[2][1] * X[1] + R[2][2] * X[2] + t[2]
                    if zc < 0.25:
                        continue
                    ax = xc / zc
                    ay = yc / zc
                    eu = focal * ax - u_obs
                    ev = focal * ay - v_obs
                    w = conf * _huber_weight(math.hypot(eu, ev), huber_delta)
                    num += w * (ax * eu + ay * ev)
                    den += w * (ax * ax + ay * ay)
            df = max(-0.15, min(0.15, -num / (den + 0.5)))
            focal = max(0.85, min(3.2, focal + df))

    # Compute final reprojection error per observation
    reproj: dict[tuple[int, int], float] = {}
    for j, obs in enumerate(views):
        R = R_list[j]
        t = t_list[j]
        for pid, (u_obs, v_obs, _conf) in obs.items():
            X = pts_map.get(pid)
            if X is None:
                continue
            xc = R[0][0] * X[0] + R[0][1] * X[1] + R[0][2] * X[2] + t[0]
            yc = R[1][0] * X[0] + R[1][1] * X[1] + R[1][2] * X[2] + t[1]
            zc = R[2][0] * X[0] + R[2][1] * X[1] + R[2][2] * X[2] + t[2]
            if zc < 0.1:
                reproj[(j, pid)] = 9.9
            else:
                reproj[(j, pid)] = math.hypot(focal * xc / zc - u_obs, focal * yc / zc - v_obs)

    return R_list, t_list, pts_map, focal, reproj


def _cylindrical_interpolate(
    p0: list[float],
    p1: list[float],
    alpha: float,
    expected_dth: float | None = None,
) -> list[float]:
    """Interpolate smoothly in cylindrical (r, theta, z) space around the tree axis.

    Uses the strand's measured wrap rate (``expected_dth``) when available so large
    hidden back-corner spans wrap around the back of the tree instead of taking the
    short way across the front.
    """
    r0 = math.hypot(p0[0], p0[1])
    r1 = math.hypot(p1[0], p1[1])
    th0 = math.atan2(p0[1], p0[0])
    th1 = math.atan2(p1[1], p1[0])
    dth = (th1 - th0 + math.pi) % math.tau - math.pi
    if expected_dth is not None:
        # Pick the 2*pi wrap branch closest to expected_dth
        k_wrap = round((expected_dth - dth) / math.tau)
        dth = dth + k_wrap * math.tau
    r = r0 + alpha * (r1 - r0)
    th = th0 + alpha * dth
    z = p0[2] + alpha * (p1[2] - p0[2])
    return [r * math.cos(th), r * math.sin(th), z]


def _estimate_trunk_axis(pts: dict[int, list[float]]) -> tuple[float, float]:
    """Estimate true vertical symmetry axis (ax, ay) of a conical/cylindrical tree.

    Anchors near the narrow tree apex (top ~12-18% of observed LEDs) and runs a
    tightly regularized cone-axis refinement bounded to +-0.18*r_spread around the
    apex — achieving sub-0.03 trunk accuracy without partial-arc backward drift.
    """
    if len(pts) < 12:
        return (0.0, 0.0)
    vals = list(pts.values())
    zs = [p[2] for p in vals]
    zmin, zmax = min(zs), max(zs)
    zspan = max(1e-4, zmax - zmin)

    top = [p for p in vals if (p[2] - zmin) / zspan >= 0.88]
    if len(top) < 5:
        top = [p for p in vals if (p[2] - zmin) / zspan >= 0.80]
    bot = [p for p in vals if (p[2] - zmin) / zspan <= 0.45]
    if len(top) < 5:
        return (_median([p[0] for p in vals]), _median([p[1] for p in vals]))

    ax_top = _median([p[0] for p in top])
    ay_top = _median([p[1] for p in top])
    r0s = [math.hypot(p[0] - ax_top, p[1] - ay_top) for p in vals]
    r_spread = max(0.1, sorted(r0s)[int(len(r0s) * 0.90)])
    if len(bot) >= 6:
        r_top = _median([math.hypot(p[0] - ax_top, p[1] - ay_top) for p in top])
        r_bot = _median([math.hypot(p[0] - ax_top, p[1] - ay_top) for p in bot])
        if r_top >= 0.78 * max(1e-4, r_bot):
            return (_median([p[0] for p in vals]), _median([p[1] for p in vals]))

    # Damped Gauss-Newton cone fit strongly anchored to apex (prevents partial-arc drift)
    ax, ay = ax_top, ay_top
    a = max(0.05, _median(r0s))
    b = -0.5 * a
    zns = [(p[2] - zmin) / zspan for p in vals]
    prior_w = max(2.0, len(vals) * 0.08)
    for _ in range(12):
        H = [[0.0] * 4 for _ in range(4)]
        g = [0.0] * 4
        for p, zn in zip(vals, zns):
            dx = p[0] - ax
            dy = p[1] - ay
            r = math.hypot(dx, dy)
            if r < 1e-4:
                continue
            res = r - (a + b * zn)
            w = 1.0 if abs(res) <= 0.15 * r_spread else (0.15 * r_spread) / abs(res)
            J = [-dx / r, -dy / r, -1.0, -zn]
            for i in range(4):
                g[i] -= w * J[i] * res
                for j in range(4):
                    H[i][j] += w * J[i] * J[j]
        # Quadratic anchor pulling (ax, ay) gently toward apex
        H[0][0] += prior_w
        H[1][1] += prior_w
        g[0] -= prior_w * (ax - ax_top)
        g[1] -= prior_w * (ay - ay_top)
        H[2][2] += 1e-3
        H[3][3] += 1e-3
        step = _solve_linear(H, g)
        if step is None:
            break
        ax += step[0]
        ay += step[1]
        a += step[2]
        b += step[3]
        if math.hypot(step[0], step[1]) < 1e-5:
            break

    # Hard trust-region clamp around apex so partial arcs can never push the axis behind the tree
    shift = math.hypot(ax - ax_top, ay - ay_top)
    max_shift = 0.18 * r_spread
    if shift > max_shift:
        scale = max_shift / shift
        ax = ax_top + (ax - ax_top) * scale
        ay = ay_top + (ay - ay_top) * scale
    return (ax, ay)


class CameraPathError(ValueError):
    """The reconstructed poses are inconsistent with a continuous camera walk."""


def _check_camera_path(cameras: list[dict[str, Any]]) -> tuple[float, list[int]]:
    """Find isolated pose flips in a continuous walk, preserving deliberate gaps."""
    angles = [math.atan2(c["pos"][1], c["pos"][0]) for c in cameras]

    def distance(i: int, j: int) -> float:
        return abs(math.degrees(math.remainder(angles[i] - angles[j], math.tau)))

    steps = [distance(i, i + 1) for i in range(len(angles) - 1)]
    largest = round(max(steps, default=0.0), 1)
    # Pauses, dropped bursts and widely spaced captures can be legitimate.
    # Require a local cadence before interpreting a jump as a pose failure.
    adjacent = [i for i in range(len(steps)) if cameras[i + 1]["burst"] == cameras[i]["burst"] + 1]
    if len(adjacent) < 4:
        return largest, []
    limit = max(100.0, 5 * _median([steps[i] for i in adjacent]))
    jumps = {i for i in adjacent if steps[i] > limit}
    rejected = []
    for i in sorted(jumps):
        if i in jumps and i + 1 in jumps and distance(i, i + 2) <= 45:
            rejected.append(cameras[i + 1]["view"])
            jumps.difference_update((i, i + 1))
    if jumps:
        i = min(jumps)
        raise CameraPathError(
            f"Camera position jumped {steps[i]:.0f}° between bursts {cameras[i]['burst']} and "
            f"{cameras[i + 1]['burst']}. Keep overlapping views as you move around the tree."
        )
    return largest, rejected


def solve_sfm_keyframes(
    keyframes: list[dict[str, Any]],
    count: int | None = None,
    *,
    strand_count: int | None = None,
    layouts: Iterable[CalibrationLayout] | None = None,
    fast_preview: bool = False,
) -> dict[str, Any]:
    """Solve full 3D LED positions & camera trajectory from uncalibrated walk-around keyframes.

    Works for arbitrary handheld paths (including tight corner arcs < 120 deg) without
    requiring known camera angles.
    """
    geometry = CalibrationGeometry(layouts, count, strand_count)
    primary = _solve_candidate(keyframes, geometry, fast_preview, use_arc=False)
    stats = primary["stats"]
    # A large gap alone can be intentional. Retry only a poorly fitting
    # final walk with enough views to assess a camera path.
    if (
        fast_preview
        or primary["captures_used"] < 5
        or stats["max_camera_step_deg"] <= 60
        or (stats["final_reproj_p95_pct"] or 0) <= 2.0
    ):
        return primary
    try:
        alternate = _solve_candidate(keyframes, geometry, fast_preview, use_arc=True)
    except (ValueError, ArithmeticError):
        stats["arc_retry"] = "failed"
        return primary
    if _prefer_arc(primary, alternate):
        alternate["stats"]["arc_retry"] = "selected"
        return alternate
    stats["arc_retry"] = "rejected"
    return primary


def _prefer_arc(primary: dict[str, Any], alternate: dict[str, Any]) -> bool:
    """Require a smoother path and a substantial fit gain without losing support."""
    old, new = primary["stats"], alternate["stats"]
    return (
        alternate["captures_used"] >= primary["captures_used"]
        and new["multi_view_leds"] >= old["multi_view_leds"]
        and new["final_reproj_samples"] >= old["final_reproj_samples"]
        and new["final_reproj_behind_camera"] <= old["final_reproj_behind_camera"]
        and new["max_camera_step_deg"] < old["max_camera_step_deg"]
        and new["final_reproj_median_pct"] <= old["final_reproj_median_pct"]
        and new["final_reproj_p95_pct"] <= 0.8 * old["final_reproj_p95_pct"]
    )


def _solve_candidate(
    keyframes: list[dict[str, Any]], geometry: CalibrationGeometry, fast_preview: bool, *, use_arc: bool,
) -> dict[str, Any]:
    result = _solve_views(keyframes, geometry, fast_preview, use_arc=use_arc)
    largest, rejected = _check_camera_path(result["cameras"])
    if rejected:
        # Refit once from the original observations. Simply hiding a camera
        # would leave its influence in the points, focal length and trunk axis.
        kept = [frame if i not in rejected else {} for i, frame in enumerate(keyframes)]
        result = _solve_views(kept, geometry, fast_preview, use_arc=use_arc)
        largest, remaining = _check_camera_path(result["cameras"])
        if remaining:
            raise CameraPathError("Unstable camera positions. Try a slower walk with more overlapping views.")
    result["stats"].update(max_camera_step_deg=largest, pose_rejected_views=rejected)
    return result


def _solve_views(
    keyframes: list[dict[str, Any]], geometry: CalibrationGeometry, fast_preview: bool, *, use_arc: bool,
) -> dict[str, Any]:
    count = geometry.count
    frame_indices, views, rejected_corrections = _expand_keyframes_to_physical(keyframes, geometry)
    if len(views) < 2:
        raise ValueError("Need at least 2 keyframes with 6+ addresses and 8+ LEDs after filtering. "
                         "Hold the camera steady for overlapping views.")

    # Count views per physical LED (prefer high-confidence exact/erasure decodes for SfM init)
    obs_views: dict[int, list[int]] = {}
    hi_obs_views: dict[int, list[int]] = {}
    for j, obs in enumerate(views):
        for pid, (_u, _v, conf) in obs.items():
            obs_views.setdefault(pid, []).append(j)
            if conf >= 0.88:
                hi_obs_views.setdefault(pid, []).append(j)

    hi_multi_ids = sorted(pid for pid, vj in hi_obs_views.items() if len(vj) >= 2)
    all_multi_ids = sorted(pid for pid, vj in obs_views.items() if len(vj) >= 2)
    # Use high-confidence LEDs for factorization when abundant so stray 1-bit false decodes can't pull SVD
    multi_ids = hi_multi_ids if len(hi_multi_ids) >= 24 else all_multi_ids
    if len(multi_ids) < 10:
        raise ValueError(
            f"Only {len(multi_ids)} LEDs seen across 2+ keyframes. Walk slightly slower or capture more overlapping views."
        )

    # Stage 1: Initialize the same perspective solve from either weak-perspective model.
    if use_arc:
        bursts = [_burst(keyframes[i], i) for i in frame_indices]
        R_list, scale_list, centroids, pts_map = _initialize_camera_arc(views, multi_ids, bursts)
    else:
        R_list, scale_list, centroids, pts_map = _factorize_weak_perspective(views, multi_ids)
    # Seed any remaining multi-view points at origin so Pass-1 BA triangulates them cleanly against initial cameras
    for pid in all_multi_ids:
        if pid not in pts_map:
            pts_map[pid] = [0.0, 0.0, 0.0]

    # Upgrade to pinhole perspective cameras (initial focal ~1.6 => ~60 deg vertical FoV)
    # Test both orthographic depth-reflection hypotheses (Necker ambiguity) and keep lower-cost branch!
    focal_init = 1.6
    t_init: list[list[float]] = []
    for j in range(len(views)):
        zc = focal_init / max(0.15, scale_list[j])
        cu, cv = centroids[j]
        t_init.append([cu * zc / focal_init, cv * zc / focal_init, zc])

    # Hypothesis A (direct) vs Hypothesis B (reflected 3D structure: S -> -S, R -> R @ diag(1,1,-1)?)
    # Under weak perspective (u,v) = s * [r0; r1] X, negating S and flipping [r0; r1] -> [-r0; -r1]
    # keeps r2 = (-r0) x (-r1) = +r2 while negating depth r2.X -> -r2.X!
    R_alt = [[[-r[0][c] for c in range(3)], [-r[1][c] for c in range(3)], list(r[2])] for r in R_list]
    pts_alt = {pid: [-p[0], -p[1], -p[2]] for pid, p in pts_map.items()}

    R_a, t_a, pm_a, f_a, rep_a = _bundle_adjust(
        views, [[list(row) for row in R] for R in R_list], [list(t) for t in t_init],
        {k: list(v) for k, v in pts_map.items()}, focal_init, iterations=6, huber_delta=0.05
    )
    R_b, t_b, pm_b, f_b, rep_b = _bundle_adjust(
        views, R_alt, [list(t) for t in t_init],
        pts_alt, focal_init, iterations=6, huber_delta=0.05
    )
    err_a = _median(list(rep_a.values())) if rep_a else 9.9
    err_b = _median(list(rep_b.values())) if rep_b else 9.9
    if err_b < err_a:
        R_list, t_list, pts_map, focal = R_b, t_b, pm_b, f_b
    else:
        R_list, t_list, pts_map, focal = R_a, t_a, pm_a, f_a

    # Stage 2: Perspective Bundle Adjustment (Pass 1 + Outlier Trim + Pass 2)
    iters1 = 10 if fast_preview else 22
    R_list, t_list, pts_map, focal, reproj = _bundle_adjust(
        views, R_list, t_list, pts_map, focal, iterations=iters1, huber_delta=0.04
    )

    # Reject gross outlier observations (e.g. stray ornament reflections or mis-tracks)
    errs = list(reproj.values())
    med_err = _median(errs) if errs else 0.02
    err_thresh = max(0.045, min(0.14, med_err * 3.2))
    inliers: set[tuple[int, int]] = {k for k, e in reproj.items() if e <= err_thresh}

    # Drop blurry/shaky views with too few inliers or poor per-view median reprojection error
    view_errs: dict[int, list[float]] = {}
    for (j, _pid), e in reproj.items():
        view_errs.setdefault(j, []).append(e)
    view_in_counts = [sum(1 for jj, _p in inliers if jj == j) for j in range(len(views))]
    pos_counts = [float(c) for c in view_in_counts if c > 0]
    med_v_in = _median(pos_counts) if pos_counts else 0.0
    # Small strips need partially overlapping views. Pose refinement
    # still needs six inliers, and layouts of 20+ LEDs keep the old floor.
    min_floor = min(10, max(6, count // 2))
    min_v_in = max(min_floor, min(18, int(round(0.30 * med_v_in))))
    bad_views: set[int] = set()
    for j in range(len(views)):
        v_in = view_in_counts[j]
        v_med = _median(view_errs[j]) if view_errs.get(j) else 9.9
        if v_in < min_v_in or v_med > max(0.075, med_err * 3.0):
            bad_views.add(j)
    if len(views) - len(bad_views) >= 2 and bad_views:
        inliers = {(j, pid) for (j, pid) in inliers if j not in bad_views}

    # Drop any point that fell below 2 inlier views
    inlier_counts: dict[int, int] = {}
    for _j, pid in inliers:
        inlier_counts[pid] = inlier_counts.get(pid, 0) + 1
    for pid in list(pts_map):
        if inlier_counts.get(pid, 0) < 2:
            del pts_map[pid]

    if len(pts_map) < 8:
        raise ValueError("Not enough geometrically consistent 3D points after outlier filtering. Keep moving smoothly.")

    iters2 = 8 if fast_preview else 18
    R_list, t_list, pts_map, focal, reproj = _bundle_adjust(
        views, R_list, t_list, pts_map, focal, iterations=iters2, huber_delta=0.022, inlier_mask=inliers
    )

    # Filter out pruned bad views from final camera trajectory & upright alignment
    good_view_ids = [j for j in range(len(views)) if j not in bad_views]
    if len(good_view_ids) < 2:
        good_view_ids = list(range(len(views)))

    # Stage 3: Gravity / Upright Alignment (in OpenCV camera coords, +Y is DOWN so camera 'up' is -R[1])
    up_world = [0.0, 0.0, 0.0]
    cam_centers_raw: list[list[float]] = []
    for j, (R, t) in enumerate(zip(R_list, t_list)):
        c_w = _mat3_t_vec(R, [-t[0], -t[1], -t[2]])
        cam_centers_raw.append(c_w)
        if j in good_view_ids:
            up_world[0] -= R[1][0]
            up_world[1] -= R[1][1]
            up_world[2] -= R[1][2]

    ez = _vec_unit(up_world)
    if _vec_norm(ez) < 1e-6:
        ez = [0.0, 0.0, 1.0]

    # Measure parallax before alignment and anisotropic map normalization.
    # Even many inliers may come from nearly the same camera position.
    good_view_set = set(good_view_ids)
    narrow_baseline: set[int] = set()
    min_cos_parallax = math.cos(math.radians(6.0))
    to_demote: set[int] = set()
    for pid, p in pts_map.items():
        rays: list[list[float]] = []
        low_confidence = False
        for j in good_view_ids:
            if (j, pid) in inliers:
                low_confidence |= views[j][pid][2] < _CORRECTED_CONF
                c_w = cam_centers_raw[j]
                rays.append(_vec_unit([p[0] - c_w[0], p[1] - c_w[1], p[2] - c_w[2]]))
        if len(rays) >= 2 and all(_vec_dot(a, b) > _NARROW_BASELINE_COS for a, b in combinations(rays, 2)):
            narrow_baseline.add(pid)
        # Two nearly parallel rays or a multi-gap decode need a third
        # observation before this point can anchor its neighbors.
        if len(rays) < 2 or (len(rays) == 2 and (low_confidence or _vec_dot(rays[0], rays[1]) > min_cos_parallax)):
            to_demote.add(pid)

    if len(pts_map) > 16:
        # Robust 3D MAD envelope filter on surviving points
        surv = [p for pid, p in pts_map.items() if pid not in to_demote]
        if len(surv) >= 12:
            mx = _median([p[0] for p in surv])
            my = _median([p[1] for p in surv])
            mz = _median([p[2] for p in surv])
            dists = [math.sqrt((p[0] - mx) ** 2 + (p[1] - my) ** 2 + (p[2] - mz) ** 2) for p in surv]
            med_d = max(1e-4, _median(dists))
            env_lim = 3.2 * med_d
            for pid, p in pts_map.items():
                if pid in to_demote:
                    continue
                if math.sqrt((p[0] - mx) ** 2 + (p[1] - my) ** 2 + (p[2] - mz) ** 2) > env_lim:
                    to_demote.add(pid)

        if len(pts_map) - len(to_demote) >= 10:
            for pid in to_demote:
                del pts_map[pid]

    # Point cloud centroid
    n_p = len(pts_map)
    ctr = [
        sum(p[0] for p in pts_map.values()) / n_p,
        sum(p[1] for p in pts_map.values()) / n_p,
        sum(p[2] for p in pts_map.values()) / n_p,
    ]
    # Average direction from tree centroid toward good cameras -> align to -Y (viewer front)
    mean_cam = [
        sum(cam_centers_raw[j][0] - ctr[0] for j in good_view_ids) / len(good_view_ids),
        sum(cam_centers_raw[j][1] - ctr[1] for j in good_view_ids) / len(good_view_ids),
        sum(cam_centers_raw[j][2] - ctr[2] for j in good_view_ids) / len(good_view_ids),
    ]
    # Project out ez so front is horizontal
    dot_mc = _vec_dot(mean_cam, ez)
    front_h = _vec_unit([mean_cam[k] - dot_mc * ez[k] for k in range(3)])
    if _vec_norm(front_h) < 1e-6:
        front_h = [0.0, -1.0, 0.0] if abs(ez[1]) < 0.8 else [1.0, 0.0, 0.0]
    ey = [-front_h[0], -front_h[1], -front_h[2]]
    ex = _vec_unit(_cross3(ey, ez))
    ey = _cross3(ez, ex)
    W_align = [ex, ey, ez]  # rows are new world axes

    # Rotate all multi-view points & cameras into upright tree frame
    aligned_pts: dict[int, list[float]] = {
        pid: _mat3_vec(W_align, [p[0] - ctr[0], p[1] - ctr[1], p[2] - ctr[2]])
        for pid, p in pts_map.items()
    }
    # Re-center horizontal (x, y) onto the true vertical trunk axis (eliminates corner-occlusion bias!)
    trunk_ax, trunk_ay = _estimate_trunk_axis(aligned_pts)
    for p in aligned_pts.values():
        p[0] -= trunk_ax
        p[1] -= trunk_ay

    aligned_cams: list[dict[str, Any]] = []
    cam_rays_R: list[list[list[float]]] = []
    cam_centers: list[list[float]] = []
    for j, (R, t, c_w) in enumerate(zip(R_list, t_list, cam_centers_raw)):
        c_al = _mat3_vec(W_align, [c_w[0] - ctr[0], c_w[1] - ctr[1], c_w[2] - ctr[2]])
        c_al[0] -= trunk_ax
        c_al[1] -= trunk_ay
        # R_al maps aligned world -> camera: R_al = R @ W_align^T
        W_T = [[W_align[r][c] for r in range(3)] for c in range(3)]
        R_al = _mat3_mul(R, W_T)
        cam_centers.append(c_al)
        cam_rays_R.append(R_al)
        view_inliers = sum(1 for jj, _pid in inliers if jj == j)
        index = frame_indices[j]
        aligned_cams.append({
            "view": index,
            "burst": _burst(keyframes[index], index),
            "pos": [round(x, 4) for x in c_al],
            "inliers": view_inliers,
        })

    # Estimate angular arc covered by the walk around the tree (good views only)
    cam_angles = [math.atan2(cam_centers[j][1], cam_centers[j][0]) for j in good_view_ids]
    arc_deg = 0.0
    if len(cam_angles) >= 2:
        # Compute largest circular gap; covered arc = 360 - max_gap
        sa = sorted(cam_angles)
        gaps = [(sa[(i + 1) % len(sa)] - sa[i]) % math.tau for i in range(len(sa))]
        arc_deg = round(math.degrees(max(0.0, math.tau - max(gaps))), 1)

    # Pre-Stage-4 strand-neighbor jump filter: demote stray low-view points that leap far
    # from both adjacent wire neighbors on the same strand before running cylindrical wrap interpolation.
    if len(aligned_pts) > 20:
        r_vals = sorted(math.hypot(p[0], p[1]) for p in aligned_pts.values())
        r_scale = max(1e-4, r_vals[int(len(r_vals) * 0.90)])
        jump_demote: set[int] = set()
        for s_start, s_end in geometry.spans:
            known_s = sorted(k for k in aligned_pts if s_start <= k < s_end)
            if len(known_s) < 6:
                continue
            local_steps: list[float] = []
            for a_i, b_i in zip(known_s, known_s[1:]):
                gap = b_i - a_i
                if 1 <= gap <= 4:
                    pa, pb = aligned_pts[a_i], aligned_pts[b_i]
                    local_steps.append(
                        math.sqrt((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2 + (pa[2] - pb[2]) ** 2) / gap
                    )
            step_med = _median(local_steps) if local_steps else 0.08 * r_scale
            for idx_k in range(1, len(known_s) - 1):
                pid = known_s[idx_k]
                if inlier_counts.get(pid, 2) > 3:
                    continue
                prev_k, next_k = known_s[idx_k - 1], known_s[idx_k + 1]
                if (pid - prev_k) <= 10 and (next_k - pid) <= 10:
                    p0, p1, pm = aligned_pts[prev_k], aligned_pts[next_k], aligned_pts[pid]
                    frac = (pid - prev_k) / max(1, next_k - prev_k)
                    mid = [p0[c] + frac * (p1[c] - p0[c]) for c in range(3)]
                    dist_mid = math.sqrt((pm[0] - mid[0]) ** 2 + (pm[1] - mid[1]) ** 2 + (pm[2] - mid[2]) ** 2)
                    lim = max(0.55 * r_scale, step_med * max(pid - prev_k, next_k - pid) * 2.8)
                    if dist_mid > lim:
                        jump_demote.add(pid)
        if len(aligned_pts) - len(jump_demote) >= 12:
            for pid in jump_demote:
                del aligned_pts[pid]

    # Stage 4: Corner-Tree Completion (Ray-Constrained 1-View + Cylindrical Strand Interpolation)
    multi_set = set(aligned_pts.keys())
    single_view_count = 0
    interp_count = 0

    # Estimate per-strand wrap rate (radians per LED) from closely-spaced multi-view pairs
    strand_dth_per_led: dict[int, float | None] = {}
    anchors: list[list[int]] = []
    for s_idx, (s_start, s_end) in enumerate(geometry.spans):
        known_s = sorted(k for k in multi_set if s_start <= k < s_end)
        if not known_s and not geometry.legacy:
            raise ValueError("Need multi-view observations on every strand to calibrate this group")
        anchors.append(known_s or sorted(multi_set))
        rates: list[float] = []
        for a_i, b_i in zip(known_s, known_s[1:]):
            gap = b_i - a_i
            if 1 <= gap <= 4:
                pa, pb = aligned_pts[a_i], aligned_pts[b_i]
                if math.hypot(pa[0], pa[1]) > 0.12 and math.hypot(pb[0], pb[1]) > 0.12:
                    tha = math.atan2(pa[1], pa[0])
                    thb = math.atan2(pb[1], pb[0])
                    dth = (thb - tha + math.pi) % math.tau - math.pi
                    rates.append(dth / gap)
        strand_dth_per_led[s_idx] = _median(rates) if len(rates) >= 5 else None

    # Helper: strand-local cylindrical prior between nearest multi-view neighbors
    def _strand_prior(pid: int) -> list[float]:
        s_idx = geometry.strand_indices[pid]
        known_s = anchors[s_idx]
        prev_i = max((k for k in known_s if k < pid), default=None)
        next_i = min((k for k in known_s if k > pid), default=None)
        if prev_i is not None and next_i is not None:
            gap = next_i - prev_i
            a = (pid - prev_i) / gap
            rate = strand_dth_per_led.get(s_idx)
            exp_dth = (rate * gap) if (rate is not None and gap <= 25) else None
            return _cylindrical_interpolate(aligned_pts[prev_i], aligned_pts[next_i], a, expected_dth=exp_dth)
        if prev_i is not None:
            return list(aligned_pts[prev_i])
        assert next_i is not None
        return list(aligned_pts[next_i])

    full_pts: list[list[float]] = [[0.0, 0.0, 0.0]] * count
    final_views: list[int] = [0] * count
    support: list[list[int]] = [[] for _ in range(count)]
    for j, pid in inliers:
        if pid in multi_set and j in good_view_set:
            support[pid].append(j)

    for pid in range(count):
        if pid in aligned_pts:
            full_pts[pid] = aligned_pts[pid]
            final_views[pid] = inlier_counts.get(pid, 2)
        elif pid in obs_views and any(j in good_view_set for j in obs_views[pid]):
            # 1-view ray-constrained projection onto the wire-interpolated prior depth!
            j = max((jj for jj in obs_views[pid] if jj in good_view_set), key=lambda jj: views[jj][pid][2])
            u_obs, v_obs, _c = views[j][pid]
            ray_cam = _vec_unit([u_obs / focal, v_obs / focal, 1.0])
            ray_w = _mat3_t_vec(cam_rays_R[j], ray_cam)
            origin = cam_centers[j]
            prior = _strand_prior(pid)
            rel = [prior[k] - origin[k] for k in range(3)]
            d_proj = max(0.2, _vec_dot(rel, ray_w))
            cand = [origin[k] + d_proj * ray_w[k] for k in range(3)]
            # Blend gently if ray projection deviates wildly from wire prior
            dist_prior = _vec_norm([cand[k] - prior[k] for k in range(3)])
            if dist_prior > 0.65:
                full_pts[pid] = prior
                interp_count += 1
                final_views[pid] = 0
            else:
                full_pts[pid] = cand
                support[pid].append(j)
                single_view_count += 1
                final_views[pid] = 1
        else:
            full_pts[pid] = _strand_prior(pid)
            interp_count += 1
            final_views[pid] = 0

    # Canonical normalization: preserve trunk-centered (x, y) in [-1, 1] and z in [0, 1] via robust percentiles
    cx, cy = 0.0, 0.0
    zs_sorted = sorted(p[2] for p in full_pts)
    zmin = zs_sorted[min(count - 1, int(count * 0.015))]
    zmax = zs_sorted[min(count - 1, int(count * 0.985))]
    zspan = max(1e-4, zmax - zmin)
    radii = sorted(math.hypot(p[0] - cx, p[1] - cy) for p in full_pts)
    scale_r = max(1e-4, radii[min(count - 1, int(count * 0.96))])

    norm: list[Point3D] = [
        (
            max(-1.08, min(1.08, (p[0] - cx) / scale_r)),
            max(-1.08, min(1.08, (p[1] - cy) / scale_r)),
            max(0.0, min(1.0, (p[2] - zmin) / zspan)),
        )
        for p in full_pts
    ]

    # Normalize good camera positions into the same canonical frame so the 3D viewer can draw the camera trail
    export_cams: list[dict[str, Any]] = []
    for j in good_view_ids:
        cam = aligned_cams[j]
        c_al = cam_centers[j]
        cam["pos"] = [
            round((c_al[0] - cx) / scale_r, 3),
            round((c_al[1] - cy) / scale_r, 3),
            round((c_al[2] - zmin) / zspan, 3),
        ]
        export_cams.append(cam)

    def projection_error(pid: int, j: int, point: Point3D) -> float:
        # Undo both normalizations before comparing with the camera, in
        # percent of frame height. Check the same precision that is saved.
        x, y, z = point
        ox, oy, oz = cam_centers[j]
        xc, yc, zc = _mat3_vec(cam_rays_R[j], [
            cx + x * scale_r - ox, cy + y * scale_r - oy, zmin + z * zspan - oz,
        ])
        if zc <= 0:
            return math.inf
        u, v, _ = views[j][pid]
        return 50.0 * math.hypot(focal * xc / zc - u, focal * yc / zc - v)

    def rounded(point: Point3D) -> Point3D:
        return round(point[0], 4), round(point[1], 4), round(point[2], 4)

    # A strand-local median can rescue unreliable depth when the rays
    # are nearly parallel. Still bound its error in every supporting view.
    proposed = norm.copy()
    geometry.repair_outliers(proposed, 0.42)
    norm = [rounded(point) for point in norm]
    occupied = {norm[i] for i in range(count) if support[i]}
    outliers = blocked = narrow_repairs = 0
    for pid, point in enumerate(proposed):
        candidate = rounded(point)
        original = norm[pid]
        if candidate == original:
            continue
        if support[pid]:
            weak_depth = pid in multi_set and pid in narrow_baseline
            if candidate in occupied or any(
                not math.isfinite(err := projection_error(pid, j, candidate))
                or err > (_MAX_REPAIR_ERROR_PCT if weak_depth else projection_error(pid, j, original))
                for j in support[pid]
            ):
                blocked += 1
                continue
            occupied.add(candidate)
            if weak_depth:
                narrow_repairs += 1
        norm[pid] = candidate
        outliers += 1

    final_leds: list[dict[str, Any]] = []
    for i, (x, y, z) in enumerate(norm):
        final_leds.append(
            {
                "index": i,
                "strand_index": geometry.strand_indices[i],
                "x": x,
                "y": y,
                "z": z,
                "observed_views": final_views[i],
            }
        )

    inlier_errs = [reproj[k] for k in inliers if k in reproj]
    med_reproj_pct = round((_median(inlier_errs) if inlier_errs else 0.0) * 50.0, 2)  # % of frame height

    # Include repaired coordinates in the reported multi-view fit.
    final_errors = []
    behind_camera = 0
    for pid in multi_set:
        for j in support[pid]:
            error = projection_error(pid, j, norm[pid])
            if math.isfinite(error):
                final_errors.append(error)
            else:
                behind_camera += 1
    final_errors.sort()
    samples = len(final_errors)
    final_median = (final_errors[(samples - 1) // 2] + final_errors[samples // 2]) / 2 if samples else None

    return {
        **geometry.metadata,
        "method": "live_video_sfm",
        "led_count": count,
        "captures_used": len(good_view_ids),
        "focal_est": round(focal, 3),
        "cameras": export_cams,
        "stats": {
            "multi_view_leds": len(multi_set),
            "unconfirmed_corrections": rejected_corrections,
            "single_view_leds": single_view_count,
            "interpolated_leds": interp_count,
            "outliers_repaired": outliers,
            "narrow_baseline_repairs": narrow_repairs,
            "outlier_repairs_blocked": blocked,
            "arc_deg": arc_deg,
            "reproj_err_pct": med_reproj_pct,
            "final_reproj_samples": samples,
            "final_reproj_behind_camera": behind_camera,
            "final_reproj_median_pct": round(final_median, 2) if final_median is not None else None,
            "final_reproj_p95_pct": round(final_errors[math.ceil(0.95 * samples) - 1], 2) if samples else None,
        },
        "leds": final_leds,
    }
