"""Music Assistant Sendspin visualizer@v1 + color@v1 bridge (aiosendspin 13.x).

Connects directly to Music Assistant's built-in Sendspin server (`ws://localhost:8927/sendspin`)
as a spec-compliant `Player (type visualizer)` client, receives clock-synchronized FFT spectrum
bins, loudness, beat/onset events, and live album-art color palettes, and feeds rendered 35 FPS
frames into `DeviceManager`.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import heapq
import logging
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any

from ..effects.audio import (
    MUSIC_VISUALIZERS,
    SPECTRUM_BINS,
    AudioState,
    MusicEffectEngine,
)
from ..engine.config import atomic_write_text
from ..protocol.lan import RGB

if TYPE_CHECKING:
    from ..engine.device_manager import DeviceManager

_LOGGER = logging.getLogger(__name__)

RENDER_FPS = 40

# Calibrated to Sendspin's dB-linear uint16 (-60..0 dB) features and 16-band log spectrum
# (43..9259 Hz), matching WLED's perceptual scaling and pink-noise compensation.
SENDSPIN_BASE_GAIN_DB = 6.0
SENDSPIN_LOUDNESS_OFFSET_DB = -4.0
SENDSPIN_SPECTRUM_OFFSET_DB = 3.0
SENDSPIN_NOISE_GATE = 0.02
SENDSPIN_PEAK_MIN_STRENGTH = 70  # uint8 (0..255) onset threshold
SENDSPIN_BAND_DIVISOR = 4.5
SENDSPIN_PINK_NOISE_DB: tuple[float, ...] = (
    4.61,
    4.66,
    4.76,
    5.01,
    4.51,
    3.86,
    3.81,
    4.24,
    5.06,
    4.19,
    5.11,
    6.28,
    7.85,
    10.50,
    16.69,
    19.60,
)


def decode_sendspin_dbu16(value: int, gain_db: float) -> float:
    """Convert Sendspin's dB-linear uint16 (-60..0 dB) to gain-boosted linear amplitude [0..1]."""
    if value <= 0:
        return 0.0
    norm = max(0.0, min(1.0, float(value) / 65535.0))
    db = norm * 60.0 - 60.0
    amp = 10.0 ** (db / 20.0)
    boosted = amp * (10.0 ** (gain_db / 20.0))
    return max(0.0, min(1.0, boosted))


def decode_sendspin_loudness(loudness: int, gain_db: float = SENDSPIN_BASE_GAIN_DB) -> float:
    """Decode Sendspin uint16 loudness to perceptual [0..1] energy with noise gate."""
    amp = decode_sendspin_dbu16(loudness, gain_db + SENDSPIN_LOUDNESS_OFFSET_DB)
    if amp < SENDSPIN_NOISE_GATE:
        return 0.0
    return min(1.0, amp**0.5)


def decode_sendspin_spectrum(bins: list[int], gain_db: float = SENDSPIN_BASE_GAIN_DB) -> list[float]:
    """Decode Sendspin 16-bin log spectrum uint16s with pink-noise EQ & sqrt curve -> [0..1]."""
    out = [0.0] * SPECTRUM_BINS
    for i, raw in enumerate(bins[:SPECTRUM_BINS]):
        band_gain = gain_db + SENDSPIN_SPECTRUM_OFFSET_DB + SENDSPIN_PINK_NOISE_DB[i]
        amp = decode_sendspin_dbu16(raw, band_gain)
        if amp >= SENDSPIN_NOISE_GATE:
            boost = 0.85 + (i / SENDSPIN_BAND_DIVISOR)
            out[i] = min(1.0, (amp**0.5) * boost)
    return out


def decode_sendspin_peak(peak_strength: int) -> float:
    """Decode Sendspin uint8 (0..255) onset peak strength to [0..1] flash intensity."""
    if peak_strength < SENDSPIN_PEAK_MIN_STRENGTH:
        return 0.0
    return min(1.0, max(0.0, float(peak_strength) / 220.0))


