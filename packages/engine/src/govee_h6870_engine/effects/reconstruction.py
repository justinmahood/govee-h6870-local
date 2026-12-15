"""Perspective reconstruction in camera units, independent of output geometry.

Each view maps a stable point index to centered image coordinates and confidence.
Two units span the image height, with positive Y down. No physical scale, device
bindings, missing lights or shape constraints are inferred here.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import median
from typing import Any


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


Observations = dict[int, tuple[float, float, float]]
_InitialGeometry = tuple[list[list[list[float]]], list[float], list[tuple[float, float]], dict[int, list[float]]]


def image_observations(frame: dict[str, Any], address_count: int) -> Observations:
    """Keep the best decode per address in centered coordinates (+v down)."""
    try:
        aspect = float(frame.get("aspect", 4.0 / 3.0))
    except (TypeError, ValueError, OverflowError):
        return {}
    points = frame.get("points")
    if not math.isfinite(aspect) or not isinstance(points, list):
        return {}
    aspect = max(0.4, min(3.0, aspect))
    observations: Observations = {}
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


def _initialize_camera_arc(views: list[Observations], multi_ids: list[int], bursts: list[int]) -> _InitialGeometry:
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


def _factorize_weak_perspective(views: list[Observations], multi_ids: list[int]) -> _InitialGeometry:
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



@dataclass(slots=True)
class Reconstruction:
    points: dict[int, list[float]]
    rotations: list[list[list[float]]]
    centers: list[list[float]]
    focal: float
    up: list[float]
    good_views: list[int]
    observations: dict[int, list[int]]
    errors: dict[tuple[int, int], float]
    inliers: set[tuple[int, int]]
    support: dict[int, int]


def reconstruct(
    views: list[Observations], count: int, *, bursts: list[int] | None = None,
    fast_preview: bool = False, minimum_points: int = 10,
) -> Reconstruction:
    """Estimate cameras and observed points. Optional burst numbers seed an arc."""
    if len(views) < 2 or minimum_points < 8 or (bursts is not None and len(bursts) != len(views)):
        raise ValueError("Reconstruction needs overlapping views of at least eight points")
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
    if len(multi_ids) < minimum_points:
        raise ValueError(
            f"Only {len(multi_ids)} LEDs seen across 2+ keyframes. Walk slightly slower or capture more overlapping views."
        )

    # Stage 1: Initialize the same perspective solve from either weak-perspective model.
    if bursts is not None:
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

    return Reconstruction(
        pts_map, R_list, cam_centers_raw, focal, ez, good_view_ids, obs_views,
        reproj, inliers, inlier_counts,
    )
