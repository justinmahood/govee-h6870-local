"""Address identification codes for camera-visible RGB outputs."""

from __future__ import annotations

from itertools import product
from typing import Any, Sequence

from ..rendering import RGB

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
