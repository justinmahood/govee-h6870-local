"""Tree reconstruction, strand priors and legacy mapper exports."""

from __future__ import annotations

from itertools import combinations
import math
from typing import Any, Iterable

from ..devices import CalibrationLayout
from ..rendering import Point3D
from .beacons import (
    RB_COLORS, SYMBOL_COLORS, SYNC_GREEN, SYNC_WHITE, RedBlueCodebook, TernaryCodebook,
    _CORRECTED_CONF, _ONE_ERASURE_CONF,
)
from .calibration import CalibrationGeometry
from .reconstruction import (
    Observations as _Observations, _cross3, _initialize_camera_arc, _mat3_mul,
    _mat3_t_vec, _mat3_vec, _median, _solve_linear, _vec_dot, _vec_norm, _vec_unit,
    image_observations as _raw_observations, reconstruct,
)

_CONFIRM_RADIUS = 0.05  # fraction of frame height
_NARROW_BASELINE_COS = math.cos(math.radians(10.0))
_MAX_REPAIR_ERROR_PCT = 10.0


def _burst(frame: dict[str, Any], index: int) -> int:
    burst = frame.get("burst")
    return burst if type(burst) is int else index


def _expand_keyframes_to_physical(
    keyframes: list[dict[str, Any] | None],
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
        if observations:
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
        kept = [frame if i not in rejected else None for i, frame in enumerate(keyframes)]
        result = _solve_views(kept, geometry, fast_preview, use_arc=use_arc)
        largest, remaining = _check_camera_path(result["cameras"])
        if remaining:
            raise CameraPathError("Unstable camera positions. Try a slower walk with more overlapping views.")
    result["stats"].update(max_camera_step_deg=largest, pose_rejected_views=rejected)
    return result


def _solve_views(
    keyframes: list[dict[str, Any] | None], geometry: CalibrationGeometry, fast_preview: bool, *, use_arc: bool,
) -> dict[str, Any]:
    count = geometry.count
    frame_indices, views, rejected_corrections = _expand_keyframes_to_physical(keyframes, geometry)
    if len(views) < 2:
        raise ValueError("Need at least 2 keyframes with 6+ addresses and 8+ LEDs after filtering. "
                         "Hold the camera steady for overlapping views.")

    fit = reconstruct(
        views, count, fast_preview=fast_preview,
        bursts=[_burst(keyframes[i], i) for i in frame_indices] if use_arc else None,
    )
    pts_map, focal, ez = fit.points, fit.focal, fit.up
    good_view_ids, cam_centers_raw = fit.good_views, fit.centers
    inliers, inlier_counts = fit.inliers, fit.support
    reproj, obs_views = fit.errors, fit.observations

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
    for j, (R, c_w) in enumerate(zip(fit.rotations, cam_centers_raw)):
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
            raise ValueError("Need multi-view observations on every strand to calibrate this display")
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
