"""Music Assistant Sendspin visualizer@v1 + color@v1 bridge (aiosendspin 13.x).

Connects directly to Music Assistant's built-in Sendspin server (`ws://localhost:8927/sendspin`)
as a spec-compliant `Player (type visualizer)` client, receives clock-synchronized FFT spectrum
bins, loudness, beat/onset events, and live album-art color palettes, and feeds normalized
features to the engine's Sendspin audio input.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import replace
import heapq
import logging
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any, cast

from ._bindings import (
    MUSIC_VISUALIZERS, RGB, SPECTRUM_BINS, VERSION, AudioInput, AudioState, EngineNotRunningError,
    EngineRuntime, atomic_write_text, drain,
)
from ._host import resolve_runtime, status_publisher
from .identity import DEFAULT_MANUFACTURER, DEFAULT_MODEL, BridgeIdentity, check_identity

if TYPE_CHECKING:
    from aiosendspin.noise import Identity

    from ._bindings import DeviceManager

_LOGGER = logging.getLogger(__name__)

RENDER_FPS = 40
TRACK_GAP_S = 0.65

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
    boosted: float = amp * (10.0 ** (gain_db / 20.0))
    return max(0.0, min(1.0, boosted))


def decode_sendspin_loudness(loudness: int, gain_db: float = SENDSPIN_BASE_GAIN_DB) -> float:
    """Decode Sendspin uint16 loudness to perceptual [0..1] energy with noise gate."""
    amp = decode_sendspin_dbu16(loudness, gain_db + SENDSPIN_LOUDNESS_OFFSET_DB)
    if amp < SENDSPIN_NOISE_GATE:
        return 0.0
    energy: float = amp**0.5
    return min(1.0, energy)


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
    """Connects to Music Assistant's Sendspin server and supplies the engine with live audio."""

    def __init__(
        self,
        manager: DeviceManager | EngineRuntime,
        url: str,
        client_name: str,
        data_dir: Path,
        enabled: bool = True,
        latency_ms: int = 0,
        *, identity: BridgeIdentity | None = None, target_id: str | None = None,
    ) -> None:
        check_identity(identity)
        self._product_name = identity.model if identity else DEFAULT_MODEL
        self._manufacturer = identity.manufacturer if identity else DEFAULT_MANUFACTURER
        runtime = resolve_runtime(manager, "SendspinVisualizerBridge")
        self.target_id = target_id
        self._publish = status_publisher(manager, "sendspin_target" if target_id else "sendspin")
        self._wake = asyncio.Event()
        self.audio_input = None if runtime is not None else AudioInput(cast("DeviceManager", manager), "sendspin")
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

        self._task: asyncio.Task[None] | None = None
        self._release_pending = False
        self._release_at = 0.0
        self._render_task: asyncio.Task[None] | None = None
        self._stop = False
        self._client: Any = None
        self._group_id: str | None = None
        self._previous_group: str | None = None
        self._departure: asyncio.Future[bool] | None = None
        self._interval = 0
        self._ended = False
        self._new_selection = False
        self._destination_lock = asyncio.Lock()
        self._ignore_music = False
        self._session: str | None = None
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
            "visualizers": list(MUSIC_VISUALIZERS),
        }
        if include_pairing_token and pairing_available:
            data["pairing_token"] = self.pairing_token
        return data

    def publish_status(self) -> dict[str, Any]:
        """Notify subscribers with the same public fields returned by HTTP edits."""
        status = self.status_dict()
        if self.target_id:
            status["target_id"] = self.target_id
        self._publish(status)
        return status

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
                self.publish_status()
        except Exception:
            pass
        return self.paired

    def _load_or_create_identity(self) -> Identity:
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
        if self.audio_input is None:
            raise RuntimeError("Reserve the Sendspin audio input before starting the bridge")
        self._stop = False
        self._task = asyncio.create_task(self._connection_loop(), name="sendspin-client")
        self._render_task = asyncio.create_task(self._render_loop(), name="sendspin-render")

    async def stop(self) -> None:
        if self._stop and self._task is None and self._render_task is None and self._client is None:
            return
        self._stop = True
        self._wake.set()
        await drain(self._shutdown())

    async def _shutdown(self) -> None:
        # Interrupt the connection wait, but let in-flight render I/O finish.
        tasks = [t for t in (self._task, self._render_task) if t is not None]
        if self._task is not None:
            self._task.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
            for task in tasks:
                if not task.cancelled():
                    task.result()
        finally:
            self._task = self._render_task = None
            try:
                if self._client is not None or self.connected or self.streaming:
                    await self._disconnect(self._client)
            finally:
                # An embedded host may already have drained the runtime.
                if self.audio_input is not None:
                    with suppress(EngineNotRunningError):
                        await self.audio_input.release()

    async def _leave(self, client: Any, group: str | None, interval: int) -> bool:
        # client/leave has no expected group field. Never send on a new
        # connection, after an end or against a different observed group.
        if (not self.connected or client is not self._client or self._group_id != group
                or interval != self._interval or not hasattr(client, "send_leave")):
            return False
        # Arm before the write. group/update may arrive before send_leave
        # returns. The engine bounds the entire operation, including this wait.
        if not group or self._departure is not None:
            return False
        receipt = self._departure = asyncio.get_running_loop().create_future()
        try:
            await client.send_leave()
            return await receipt
        finally:
            if self._departure is receipt:
                self._departure = None

    def _finish_departure(self, confirmed: bool) -> None:
        receipt, self._departure = self._departure, None
        if receipt is not None and not receipt.done():
            receipt.set_result(confirmed)

    async def set_ignore_music(self, ignore: bool) -> None:
        """Keep receiving Sendspin without claiming lights or leaving the group."""
        if self._ignore_music == ignore:
            return
        async with self._destination_lock:
            self._ignore_music = ignore
            if ignore:
                self._session = None
                channel = self.audio_input
                if channel and not channel.reclaimed and (channel.claimed or channel.blocked or channel.failure):
                    await channel.release()

    async def _deliver_destination(self, channel: Any) -> None:
        if self._new_selection:
            self._new_selection = False
            self._session = None
            await channel.release()
        if not self.streaming or channel.reclaimed:
            return
        if not channel.claimed and not channel.blocked and not channel.failure:
            client, group, interval = self._client, self._group_id, self._interval
            self._session = await channel.begin(leave=lambda: self._leave(client, group, interval))
            if interval != self._interval or client is not self._client:
                return
        if self._session:
            channel.feed(self._session, self.audio)

    def _on_visualizer_frames(self, frames: list[Any]) -> None:
        if not self._client or not frames:
            return
        if self.target_id and self.audio_input is not None:
            if self.audio_input.reclaimed and not self._new_selection:
                # Restoring a slow output can outlast the receive timeout.
                # Keep the observed interval alive for leave while packets
                # arrive, without queuing them or reactivating the lights.
                if self.audio_input.departure_pending:
                    self._last_frame_rx_t = time.monotonic()
                return
            self._ended = False
        self._last_frame_rx_t = time.monotonic()
        if not self.streaming:
            # A track can restart before the render loop releases the previous one.
            self._release_pending = False
            self.streaming = True
            self._wake.set()
            self.publish_status()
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
            self.publish_status()

    def _on_color(self, payload: Any) -> None:
        col = getattr(payload, "color", None)
        if not col or type(col).__name__ == "UndefinedField":
            return
        extracted: list[RGB] = []
        for attr in ("primary", "accent", "on_dark", "background_light"):
            val = getattr(col, attr, None)
            if isinstance(val, (tuple, list)) and len(val) == 3 and all(
                type(c) is int and 0 <= c <= 255 for c in val
            ):
                extracted.append((val[0], val[1], val[2]))
        if extracted:
            self.audio.album_colors = extracted
            self.publish_status()

    def _reset_audio_buffers(self) -> None:
        self._frame_heap.clear()
        self.audio.peak_flash = self.audio.downbeat_flash = 0.0
        self._decoded_loudness = 0.0
        self._decoded_spec = [0.0] * SPECTRUM_BINS
        self._pending_peak = 0.0
        self._pending_downbeat = 0.0

    def _on_stream_clear(self, message: Any) -> None:
        payload = getattr(message, "payload", None)
        roles = getattr(payload, "roles", None)
        if roles is not None and "visualizer" not in roles:
            return
        cutoff = getattr(payload, "from_timestamp", None)
        if cutoff is not None:
            # A scheduled clear invalidates only the tail of the server queue.
            self._frame_heap = [entry for entry in self._frame_heap if entry[2].timestamp_us < cutoff]
            heapq.heapify(self._frame_heap)
            return
        self._reset_audio_buffers()
        if self.target_id and self.audio_input is not None:
            self.audio_input.reset_track()

    def _end_stream(self, *, track_gap: bool = False) -> None:
        self._reset_audio_buffers()
        self._release_at = 0.0
        if self.streaming:
            self._release_pending = True
            # Only named destinations have independent writers. Never defer
            # an explicit stop, lost connection or an already failed session.
            if track_gap and self.target_id and self.audio_input is not None and self.audio_input.reset_track():
                self._release_at = time.monotonic() + TRACK_GAP_S
        self.streaming = False
        self.audio.playing = False

    def _on_stream_end(self, roles: list[str] | None) -> None:
        if self.streaming and (roles is None or "visualizer" in roles):
            self._end_stream(track_gap=True)
            self.publish_status()

    async def _disconnect(self, client: Any) -> None:
        # Queued frames must no longer be accepted while disconnect() yields.
        self._client = None
        self._finish_departure(False)
        # Keep the previous ID for replay detection only. This connection
        # cannot authorize a leave on behalf of a later connection.
        if self._group_id:
            self._previous_group, self._group_id = self._group_id, None
        self._new_selection = False
        self._interval += 1
        self.connected = False
        self._end_stream()
        try:
            if client is not None:
                with suppress(Exception):
                    await drain(client.disconnect())
        finally:
            self.publish_status()

    def _on_group_update(self, payload: Any) -> None:
        pb = getattr(payload, "playback_state", None)
        pb_val = getattr(pb, "value", str(pb)).lower() if pb is not None else ""
        group = getattr(payload, "group_id", None)
        previous = self._group_id or self._previous_group
        changed = bool(group and previous and previous != group)
        # The server moves a departing member to a fresh stopped group.
        # This proves exit from the observed group, not a membership count.
        if changed or pb_val == "paused" or (self._ended and pb_val == "playing"):
            self._finish_departure(changed and pb_val == "stopped")
        if group:
            self._group_id = group
        if self.target_id and (changed or (self._ended and pb_val == "playing")):
            self._new_selection = True
            self._ended = False
            self._interval += 1
            self._end_stream()
        if pb_val in ("stopped", "paused"):
            self._new_selection = False
            self._interval += 1
            self._ended = True
            if self.streaming:
                self._end_stream()
                self.publish_status()
            else:
                # A group stop can arrive after stream/end.
                self._release_at = 0.0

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
                    roles=([Roles.METADATA, Roles.VISUALIZER, Roles.COLOR] if self.target_id
                           else [Roles.VISUALIZER, Roles.COLOR]),
                    pairing_store=store,
                    device_info=DeviceInfo(
                        product_name=self._product_name,
                        manufacturer=self._manufacturer,
                        software_version=VERSION,
                    ),
                    visualizer_support=vis_support,
                    visualizer_state=vis_state,
                )
                def current(callback, connection=client):
                    def receive(payload):
                        if self._client is connection:
                            callback(payload)
                    return receive

                client.add_visualizer_listener(current(self._on_visualizer_frames))
                client.add_color_listener(current(self._on_color))
                if self.target_id:
                    client.add_metadata_listener(current(self._on_metadata))
                client.add_stream_clear_listener(current(self._on_stream_clear))
                client.add_stream_end_listener(current(self._on_stream_end))
                client.add_group_update_listener(current(self._on_group_update))
                client.add_disconnect_listener(disconnected.set)

                self._client = client
                await client.connect(self.url)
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
                self.publish_status()

                await disconnected.wait()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.warning("Sendspin connection to %s failed (%s); retrying in %.0fs", self.url, exc, backoff)
            finally:
                await self._disconnect(client)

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
        audio_input = self.audio_input
        assert audio_input is not None  # Reserved before start.
        period = 1.0 / RENDER_FPS
        while not self._stop:
            t0 = time.monotonic()
            if self._release_pending and t0 >= self._release_at:
                self._release_pending = False
                self._interval += 1
                session, self._session = self._session, None
                try:
                    if not self.target_id:
                        await audio_input.release()
                    elif not self._ignore_music and not audio_input.reclaimed:
                        await audio_input.release(session)
                except EngineNotRunningError:
                    return
                except OSError as exc:
                    _LOGGER.warning("Could not restore lights after Sendspin playback: %s", exc)
            if self.connected and not self.paired and (t0 - self._last_pair_check_t) > 2.0:
                self._last_pair_check_t = t0
                await self._refresh_paired_state()
            if self.streaming:
                if (t0 - self._last_frame_rx_t) > 2.5 and not self._frame_heap:
                    self._end_stream()
                    self.publish_status()
                else:
                    self._consume_due_frames()
                    self.audio.playing = True
                    try:
                        if self.target_id:
                            # Serialize opt-out with an in-flight claim. A late
                            # frame must never reacquire a released destination.
                            async with self._destination_lock:
                                if not self._ignore_music:
                                    await self._deliver_destination(audio_input)
                        else:
                            await audio_input.push(self.audio)
                    except EngineNotRunningError:
                        return
            if self.target_id and not self.streaming and not self._release_pending and not self._stop:
                self._wake.clear()
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), 2.0)
                continue
            sleep_s = period - (time.monotonic() - t0)
            await asyncio.sleep(max(0.005, sleep_s))
