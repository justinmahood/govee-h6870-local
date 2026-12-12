"""Offline catalog of all 161 H6870 built-in scenes + live type=5 palette/speed synthesis."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from .lan import RGB, build_ble_frame

CATALOG_PATH = Path(__file__).with_name("scenes_h6870_raw.json")

FIRST_CAPACITY = 15
NEXT_CAPACITY = 17
SCENE_HEADERS = {1: 0x01, 2: 0x02, 3: 0x07, 4: 0x04, 5: 0x58, 6: 0x0A}
DIY_HEADERS = {0x00: [0x04], 0x41: [0x58, 0x5A]}

# Curated palettes usable for both live type=5 onboard synthesis and 2D/3D streams
PALETTES: dict[str, list[RGB]] = {
    "Default": [],
    "Christmas Classic": [(255, 16, 10), (10, 220, 35), (255, 175, 25), (255, 235, 190)],
    "Candy Cane": [(255, 10, 10), (255, 235, 210)],
    "Warm Starlight": [(255, 165, 35), (255, 210, 90), (255, 120, 20), (255, 240, 185)],
    "Winter Ice": [(80, 180, 255), (20, 90, 255), (225, 245, 255), (140, 80, 255)],
    "Aurora": [(0, 255, 120), (0, 190, 255), (120, 50, 255), (255, 40, 180)],
    "Cyberpunk": [(255, 0, 140), (0, 220, 255), (130, 0, 255), (255, 210, 0)],
    "Cozy Fireplace": [(255, 35, 0), (255, 110, 0), (255, 185, 30), (180, 15, 0)],
}

# Curated defaults for clients that show a subset of the catalog.
FAVORITE_SCENE_NAMES = [
    "Classic Christmas",
    "Christmas",
    "Christmas B",
    "Christmas Stripe B",
    "Christmas Bell B",
    "Christmas Gift B",
    "Christmas Night B",
    "Aurora B",
    "Rainbow B",
    "Snowflake",
    "Candlelight",
    "Twinkle",
    "Star",
    "Shiny",
]


class SceneCatalog:
    def __init__(self, path: Path = CATALOG_PATH) -> None:
        self.scenes: list[dict[str, Any]] = []
        self.by_label: dict[str, dict[str, Any]] = {}
        self.by_name_lower: dict[str, dict[str, Any]] = {}
        self.by_code: dict[int, dict[str, Any]] = {}
        self._load(path)

    def _load(self, path: Path) -> None:
        if not path.is_file():
            return
        raw = json.loads(path.read_text(encoding="utf-8"))
        for cat in raw.get("data", {}).get("categories", []):
            cat_name = cat.get("categoryName", "")
            for sc in cat.get("scenes", []):
                eff = (sc.get("lightEffects") or [{}])[0]
                code = eff.get("sceneCode")
                if code is None:
                    code = sc.get("sceneCode")
                if code is None:
                    continue
                name = sc.get("sceneName", str(code))
                label = f"{cat_name}: {name}" if cat_name else name
                if label in self.by_label:
                    label = f"{label} ({code})"
                entry = {
                    "label": label,
                    "category": cat_name,
                    "name": name,
                    "code": int(code),
                    "type": int(eff.get("sceneType") or 0),
                    "cmd_version": int(eff.get("cmdVersion") or 0),
                    "param": eff.get("scenceParam") or "",
                    "sup_speed": bool((eff.get("speedInfo") or {}).get("supSpeed")),
                    "customizable": int(eff.get("sceneType") or 0) == 5,
                }
                self.scenes.append(entry)
                self.by_label[label] = entry
                self.by_name_lower.setdefault(name.lower(), entry)
                self.by_code[int(code)] = entry

    def find(self, query: str | int) -> dict[str, Any] | None:
        if isinstance(query, int):
            return self.by_code.get(query)
        q = str(query).strip()
        if q.startswith("Scene: "):
            q = q[7:].strip()
        if q in self.by_label:
            return self.by_label[q]
        if q.isdigit():
            return self.by_code.get(int(q))
        ql = q.lower()
        if ql in self.by_name_lower:
            return self.by_name_lower[ql]
        for s in self.scenes:
            if ql == s["label"].lower():
                return s
        for s in self.scenes:
            if ql in s["name"].lower() or ql in s["label"].lower():
                return s
        return None

    def favorite_labels(self) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for name in FAVORITE_SCENE_NAMES:
            s = self.by_name_lower.get(name.lower())
            if s and s["label"] not in seen:
                out.append(s["label"])
                seen.add(s["label"])
        return out

    def all_labels(self) -> list[str]:
        return [s["label"] for s in self.scenes]

    def summary_list(self) -> list[dict[str, Any]]:
        return [
            {
                "label": s["label"],
                "category": s["category"],
                "name": s["name"],
                "code": s["code"],
                "type": s["type"],
                "customizable": s["customizable"],
            }
            for s in self.scenes
        ]


def _build_a3_frames(header: list[int], payload: bytes) -> list[bytes]:
    capacity = FIRST_CAPACITY - len(header)
    first = [0xA3, 0x00, 0x01, 0x00, *header, *payload[:capacity]]
    rest = payload[capacity:]
    chunks = [rest[i : i + NEXT_CAPACITY] for i in range(0, len(rest), NEXT_CAPACITY)]
    frames = [first]
    frames.extend([0xA3, idx, *chunk] for idx, chunk in enumerate(chunks[:-1], start=1))
    frames.append([0xA3, 0xFF, *(chunks[-1] if chunks else b"")])
    first[3] = len(frames)
    return [build_ble_frame(bytes(f)) for f in frames]


def _mutate_type5(payload: bytes, speed: int | None, colors: list[RGB] | None) -> bytes:
    """Replace speed and the trailing color-count/RGB palette, updating the u16 LE length."""
    buf = bytearray(payload)
    if speed is not None and len(buf) > 6:
        buf[6] = max(0, min(100, int(speed)))
    if colors:
        for n in range(1, 16):
            tail_len = 1 + 3 * n
            if len(buf) > tail_len + 4 and buf[-tail_len] == n:
                new_tail = bytearray([len(colors)])
                for r, g, b in colors:
                    new_tail.extend((r & 0xFF, g & 0xFF, b & 0xFF))
                buf = buf[:-tail_len] + new_tail
                new_len = len(buf) - 3
                buf[1] = new_len & 0xFF
                buf[2] = (new_len >> 8) & 0xFF
                break
    return bytes(buf)


def build_scene_frames(
    scene: dict[str, Any],
    speed: int | None = None,
    colors: list[RGB] | None = None,
    *,
    type5_mode: str = "strip-58",
    type2_header: int | None = None,
) -> list[bytes]:
    """Build 20-byte ptReal frames, with optional CLI framing overrides for types 2 and 5."""
    code = int(scene["code"])
    scene_type = int(scene.get("type", 0))
    payload = base64.b64decode(scene["param"]) if scene.get("param") else b""
    frames: list[bytes] = []
    if payload:
        if scene_type == 5:
            if speed is not None or colors:
                payload = _mutate_type5(payload, speed=speed, colors=colors)
            if type5_mode == "strip-58":
                frames = _build_a3_frames(DIY_HEADERS.get(payload[0], [0x58]), payload[1:])
            elif type5_mode == "keep-raw":
                frames = _build_a3_frames([], payload)
            elif type5_mode == "keep-58":
                frames = _build_a3_frames([0x58], payload)
            elif type5_mode == "strip-04":
                frames = _build_a3_frames([0x04], payload[1:])
            else:
                raise ValueError(f"Unknown type5_mode: {type5_mode}")
        elif scene_type == 2 and type2_header is not None:
            frames = _build_a3_frames([type2_header], payload)
        else:
            hdr = SCENE_HEADERS.get(scene_type)
            if hdr is not None:
                frames = _build_a3_frames([hdr], payload)
    frames.append(build_ble_frame(bytes([0x33, 0x05, 0x04, code & 0xFF, (code >> 8) & 0xFF])))
    return frames
