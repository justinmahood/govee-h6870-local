"""Music Assistant Sendspin visualizer@v1 + color@v1 + metadata@v1 bridge.

Connects directly to Music Assistant's built-in Sendspin server (`ws://localhost:8927/sendspin`),
receives clock-synchronized FFT spectrum bins, loudness, beat/onset events, and live album-art
color palettes, and feeds rendered 35 FPS frames into `DeviceManager`.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import replace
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
from ..protocol.lan import RGB

if TYPE_CHECKING:
    from ..engine.device_manager import DeviceManager

_LOGGER = logging.getLogger(__name__)

RENDER_FPS = 35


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
        self._render_task: asyncio.Task[None] | None = None
        self._stop = False
        self._client: Any = None
        self._store: Any = None
        self._last_pair_check_t: float = 0.0
        self._frame_queue: deque[tuple[int, Any]] = deque(maxlen=1024)
        self._last_frame_rx_t: float = 0.0
        self._agc_peak: float = 12000.0
        self._raw_loudness: float = 0.0
        self._raw_spec: list[float] = [0.0] * SPECTRUM_BINS
        self._pending_peak: float = 0.0
        self._pending_downbeat: float = 0.0

    def status_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "connected": self.connected,
            "paired": self.paired,
            "pairing_token": self.pairing_token,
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
                self.manager.broadcast_sendspin_status(self.status_dict())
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
        path.write_text(ident.private_b64u, encoding="ascii")
        try:
            path.chmod(0o600)
        except OSError:
            pass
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
            self._frame_queue.append((play_us, fr))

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
            self.manager.broadcast_sendspin_status(self.status_dict())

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
            self.manager.broadcast_sendspin_status(self.status_dict())

    def _on_stream_end(self, _roles: Any) -> None:
        self._frame_queue.clear()
        self.streaming = False
        self.audio.playing = False
        self.manager.on_music_stream_ended()
        self.manager.broadcast_sendspin_status(self.status_dict())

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
                ClientHelloVisualizerSpectrum,
                ClientHelloVisualizerSupport,
            )
            from aiosendspin.noise import (
                FileClientPairingStore,
                PSKPairingToken,
                PairingPsk,
                encode_token,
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
                if not cfg.pairing_psk_enabled or not cfg.unpaired_access_enabled:
                    await store.store_pairing_config(
                        replace(cfg, pairing_psk_enabled=True, unpaired_access_enabled=True)
                    )
                psk = await store.pairing_psk()
                if psk is None:
                    raw_psk = generate_psk()
                    psk = PairingPsk(psk_id=psk_id_for(raw_psk), psk=raw_psk)
                    await store.set_pairing_psk(psk)
                self.pairing_token = encode_token(
                    PSKPairingToken(client_id=ident.peer_id, pairing_psk=psk.psk)
                )
                await self._refresh_paired_state()
                if not self.paired:
                    _LOGGER.info(
                        "Sendspin Pairing Token (paste into Music Assistant): %s",
                        self.pairing_token,
                    )
                vis = ClientHelloVisualizerSupport(
                    buffer_capacity=4096,
                    rate_max=RENDER_FPS,
                    types=["loudness", "spectrum", "peak", "beat"],
                    spectrum=ClientHelloVisualizerSpectrum(
                        n_disp_bins=SPECTRUM_BINS,
                        scale="mel",
                        f_min=40,
                        f_max=12000,
                    ),
                )
                client = SendspinClient(
                    identity=ident,
                    client_name=self.client_name,
                    roles=[Roles.VISUALIZER, Roles.COLOR, Roles.METADATA],
                    pairing_store=store,
                    device_info=DeviceInfo(
                        product_name="Govee H6870 Tree",
                        manufacturer="Govee Local Engine",
                        software_version="0.2.1",
                    ),
                    visualizer_support=vis,
                )
                client.add_visualizer_listener(self._on_visualizer_frames)
                client.add_metadata_listener(self._on_metadata)
                client.add_color_listener(self._on_color)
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
                self.manager.broadcast_sendspin_status(self.status_dict())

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
                self.manager.broadcast_sendspin_status(self.status_dict())

            if self._stop:
                return
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 1.5)

    def _consume_due_frames(self) -> None:
        if not self._client:
            return
        now_us = self._client.now_us()
        while self._frame_queue and self._frame_queue[0][0] <= now_us:
            play_us, fr = self._frame_queue.popleft()
            if now_us - play_us > 400_000:
                continue
            if fr.loudness is not None:
                self._raw_loudness = float(fr.loudness)
                self._agc_peak = max(self._agc_peak * 0.996, self._raw_loudness, 4000.0)
            if fr.spectrum:
                n = min(len(fr.spectrum), SPECTRUM_BINS)
                for i in range(n):
                    v = float(fr.spectrum[i])
                    self._raw_spec[i] = v
                    self._agc_peak = max(self._agc_peak * 0.999, v, 4000.0)
            if fr.peak_strength is not None:
                self._pending_peak = max(self._pending_peak, min(1.0, float(fr.peak_strength) / 32768.0))
            if fr.is_downbeat is not None:
                if fr.is_downbeat:
                    self._pending_downbeat = 1.0
                else:
                    self._pending_peak = max(self._pending_peak, 0.7)

        denom = max(3500.0, self._agc_peak)
        self.audio.loudness = min(1.0, self._raw_loudness / denom)
        spec_norm = [min(1.0, v / denom) for v in self._raw_spec]
        self.audio.spectrum = spec_norm
        self.audio.bass = sum(spec_norm[0:4]) / 4.0
        self.audio.mids = sum(spec_norm[4:10]) / 6.0
        self.audio.highs = sum(spec_norm[10:16]) / 6.0
        self.audio.peak_flash = max(self._pending_peak, self.audio.peak_flash * 0.78)
        self.audio.downbeat_flash = max(self._pending_downbeat, self.audio.downbeat_flash * 0.80)
        self._pending_peak = 0.0
        self._pending_downbeat = 0.0

    async def _render_loop(self) -> None:
        period = 1.0 / RENDER_FPS
        while not self._stop:
            t0 = time.monotonic()
            if self.connected and not self.paired and (t0 - self._last_pair_check_t) > 2.0:
                self._last_pair_check_t = t0
                await self._refresh_paired_state()
            if self.streaming:
                if (t0 - self._last_frame_rx_t) > 2.5 and not self._frame_queue:
                    self._on_stream_end(None)
                else:
                    self._consume_due_frames()
                    self.audio.playing = True
                    for dev in self.manager.ordered_devices():
                        if not dev.music_sync_enabled:
                            continue
                        engine = self._engines.get(dev.id)
                        if engine is None:
                            engine = MusicEffectEngine()
                            self._engines[dev.id] = engine
                        leds = engine.render(
                            dev.music_visualizer,
                            self.audio,
                            dev.points_3d,
                            dev.active_palette_rgb(),
                            t0,
                            sensitivity=dev.music_sensitivity / 100.0,
                            smoothing=dev.music_smoothing / 100.0,
                            speed=float(dev.speed),
                        )
                        dev.push_music_frame(leds)
            sleep_s = period - (time.monotonic() - t0)
            await asyncio.sleep(max(0.005, sleep_s))