class SendspinVisualizerBridge:
    """Connects to Music Assistant's Sendspin server and feeds audio-reactive frames to H6870s."""

    def __init__(
        self,
        manager: DeviceManager,
        url: str,
        client_name: str,
        data_dir: Path,
        enabled: bool = True,
        latency_ms: int = 0,
    ) -> None:
        self.manager = manager
        self.url = url
        self.client_name = client_name
        self.data_dir = data_dir
        self.enabled = enabled
        self.latency_ms = latency_ms

        self.connected: bool = False
        self.paired: bool = False
        self.pairing_token: str = ""
        self.server_name: str = ""
        self.streaming: bool = False
        self.audio = AudioState()
        self._engines: dict[str, MusicEffectEngine] = {}

        self._task: asyncio.Task[None] | None = None
        self._release_pending = False
        self._render_task: asyncio.Task[None] | None = None
        self._stop = False
        self._client: Any = None
        self._store: Any = None
        self._last_pair_check_t: float = 0.0
        self._frame_heap: list[tuple[int, int, Any]] = []
        self._heap_seq: int = 0
        self._last_frame_rx_t: float = 0.0
        self._decoded_loudness: float = 0.0
        self._decoded_spec: list[float] = [0.0] * SPECTRUM_BINS
        self._pending_peak: float = 0.0
        self._pending_downbeat: float = 0.0

    def status_dict(self, *, include_pairing_token: bool = False) -> dict[str, Any]:
        pairing_available = bool(self.pairing_token and not self.paired)
        data: dict[str, Any] = {
            "enabled": self.enabled,
            "connected": self.connected,
            "paired": self.paired,
            "pairing_available": pairing_available,
            "streaming": self.streaming,
            "server_name": self.server_name,
            "url": self.url,
            "client_name": self.client_name,
            "latency_ms": self.latency_ms,
            "title": self.audio.title,
            "artist": self.audio.artist,
            "album_colors": [list(c) for c in self.audio.album_colors],
            "visualizers": MUSIC_VISUALIZERS,
        }
        if include_pairing_token and pairing_available:
            data["pairing_token"] = self.pairing_token
        return data

    def set_latency_ms(self, latency_ms: int) -> None:
        self.latency_ms = max(-500, min(2000, int(latency_ms)))

    async def reconnect(self) -> None:
        """Force a fresh Sendspin handshake (e.g., right after pasting a pairing token)."""
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass

    async def _refresh_paired_state(self) -> bool:
        if not self._store:
            return self.paired
        try:
            records = await self._store.list_records()
            now_paired = any(getattr(r, "server_id", None) is not None for r in records)
            if now_paired != self.paired:
                self.paired = now_paired
                if now_paired:
                    _LOGGER.info("Sendspin client %r is now paired with Music Assistant", self.client_name)
                self.manager.broadcast("sendspin_status", {"sendspin": self.status_dict()})
        except Exception:
            pass
        return self.paired

    def _load_or_create_identity(self):
        from aiosendspin.noise import Identity, b64url_decode

        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / "sendspin_identity"
        if path.is_file():
            try:
                return Identity.from_private_bytes(b64url_decode(path.read_text("ascii").strip()))
            except Exception as exc:
                _LOGGER.warning("Regenerating unreadable Sendspin identity: %s", exc)
        ident = Identity.generate()
        atomic_write_text(path, ident.private_b64u, encoding="ascii", mode=0o600)
        return ident

    def start(self) -> None:
        if not self.enabled or not self.url:
            return
        self._stop = False
        self._task = asyncio.create_task(self._connection_loop(), name="sendspin-client")
        self._render_task = asyncio.create_task(self._render_loop(), name="sendspin-render")

    async def stop(self) -> None:
        self._stop = True
        for t in (self._task, self._render_task):
            if t:
                if t is self._task:
                    t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None
        await asyncio.to_thread(self.manager.release_source, "sendspin")
        self.connected = False
        self.streaming = False

    def _on_visualizer_frames(self, frames: list[Any]) -> None:
        if not self._client:
            return
        self._last_frame_rx_t = time.monotonic()
        self.streaming = True
        for fr in frames:
            if self._client.is_time_synchronized():
                play_us = self._client.compute_play_time(fr.timestamp_us) + self.latency_ms * 1000
            else:
                play_us = self._client.now_us()
            if len(self._frame_heap) >= 2048:
                heapq.heappop(self._frame_heap)
            self._heap_seq += 1
            heapq.heappush(self._frame_heap, (play_us, self._heap_seq, fr))

    def _on_metadata(self, payload: Any) -> None:
        meta = getattr(payload, "metadata", None)
        if not meta or type(meta).__name__ == "UndefinedField":
            return
        title = getattr(meta, "title", None)
        artist = getattr(meta, "artist", None)
        changed = False
        if isinstance(title, str) and title != self.audio.title:
            self.audio.title = title
            changed = True
        if isinstance(artist, str) and artist != self.audio.artist:
            self.audio.artist = artist
            changed = True
        if changed:
            self.manager.broadcast("sendspin_status", {"sendspin": self.status_dict()})

    def _on_color(self, payload: Any) -> None:
        col = getattr(payload, "color", None)
        if not col or type(col).__name__ == "UndefinedField":
            return
        extracted: list[RGB] = []
        for attr in ("primary", "accent", "on_dark", "background_light"):
            val = getattr(col, attr, None)
            if isinstance(val, (tuple, list)) and len(val) == 3:
                extracted.append((int(val[0]), int(val[1]), int(val[2])))
        if extracted:
            self.audio.album_colors = extracted
            self.manager.broadcast("sendspin_status", {"sendspin": self.status_dict()})

    def _reset_audio_buffers(self) -> None:
        self._frame_heap.clear()
        self._decoded_loudness = 0.0
        self._decoded_spec = [0.0] * SPECTRUM_BINS
        self._pending_peak = 0.0
        self._pending_downbeat = 0.0

    def _on_stream_clear(self, _roles: Any) -> None:
        self._reset_audio_buffers()

    def _on_stream_end(self, _roles: Any) -> None:
        self._reset_audio_buffers()
        self.streaming = False
        self.audio.playing = False
        self._release_pending = True
        self.manager.broadcast("sendspin_status", {"sendspin": self.status_dict()})

    def _on_group_update(self, payload: Any) -> None:
        pb = getattr(payload, "playback_state", None)
        pb_val = getattr(pb, "value", str(pb)).lower() if pb is not None else ""
        if pb_val in ("stopped", "paused") and self.streaming:
            self._on_stream_end(None)

    async def _connection_loop(self) -> None:
        try:
            from aiosendspin.client import SendspinClient
            from aiosendspin.models import Roles
            from aiosendspin.models.core import DeviceInfo
            from aiosendspin.models.visualizer import (
                ClientHelloVisualizerSupport,
                VisualizerSpectrum,
                VisualizerStatePayload,
            )
            from aiosendspin.noise import (
                FileClientPairingStore,
                PSKPairingToken,
                PairingPsk,
                encode_psk_token,
                generate_psk,
                psk_id_for,
            )
        except ImportError as exc:
            _LOGGER.warning("aiosendspin not installed (%s); Music Assistant sync disabled", exc)
            return

        backoff = 2.0
        while not self._stop:
            client = None
            disconnected = asyncio.Event()
            try:
                ident = self._load_or_create_identity()
                store = await FileClientPairingStore.open(self.data_dir / "sendspin_pairing.json")
                self._store = store
                cfg = await store.get_pairing_config()
                if not cfg.unpaired_access_enabled:
                    await store.store_pairing_config(replace(cfg, unpaired_access_enabled=True))
                psk = await store.pairing_psk()
                if psk is None:
                    raw_psk = generate_psk()
                    psk = PairingPsk(psk_id=psk_id_for(raw_psk), psk=raw_psk)
                    await store.set_pairing_psk(psk)
                self.pairing_token = encode_psk_token(
                    PSKPairingToken(client_id=ident.peer_id, pairing_psk=psk.psk)
                )
                await self._refresh_paired_state()
                if not self.paired:
                    _LOGGER.info(
                        "Sendspin client %r is unpaired; copy the pairing token from the Web UI Control tab",
                        self.client_name,
                    )
                vis_support = ClientHelloVisualizerSupport(buffer_capacity=4096)
                vis_state = VisualizerStatePayload(
                    types=["loudness", "spectrum", "peak", "beat"],
                    rate_max=RENDER_FPS,
                    spectrum=VisualizerSpectrum(
                        n_disp_bins=SPECTRUM_BINS,
                        scale="log",
                        f_min=43,
                        f_max=9259,
                    ),
                )
                client = SendspinClient(
                    identity=ident,
                    client_name=self.client_name,
                    roles=[Roles.VISUALIZER, Roles.COLOR],
                    pairing_store=store,
                    device_info=DeviceInfo(
                        product_name="Govee H6870 Tree",
                        manufacturer="Govee Local Engine",
                        software_version="0.3.1",
                    ),
                    visualizer_support=vis_support,
                    visualizer_state=vis_state,
                )
                client.add_visualizer_listener(self._on_visualizer_frames)
                client.add_color_listener(self._on_color)
                client.add_stream_clear_listener(self._on_stream_clear)
                client.add_stream_end_listener(self._on_stream_end)
                client.add_group_update_listener(self._on_group_update)
                client.add_disconnect_listener(lambda: disconnected.set())

                await client.connect(self.url)
                self._client = client
                self.connected = True
                self.server_name = getattr(client.server_info, "name", "Music Assistant")
                await self._refresh_paired_state()
                backoff = 2.0
                _LOGGER.info(
                    "Connected to Music Assistant Sendspin (%s) as %r (paired=%s)",
                    self.server_name,
                    self.client_name,
                    self.paired,
                )
                self.manager.broadcast("sendspin_status", {"sendspin": self.status_dict()})

                await disconnected.wait()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.warning("Sendspin connection to %s failed (%s); retrying in %.0fs", self.url, exc, backoff)
            finally:
                self.connected = False
                if self.streaming:
                    self._on_stream_end(None)
                if client:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
                self._client = None
                self.manager.broadcast("sendspin_status", {"sendspin": self.status_dict()})

            if self._stop:
                return
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 1.5)

    def _consume_due_frames(self) -> None:
        if not self._client:
            return
        now_us = self._client.now_us()
        while self._frame_heap and self._frame_heap[0][0] <= now_us:
            play_us, _seq, fr = heapq.heappop(self._frame_heap)
            if now_us - play_us > 400_000:
                continue
            if fr.loudness is not None:
                self._decoded_loudness = decode_sendspin_loudness(int(fr.loudness))
            if fr.spectrum:
                self._decoded_spec = decode_sendspin_spectrum(list(fr.spectrum))
            if fr.peak_strength is not None:
                self._pending_peak = max(self._pending_peak, decode_sendspin_peak(int(fr.peak_strength)))
            if fr.is_downbeat is not None:
                if fr.is_downbeat:
                    self._pending_downbeat = 1.0
                    self._pending_peak = max(self._pending_peak, 0.85)
                else:
                    self._pending_peak = max(self._pending_peak, 0.70)

        spec = self._decoded_spec
        self.audio.loudness = self._decoded_loudness
        self.audio.spectrum = list(spec)
        self.audio.bass = sum(spec[0:4]) / 4.0
        self.audio.mids = sum(spec[4:10]) / 6.0
        self.audio.highs = sum(spec[10:16]) / 6.0
        self.audio.peak_flash = max(self._pending_peak, self.audio.peak_flash * 0.78)
        self.audio.downbeat_flash = max(self._pending_downbeat, self.audio.downbeat_flash * 0.80)
        self._pending_peak = 0.0
        self._pending_downbeat = 0.0

    async def _render_loop(self) -> None:
        period = 1.0 / RENDER_FPS
        while not self._stop:
            t0 = time.monotonic()
            if self._release_pending:
                self._release_pending = False
                await asyncio.to_thread(self.manager.release_source, "sendspin")
            if self.connected and not self.paired and (t0 - self._last_pair_check_t) > 2.0:
                self._last_pair_check_t = t0
                await self._refresh_paired_state()
            if self.streaming:
                if (t0 - self._last_frame_rx_t) > 2.5 and not self._frame_heap:
                    self._on_stream_end(None)
                else:
                    self._consume_due_frames()
                    self.audio.playing = True
                    claimed = await asyncio.to_thread(
                        self.manager.push_music_audio_groups, self.audio, "sendspin", t0
                    )
                    ordered = self.manager.ordered_devices()
                    active_ids = {d.id for d in ordered}
                    for stale_id in list(self._engines):
                        if stale_id not in active_ids:
                            self._engines.pop(stale_id, None)
                    for dev in ordered:
                        if dev.id in claimed:
                            continue
                        if not await asyncio.to_thread(dev.can_accept_source, "sendspin"):
                            continue
                        engine = self._engines.get(dev.id)
                        if engine is None:
                            engine = MusicEffectEngine()
                            self._engines[dev.id] = engine
                        speech_mood = dev.active_speech_mood() if hasattr(dev, "active_speech_mood") else None
                        is_speech = speech_mood is not None
                        if is_speech and getattr(dev, "_speech_override", None) is not None:
                            dev._speech_override["expires_at"] = max(
                                float(dev._speech_override["expires_at"]),
                                time.monotonic() + 3.5,
                            )
                        pts = dev.render_points() if hasattr(dev, "render_points") else dev.points_3d
                        leds = engine.render(
                            "3D Singing Tree" if is_speech else dev.music_visualizer,
                            self.audio,
                            pts,
                            dev.active_palette_rgb(),
                            t0,
                            sensitivity=dev.music_sensitivity / 100.0,
                            smoothing=dev.music_smoothing / 100.0,
                            speed=float(dev.speed),
                            custom_preset=None if is_speech else self.manager.preset_store.find_by_name(dev.music_visualizer),
                            speech_mode=is_speech,
                            speech_mood=speech_mood or "cheerful",
                        )
                        try:
                            await asyncio.to_thread(
                                dev.push_music_frame,
                                leds,
                                source="sendspin",
                                priority=32 if is_speech else None,
                                allow_when_off=is_speech,
                                label=f"Speaking: {speech_mood}" if is_speech else None,
                            )
                        except OSError as exc:
                            _LOGGER.debug("Sendspin frame skipped for %s: %s", dev.id, exc)
            sleep_s = period - (time.monotonic() - t0)
            await asyncio.sleep(max(0.005, sleep_s))
