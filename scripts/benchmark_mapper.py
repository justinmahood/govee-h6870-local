"""Compare decoder coverage and 3D placement on the same synthetic handheld scan."""

from __future__ import annotations

import argparse
import math
import random
from statistics import median

from govee_h6870.effects.mapper_sfm import RedBlueCodebook, solve_sfm_keyframes
from govee_h6870.effects.spatial import (
    LED_COUNT,
    RAZER_COUNT,
    compose_unified_points,
    generate_cone_spiral,
    razer_index_to_physical_250,
)


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    m = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) or 1.0
    return (v[0] / m, v[1] / m, v[2] / m)


def simulate_corner_walk_keyframes(
    gt_pts: list[tuple[float, float, float]],
    *,
    num_views: int = 9,
    arc_deg: float = 110.0,
    focal: float = 1.65,
    aspect: float = 4.0 / 3.0,
    noise_std: float = 0.0025,
    outlier_rate: float = 0.03,
    seed: int = 42,
) -> list[dict]:
    """Generate synthetic perspective walk-around keyframes of a corner tree with occlusion."""
    rng = random.Random(seed)
    count = len(gt_pts)
    strand_count = max(1, count // LED_COUNT)
    razer_per_strand = RAZER_COUNT
    keyframes: list[dict] = []

    for vi in range(num_views):
        frac = vi / max(1, num_views - 1)
        az = math.radians(-arc_deg / 2.0 + frac * arc_deg)
        rad = 2.6 + 0.14 * math.sin(vi * 1.1)
        cam_z = 0.52 + 0.10 * math.cos(vi * 0.9)
        C = (rad * math.cos(az), rad * math.sin(az), cam_z)
        target = (0.02 * math.sin(vi), -0.02 * math.cos(vi), 0.48)
        fwd = _norm((target[0] - C[0], target[1] - C[1], target[2] - C[2]))
        roll = math.radians(4.0 * math.sin(vi * 0.8))
        up_w = (math.sin(roll) * math.sin(az), -math.sin(roll) * math.cos(az), math.cos(roll))
        right = _norm(_cross(fwd, up_w))
        down = _norm(_cross(fwd, right))

        obs = []
        for s in range(strand_count):
            for k in range(razer_per_strand):
                phys_idx = s * LED_COUNT + razer_index_to_physical_250(k)[0]
                r_idx = s * razer_per_strand + k
                px, py, pz = gt_pts[phys_idx]

                # Back-side tree self-occlusion: hide LEDs facing away from camera
                dot_front = px * math.cos(az) + py * math.sin(az)
                if dot_front < -0.15:
                    continue
                if rng.random() < 0.10:
                    continue

                rel = (px - C[0], py - C[1], pz - C[2])
                xc = _dot(right, rel)
                yc = _dot(down, rel)
                zc = _dot(fwd, rel)
                if zc <= 0.2:
                    continue

                u = (focal * xc / zc) / aspect + rng.gauss(0.0, noise_std)
                v_down = (focal * yc / zc) + rng.gauss(0.0, noise_std)
                v = 0.5 * (1.0 - v_down)

                if rng.random() < outlier_rate:
                    u += rng.uniform(-0.35, 0.35)
                    v += rng.uniform(-0.25, 0.25)

                if -0.98 <= u <= 0.98 and 0.02 <= v <= 0.98:
                    obs.append({"index": r_idx, "u": u, "v": v, "conf": 1.0})
        keyframes.append({"burst": vi, "aspect": aspect, "points": obs})
    return keyframes


def placement_errors(truth: list[tuple[float, float, float]], leds: list[dict]) -> dict[str, list[float]]:
    """Remove arbitrary yaw using multi-view anchors. Score each raw address once."""
    indices = [
        s + razer_index_to_physical_250(i)[0]
        for s in range(0, len(truth), LED_COUNT)
        for i in range(RAZER_COUNT)
    ]
    xy = [complex(p["x"], p["y"]) for p in leds]
    target = [complex(x, y) for x, y, _ in truth]
    cross = sum(target[i] * xy[i].conjugate() for i in indices if leds[i]["observed_views"] >= 2)
    rotation = cross / abs(cross) if cross else 1
    errors: dict[str, list[float]] = {"all": [], "multi-view": [], "single-view": [], "interpolated": []}
    for i in indices:
        views = leds[i]["observed_views"]
        group = "multi-view" if views >= 2 else "single-view" if views else "interpolated"
        error = math.hypot(abs(rotation * xy[i] - target[i]), leds[i]["z"] - truth[i][2])
        errors[group].append(error)
        errors["all"].append(error)
    return errors


def _false_corrections(frames: list[dict], count: int, seed: int) -> list[list[dict]]:
    """Simulate tracks spuriously decoded as addresses missing from each view."""
    rng = random.Random(seed + 1000)
    injected = []
    for frame in frames:
        missing = sorted(set(range(2 * RAZER_COUNT)) - {p["index"] for p in frame["points"]})
        injected.append([
            {"index": index, "u": rng.uniform(-0.7, 0.7), "v": rng.uniform(0.2, 0.8), "conf": 0.8}
            for index in rng.sample(missing, min(count, len(missing)))
        ])
    return injected


def benchmark(seed: int, loss: float, flip: float, false_corrections: int = 0) -> None:
    cone = generate_cone_spiral(LED_COUNT)
    truth = compose_unified_points([cone, cone], arrangement="interleaved")
    frames = simulate_corner_walk_keyframes(truth, num_views=13, seed=seed)
    book = RedBlueCodebook(2 * RAZER_COUNT)
    rng = random.Random(seed + 1)
    flips = random.Random(seed + 2)

    # Reuse the same losses and misreads for both policies. Assume clear
    # contrast and a continuous track only across consecutive decodes.
    def observe(bit: int) -> int | None:
        if rng.random() < loss:
            return None
        return 1 - bit if flips.random() < flip else bit

    bursts = [
        [(p, [observe(b) for b in book.codewords[p["index"]]]) for p in frame["points"]]
        for frame in frames
    ]
    print(f"13 views, 110° arc, seed {seed}, {loss:.1%} missing slots, {flip:.1%} misreads")
    injected = _false_corrections(frames, false_corrections, seed)
    if false_corrections:
        print(f"Adding {sum(map(len, injected))} false one-bit corrections after decoding per policy")
    for policy, limit in (("Baseline (one gap)", 1), ("Two gaps, three on confirmed tracks", 3)):
        keyframes = []
        wrong = decoded = 0
        previous: dict[int, int] = {}
        for frame, burst, extra in zip(frames, bursts, injected):
            points = []
            current = {}
            for point, symbols in burst:
                gaps = symbols.count(None)
                result = book.decode(symbols) if gaps <= limit else None
                if result is None:
                    continue
                index, conf = result
                known = previous.get(point["index"])
                if gaps == 3 and known is None:
                    continue
                if gaps >= 2 and known is not None and known != index:
                    continue
                current[point["index"]] = index
                wrong += index != point["index"]
                decoded += 1
                points.append({**point, "index": index, "conf": conf})
            previous = current
            keyframes.append({**frame, "points": points + extra})
        print(f"\n{policy}  {decoded}/{sum(map(len, bursts))} decoded, {wrong} wrong IDs")
        try:
            result = solve_sfm_keyframes(keyframes, count=len(truth), strand_count=2)
        except ValueError as error:
            print(f"Reconstruction unavailable. {error}")
            continue
        stats = result["stats"]
        print(f"Unconfirmed one-bit corrections skipped {stats['unconfirmed_corrections']}, "
              f"narrow-baseline repairs {stats['narrow_baseline_repairs']}")
        print(f"Final multi-view fit (% of frame height): median {stats['final_reproj_median_pct']}, "
              f"p95 {stats['final_reproj_p95_pct']}")
        print("3D error (canonical units)    n    median      p95    >0.10")
        for label, values in placement_errors(truth, result["leds"]).items():
            if values:
                p95 = sorted(values)[math.ceil(0.95 * len(values)) - 1]
                print(f"{label:25} {len(values):4}    {median(values):6.4f}   {p95:6.4f}   "
                      f"{sum(v > 0.1 for v in values):5}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--loss", type=float, default=0.10, help="Independent probability of a missing slot")
    parser.add_argument("--flip", type=float, default=0.0, help="Probability of misreading a received color")
    parser.add_argument("--false-corrections", type=int, default=0,
                        help="Add up to this many spurious corrected IDs per view after decoding")
    args = parser.parse_args()
    if not (0 <= args.loss <= 1 and 0 <= args.flip <= 1):
        parser.error("--loss and --flip must be between 0 and 1")
    if args.false_corrections < 0:
        parser.error("--false-corrections must be nonnegative")
    benchmark(args.seed, args.loss, args.flip, args.false_corrections)
