"""aiohttp HTTP + WebSocket API + HA Ingress Web UI server for the Govee H6870 Add-on."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import time
from uuid import uuid4
from typing import Any, Mapping, Sequence

import aiohttp
from aiohttp import WSMsgType, web

from .. import __version__ as VERSION
from ..bridges.ddp import DdpArtnetReceiver
from ..bridges.sendspin import SendspinVisualizerBridge
from ..bridges.wled import WledBridge
from ..effects.audio import AudioState, MUSIC_VISUALIZERS, SPEECH_MOODS
from ..effects.composer import (
    STARTER_TEMPLATES,
    ComposedEffectRenderer,
    EffectPreset,
    SyntheticAudioGenerator,
    designer_schema_dict,
)
from ..effects.mapper_sfm import RedBlueCodebook, TernaryCodebook, solve_sfm_keyframes
from ..effects.spatial import STREAM_EFFECTS
from ..protocol import LED_COUNT, PALETTES, RAZER_COUNT
from ..rendering import generate_cone_spiral
from .config import EngineConfig, atomic_write_json, parse_cli_args
from .device_manager import DeviceManager, H6870Device
from .groups import GroupCommandError, StrandGroup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
_LOGGER = logging.getLogger("h6870.server")

STATUS_POLL_INTERVAL = 15.0

STATIC_DIR = Path(__file__).with_name("static")

KEY_MANAGER = web.AppKey("manager", DeviceManager)
KEY_DDP_RX = web.AppKey("ddp_rx", DdpArtnetReceiver)
KEY_SENDSPIN = web.AppKey("sendspin", SendspinVisualizerBridge)
KEY_WLED = web.AppKey("wled", WledBridge)
KEY_CONFIG = web.AppKey("config", EngineConfig)
KEY_OPTIONS = web.AppKey("options", dict)


def load_options() -> dict[str, Any]:
    """Return engine options as a plain dict (thin wrapper around ``EngineConfig.from_sources``)."""
    return EngineConfig.from_sources().to_dict()


def create_app(
    options: EngineConfig | Mapping[str, Any] | None = None,
    data_dir: Path | None = None,
) -> web.Application:
    if isinstance(options, EngineConfig):
        cfg = options
        if data_dir is not None:
            cfg = EngineConfig.from_mapping(cfg.to_dict(), data_dir=data_dir)
    elif options is not None:
        cfg = EngineConfig.from_mapping(options, data_dir=data_dir)
    else:
        cfg = EngineConfig.from_sources()
        if data_dir is not None:
            cfg = EngineConfig.from_mapping(cfg.to_dict(), data_dir=data_dir)

    opts = cfg.to_dict()
    ddir = cfg.data_dir

    manager = DeviceManager(opts, ddir)
    ddp_rx = DdpArtnetReceiver(
        manager,
        ddp_port=cfg.ddp_port,
        artnet_port=cfg.artnet_port,
    )
    sendspin = SendspinVisualizerBridge(
        manager=manager,
        url=cfg.sendspin_url,
        client_name=cfg.sendspin_name,
        data_dir=ddir,
        enabled=cfg.sendspin_enabled,
        latency_ms=cfg.sendspin_latency_ms,
    )
    wled = WledBridge(
        manager=manager,
        enabled=cfg.wled_enabled,
        http_port=cfg.wled_port,
        fallback_port=cfg.api_port,
        mdns_enabled=cfg.wled_mdns,
        audiosync_port=cfg.wled_audiosync_port,
        ddp_port=cfg.ddp_port,
    )

    app = web.Application()
    app[KEY_MANAGER] = manager
    app[KEY_DDP_RX] = ddp_rx
    app[KEY_SENDSPIN] = sendspin
    app[KEY_WLED] = wled
    app[KEY_CONFIG] = cfg
    app[KEY_OPTIONS] = opts

    async def lease_watchdog(_app):
        async def run():
            while True:
                await asyncio.sleep(0.25)
                for dev in manager.ordered_devices():
                    try:
                        await asyncio.to_thread(dev.expire_source)
                    except OSError:
                        _LOGGER.exception("Could not restore strand %s after lease expiry", dev.id)

        task = asyncio.create_task(run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    app.cleanup_ctx.append(lease_watchdog)

    async def status_monitor(_app):
        stopped = asyncio.Event()
        loop = asyncio.get_running_loop()
        pending: dict[H6870Device, None] = {}
        wake = asyncio.Event()

        def enqueue(dev):
            if not stopped.is_set():
                pending[dev] = None
                wake.set()

        manager.request_readback = lambda dev: loop.call_soon_threadsafe(enqueue, dev)

        async def read_after_commands():
            while True:
                await wake.wait()
                if stopped.is_set():
                    return
                # Allow hardware to settle and coalesce a burst of slider commands.
                await asyncio.sleep(0.2)
                batch = list(pending)
                pending.clear()
                wake.clear()
                for dev in batch:
                    if stopped.is_set():
                        return
                    await asyncio.to_thread(dev.poll_status_once, after_command=True)


        async def run():
            while True:
                try:
                    await asyncio.wait_for(stopped.wait(), STATUS_POLL_INTERVAL)
                    return
                except TimeoutError:
                    pass
                for dev in manager.ordered_devices():
                    if stopped.is_set():
                        return
                    await asyncio.to_thread(dev.poll_status_once)

        task = asyncio.create_task(run(), name="strand-status")
        commands = asyncio.create_task(read_after_commands(), name="strand-command-readback")
        try:
            yield
        finally:
            stopped.set()
            wake.set()
            await asyncio.gather(task, commands)

    app.cleanup_ctx.append(status_monitor)

    async def on_startup(_app: web.Application) -> None:
        manager.attach_loop(asyncio.get_running_loop())
        await asyncio.to_thread(manager.initialize_devices)
        ddp_rx.start()
        sendspin.start()
        await wled.start()

    async def on_cleanup(_app: web.Application) -> None:
        await wled.stop()
        await sendspin.stop()
        ddp_rx.stop()
        await asyncio.to_thread(manager.close_all)

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    # ---------- Routes ----------

    STATIC_MIME = {
        ".css": "text/css",
        ".js": "application/javascript",
        ".svg": "image/svg+xml",
        ".html": "text/html",
    }

    async def handle_index(_req: web.Request) -> web.Response:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        return web.Response(
            text=html,
            content_type="text/html",
            headers={"Cache-Control": "no-cache"},
        )

    async def handle_static(req: web.Request) -> web.Response:
        filename = req.match_info["filename"]
        if "/" in filename or "\\" in filename or ".." in filename:
            return web.Response(status=404, text="Not found")
        target = (STATIC_DIR / filename).resolve()
        if target.parent != STATIC_DIR.resolve() or not target.is_file():
            return web.Response(status=404, text="Not found")
        ctype = STATIC_MIME.get(target.suffix.lower())
        if not ctype:
            return web.Response(status=404, text="Not found")
        return web.Response(
            text=target.read_text(encoding="utf-8"),
            content_type=ctype,
            headers={"Cache-Control": "no-cache"},
        )

    def _all_stream_names() -> list[str]:
        return [*STREAM_EFFECTS.keys(), *manager.preset_store.stream_names()]

    def _all_music_names() -> list[str]:
        return [*MUSIC_VISUALIZERS, *manager.preset_store.music_names()]

    async def handle_info(_req: web.Request) -> web.Response:
        return web.json_response(
            {
                "name": "Govee H6870 Local Engine",
                "version": VERSION,
                "ddp_port": int(opts.get("ddp_port", 4048)),
                "artnet_port": int(opts.get("artnet_port", 6454)),
                "stream_effects": _all_stream_names(),
                "music_visualizers": _all_music_names(),
                "speech_moods": list(SPEECH_MOODS),
                "ha_speech_available": bool(_read_supervisor_token()),
                "custom_presets": manager.preset_store.list_dicts(),
                "palettes": list(PALETTES.keys()),
                "favorite_scenes": manager.catalog.favorite_labels(),
                "scene_count": len(manager.catalog.scenes),
                "sendspin": sendspin.status_dict(),
                "wled": wled.status_dict(),
                "devices": await asyncio.to_thread(manager.list_devices),
                "groups": await asyncio.to_thread(manager.list_groups),
            }
        )

    async def handle_scenes(_req: web.Request) -> web.Response:
        return web.json_response({"scenes": manager.catalog.summary_list()})

    async def handle_devices(_req: web.Request) -> web.Response:
        return web.json_response({"devices": await asyncio.to_thread(manager.list_devices)})

    async def handle_discover(_req: web.Request) -> web.Response:
        devs = await asyncio.to_thread(manager.run_discovery)
        return web.json_response({"devices": devs})

    async def handle_add_device(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON object expected"}, status=400)
        driver = body.get("driver", "h6870")
        if driver == "virtual":
            body.setdefault("device_id", f"virtual_{uuid4().hex}")
            try:
                dev = await asyncio.to_thread(manager.add_virtual_device, body)
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400)
            return web.json_response({"device": await asyncio.to_thread(dev.to_dict),
                                      "devices": await asyncio.to_thread(manager.list_devices)})
        if driver != "h6870" or "pixel_count" in body:
            return web.json_response({"error": "Expected an H6870 address or a virtual device"}, status=400)
        ip = str(body.get("ip", "")).strip()
        if not ip:
            return web.json_response({"error": "ip is required"}, status=400)
        try:
            addr = ipaddress.IPv4Address(ip)
            if addr.is_multicast or addr.is_unspecified or addr.is_reserved:
                raise ValueError("multicast, broadcast, or unspecified IPv4 not allowed")
        except ValueError:
            return web.json_response({"error": f"Invalid IPv4 address: {ip!r}"}, status=400)
        dev = await asyncio.to_thread(
            manager._add_device,
            str(addr),
            body.get("device_id"),
            body.get("name"),
            str(body.get("sku", "H6870")),
        )
        return web.json_response({"device": await asyncio.to_thread(dev.to_dict), "devices": await asyncio.to_thread(manager.list_devices)})

    async def handle_virtual_frame(req: web.Request) -> web.Response:
        dev = manager.devices.get(req.match_info["id"])
        if dev is None or dev.driver_type != "virtual":
            return web.json_response({"error": "Virtual device not found"}, status=404)
        try:
            pixels = await asyncio.to_thread(dev.virtual_frame)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=404)
        return web.json_response({"id": dev.id, "pixels": pixels}, headers={"Cache-Control": "no-store"})

    async def handle_update_device(req: web.Request) -> web.Response:
        dev_id = req.match_info["id"]
        try:
            body = await req.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON object expected"}, status=400)
        try:
            updated = await asyncio.to_thread(manager.update_device, dev_id, body)
            return web.json_response({"device": updated, "devices": await asyncio.to_thread(manager.list_devices)})
        except KeyError:
            return web.json_response({"error": f"Unknown device {dev_id}"}, status=404)
        except (ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_delete_device(req: web.Request) -> web.Response:
        dev_id = req.match_info["id"]
        try:
            remaining = await asyncio.to_thread(manager.remove_device, dev_id)
            return web.json_response({"deleted": dev_id, "devices": remaining})
        except KeyError:
            return web.json_response({"error": f"Unknown device {dev_id}"}, status=404)

    async def handle_reorder_devices(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        ids = body.get("device_ids") if isinstance(body, dict) else None
        if not isinstance(ids, list):
            return web.json_response({"error": "device_ids list is required"}, status=400)
        reordered = await asyncio.to_thread(manager.reorder_devices, ids)
        return web.json_response({"devices": reordered})

    # ---------- Unified Multi-Strand Groups ----------

    async def handle_groups(_req: web.Request) -> web.Response:
        return web.json_response({"groups": await asyncio.to_thread(manager.list_groups)})

    async def handle_create_group(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON object expected"}, status=400)
        try:
            grp = await asyncio.to_thread(
                manager.create_group,
                name=str(body.get("name", "")),
                member_ids=list(body.get("member_ids") or []),
                arrangement=str(body.get("arrangement", "stacked")),
                offsets=body.get("offsets") if isinstance(body.get("offsets"), dict) else None,
                group_id=body.get("id"),
            )
            return web.json_response({"group": grp, "groups": await asyncio.to_thread(manager.list_groups)})
        except (ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_update_group(req: web.Request) -> web.Response:
        gid = req.match_info["id"]
        try:
            body = await req.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON object expected"}, status=400)
        try:
            updated = await asyncio.to_thread(manager.update_group, gid, body)
            return web.json_response({"group": updated, "groups": await asyncio.to_thread(manager.list_groups)})
        except KeyError:
            return web.json_response({"error": f"Unknown group {gid}"}, status=404)
        except (ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_delete_group(req: web.Request) -> web.Response:
        gid = req.match_info["id"]
        try:
            remaining = await asyncio.to_thread(manager.remove_group, gid)
            return web.json_response({"deleted": gid, "groups": remaining})
        except KeyError:
            return web.json_response({"error": f"Unknown group {gid}"}, status=404)

    async def handle_group_command(req: web.Request) -> web.Response:
        gid = req.match_info["id"]
        grp = manager.groups.get(gid)
        if not grp:
            return web.json_response({"error": f"Unknown group {gid}"}, status=404)
        try:
            body = await req.json()
            state = await asyncio.to_thread(grp.apply_command, body)
            return web.json_response({"group": state})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except GroupCommandError as exc:
            _LOGGER.warning("Incomplete group command for %s: %s", gid, exc)
            return web.json_response({"error": str(exc), "members": exc.members}, status=502)

    async def handle_group_map(req: web.Request) -> web.Response:
        grp = manager.groups.get(req.match_info["id"])
        if not grp:
            return web.json_response({"error": "Group not found"}, status=404)
        return web.json_response(await asyncio.to_thread(grp.get_map_info))

    async def handle_group_xmodel(req: web.Request) -> web.Response:
        grp = manager.groups.get(req.match_info["id"])
        if not grp:
            return web.Response(status=404, text="Group not found")
        xml = await asyncio.to_thread(grp.export_xmodel)
        return web.Response(
            text=xml,
            content_type="application/xml",
            headers={"Content-Disposition": f'attachment; filename="{grp.id}_unified_3d.xmodel"'},
        )

    async def handle_group_mapper_pattern(req: web.Request) -> web.Response:
        grp = manager.groups.get(req.match_info["id"])
        if not grp:
            return web.json_response({"error": "Group not found"}, status=404)
        body = await req.json()
        try:
            await asyncio.to_thread(
                grp.mapper_show_pattern,
                str(body.get("mode", "off")),
                int(body.get("k", 0)),
                bool(body.get("arm", False)),
                "mapper:" + str(body.get("session", "default")),
            )
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        return web.json_response({"ok": True})

    async def handle_group_mapper_capture(req: web.Request) -> web.Response:
        grp = manager.groups.get(req.match_info["id"])
        if not grp:
            return web.json_response({"error": "Group not found"}, status=404)
        body = await req.json()
        cnt = await asyncio.to_thread(grp.mapper_add_capture, float(body["angle_deg"]), body.get("points", []))
        return web.json_response({"ok": True, "captures": cnt})

    async def handle_group_mapper_reset(req: web.Request) -> web.Response:
        grp = manager.groups.get(req.match_info["id"])
        if not grp:
            return web.json_response({"error": "Group not found"}, status=404)
        body = await req.json() if req.can_read_body else {}
        await asyncio.to_thread(grp.mapper_reset)
        if body.get("clear_saved"):
            await asyncio.to_thread(grp.mapper_clear_saved)
        return web.json_response({"ok": True})

    async def handle_group_mapper_solve(req: web.Request) -> web.Response:
        grp = manager.groups.get(req.match_info["id"])
        if not grp:
            return web.json_response({"error": "Group not found"}, status=404)
        try:
            res = await asyncio.to_thread(grp.mapper_solve)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_command(req: web.Request) -> web.Response:
        dev_id = req.match_info["id"]
        dev = manager.devices.get(dev_id)
        if not dev:
            return web.json_response({"error": f"Unknown device {dev_id}"}, status=404)
        try:
            body = await req.json()
            state = await asyncio.to_thread(dev.apply_command, body)
            return web.json_response({"device": state})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            _LOGGER.warning("Command failed for %s: %s", dev_id, exc)
            return web.json_response({"error": f"Command failed for {dev_id}"}, status=502)

    async def handle_xmodel(req: web.Request) -> web.Response:
        dev_id = req.match_info["id"]
        dev = manager.devices.get(dev_id)
        if not dev:
            return web.Response(status=404, text="Device not found")
        xml = dev.export_xmodel()
        return web.Response(
            text=xml,
            content_type="application/xml",
            headers={"Content-Disposition": f'attachment; filename="{dev.id}_3d.xmodel"'},
        )

    async def handle_device_map(req: web.Request) -> web.Response:
        dev = manager.devices.get(req.match_info["id"])
        if not dev:
            return web.json_response({"error": "Device not found"}, status=404)
        return web.json_response(dev.get_map_info())

    async def handle_mapper_pattern(req: web.Request) -> web.Response:
        dev = manager.devices.get(req.match_info["id"])
        if not dev:
            return web.json_response({"error": "Device not found"}, status=404)
        body = await req.json()
        try:
            await asyncio.to_thread(dev.mapper_show_pattern, str(body.get("mode", "off")),
                                    int(body.get("k", 0)), bool(body.get("arm", False)),
                                    "mapper:" + str(body.get("session", "default")))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        return web.json_response({"ok": True})

    async def handle_mapper_capture(req: web.Request) -> web.Response:
        dev = manager.devices.get(req.match_info["id"])
        if not dev:
            return web.json_response({"error": "Device not found"}, status=404)
        body = await req.json()
        cnt = dev.mapper_add_capture(float(body["angle_deg"]), body.get("points", []))
        return web.json_response({"ok": True, "captures": cnt})

    async def handle_mapper_reset(req: web.Request) -> web.Response:
        dev = manager.devices.get(req.match_info["id"])
        if not dev:
            return web.json_response({"error": "Device not found"}, status=404)
        body = await req.json() if req.can_read_body else {}
        dev.mapper_reset()
        if body.get("clear_saved"):
            await asyncio.to_thread(dev.mapper_clear_saved)
        return web.json_response({"ok": True})

    async def handle_mapper_solve(req: web.Request) -> web.Response:
        dev = manager.devices.get(req.match_info["id"])
        if not dev:
            return web.json_response({"error": "Device not found"}, status=404)
        try:
            res = await asyncio.to_thread(dev.mapper_solve)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_sendspin(req: web.Request) -> web.Response:
        if req.method == "POST":
            body = await req.json()
            if "latency_ms" in body:
                sendspin.set_latency_ms(int(body["latency_ms"]))
            if body.get("reconnect"):
                await sendspin.reconnect()
            status = sendspin.status_dict()
            manager.broadcast("sendspin_status", {"sendspin": status})
            return web.json_response({"sendspin": status})
        return web.json_response({"sendspin": sendspin.status_dict(include_pairing_token=True)})

    async def handle_presets_list(_req: web.Request) -> web.Response:
        return web.json_response(
            {
                "presets": manager.preset_store.list_dicts(),
                "templates": STARTER_TEMPLATES,
                "schema": designer_schema_dict(),
            }
        )

    async def handle_presets_save(req: web.Request) -> web.Response:
        body = await req.json()
        try:
            preset = await asyncio.to_thread(manager.preset_store.save, body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        manager.broadcast(
            "presets_update",
            {
                "presets": manager.preset_store.list_dicts(),
                "stream_effects": _all_stream_names(),
                "music_visualizers": _all_music_names(),
            },
        )
        await asyncio.to_thread(manager.broadcast_all_devices)
        if manager.groups:
            manager.broadcast("groups_update", {"groups": await asyncio.to_thread(manager.list_groups)})
        return web.json_response({"preset": preset.to_dict(), "presets": manager.preset_store.list_dicts()})

    async def handle_presets_delete(req: web.Request) -> web.Response:
        pid = req.match_info["id"]
        removed = await asyncio.to_thread(manager.preset_store.delete, pid)
        if removed is None:
            return web.json_response({"error": f"Preset {pid!r} not found"}, status=404)
        await asyncio.to_thread(manager.on_preset_deleted, removed.name)
        manager.broadcast(
            "presets_update",
            {
                "presets": manager.preset_store.list_dicts(),
                "stream_effects": _all_stream_names(),
                "music_visualizers": _all_music_names(),
            },
        )
        await asyncio.to_thread(manager.broadcast_all_devices)
        if manager.groups:
            manager.broadcast("groups_update", {"groups": await asyncio.to_thread(manager.list_groups)})
        return web.json_response({"deleted": removed.id, "presets": manager.preset_store.list_dicts()})

    async def handle_ws_designer(req: web.Request) -> web.WebSocketResponse:
        """Live 25 FPS backend-rendered preview stream (750-byte RGB frames) for the Designer UI."""
        ws = web.WebSocketResponse(heartbeat=30.0)
        await ws.prepare(req)

        default_preset = EffectPreset.from_dict(STARTER_TEMPLATES[0])
        renderer = ComposedEffectRenderer(default_preset)
        synth = SyntheticAudioGenerator()
        fallback_pts = generate_cone_spiral(LED_COUNT)

        state: dict[str, Any] = {
            "device_id": "",
            "group_id": "",
            "audio_mode": "beat_120",
            "bpm": 120.0,
            "manual": {"bass": 0.5, "mids": 0.4, "highs": 0.35, "loudness": 0.45},
            "send_to_tree": False,
            "paused": False,
            "speed": 50.0,
        }
        session_source = f"designer:{uuid4()}"
        target = None
        stopping = False

        async def release_target() -> None:
            nonlocal target
            if target is not None:
                prev = target
                target = None
                try:
                    await asyncio.to_thread(prev.release_realtime_source, session_source)
                except (OSError, RuntimeError) as exc:
                    _LOGGER.debug("Designer release skipped for closed target: %s", exc)

        async def render_loop() -> None:
            nonlocal target
            frame_idx = 0
            period = 1.0 / 25.0
            try:
                while not stopping and not ws.closed:
                    t0 = time.monotonic()
                    if not state["paused"]:
                        gid = str(state.get("group_id") or "")
                        did = str(state.get("device_id") or "")
                        if not gid and did.startswith("group:"):
                            gid = did[6:]
                        active_target: Any = manager.groups.get(gid) if gid else None
                        if active_target is None:
                            active_target = manager.devices.get(did) or (
                                manager.ordered_devices()[0] if manager.ordered_devices() else None
                            )
                        if active_target is not None and hasattr(active_target, "render_points"):
                            pts = active_target.render_points() or fallback_pts
                        else:
                            pts = (active_target.points_3d if active_target is not None else []) or fallback_pts
                        pal = active_target.active_palette_rgb() if active_target is not None else []
                        amode = str(state["audio_mode"])
                        live_src = "synth"
                        if amode == "live":
                            if sendspin.streaming:
                                aud = sendspin.audio
                                live_src = "sendspin"
                            elif wled._audiosync_active:
                                aud = wled._audio
                                live_src = "wled"
                            else:
                                aud = AudioState()
                                live_src = "idle"
                        else:
                            aud = synth.sample(
                                amode,
                                t0,
                                bpm=float(state["bpm"]),
                                manual=state["manual"],
                            )

                        leds = renderer.render(
                            pts,
                            t0,
                            palette=pal,
                            audio=aud,
                            speed_pct=float(state["speed"]),
                        )
                        if active_target is not None and hasattr(active_target, "to_physical_frame"):
                            leds = active_target.to_physical_frame(leds)

                        target_is_on = False
                        if active_target is not None:
                            if hasattr(active_target, "members"):
                                target_is_on = any(m.on for m in active_target.members())
                            else:
                                target_is_on = bool(active_target.on)

                        if state["send_to_tree"] and active_target is not None and not target_is_on:
                            state["send_to_tree"] = False
                            await ws.send_json({
                                "type": "tree_output",
                                "enabled": False,
                                "message": "Turn on the strand or group to send live frames.",
                            })
                        if state["send_to_tree"] and active_target is not None:
                            if target is not active_target:
                                await release_target()
                                target = active_target
                            await asyncio.to_thread(
                                active_target.push_designer_frame, leds, f"Designer: {renderer.preset.name}", session_source
                            )
                        else:
                            await release_target()

                        n_leds = len(pts)
                        buf = bytearray(n_leds * 3)
                        for i, (r, g, b) in enumerate(leds[:n_leds]):
                            base = i * 3
                            buf[base] = r
                            buf[base + 1] = g
                            buf[base + 2] = b
                        await ws.send_bytes(bytes(buf))

                        frame_idx += 1
                        if frame_idx % 3 == 0:
                            await ws.send_json(
                                {
                                    "type": "meter",
                                    "loudness": round(aud.loudness, 3),
                                    "bass": round(aud.bass, 3),
                                    "mids": round(aud.mids, 3),
                                    "highs": round(aud.highs, 3),
                                    "peak": round(aud.peak_flash, 3),
                                    "downbeat": round(aud.downbeat_flash, 3),
                                    "live_source": live_src,
                                }
                            )
                    else:
                        await release_target()

                    sleep_s = period - (time.monotonic() - t0)
                    await asyncio.sleep(max(0.008, sleep_s))
            except (asyncio.CancelledError, ConnectionResetError):
                return
            except Exception as exc:
                _LOGGER.debug("Designer preview loop stopped: %s", exc)

        loop_task = asyncio.create_task(render_loop(), name="designer-preview")
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        payload = json.loads(msg.data)
                    except json.JSONDecodeError:
                        continue
                    mtype = payload.get("type", "config")
                    if mtype == "tap_beat":
                        synth.tap_beat()
                    elif mtype == "tap_downbeat":
                        synth.tap_downbeat()
                    elif mtype == "config":
                        if isinstance(payload.get("preset"), dict):
                            try:
                                p = EffectPreset.from_dict(payload["preset"])
                                renderer.update_preset(p)
                            except ValueError as exc:
                                await ws.send_json({"type": "error", "message": str(exc)})
                        for k in ("device_id", "group_id", "audio_mode", "bpm", "manual", "send_to_tree", "paused", "speed"):
                            if k in payload:
                                state[k] = payload[k]
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            stopping = True
            try:
                await asyncio.shield(loop_task)
            except asyncio.CancelledError:
                # Let the current executor write finish before releasing its lease.
                await loop_task
                raise
            finally:
                await release_target()
        return ws

    async def handle_ws_mapper(req: web.Request) -> web.WebSocketResponse:
        """Continuous live-video RGB coded-beacon & real-time SfM 3D reconstruction WebSocket."""
        ws = web.WebSocketResponse(heartbeat=30.0)
        await ws.prepare(req)

        session_source = f"mapper_live:{uuid4()}"
        active_target: H6870Device | StrandGroup | None = None
        scan_members: tuple[H6870Device, ...] = ()
        strand_count = 1
        led_count = LED_COUNT
        codebook: RedBlueCodebook | None = None
        beacon_task: asyncio.Task[None] | None = None
        preview_task: asyncio.Task[None] | None = None
        in_flight_io: asyncio.Future[Any] | None = None
        slot_ms = 185
        keyframes: list[dict[str, Any]] = []
        seen_obs_counts: dict[int, int] = {}
        stopping = False

        async def send_beacon(frame: list[tuple[int, int, int]], *, arm: bool, rearm: bool) -> None:
            nonlocal in_flight_io
            assert active_target is not None
            kwargs: dict[str, Any] = {"arm": arm, "source": session_source, "rearm": rearm}
            if isinstance(active_target, StrandGroup):
                kwargs["expected_members"] = scan_members
            fut = asyncio.create_task(asyncio.to_thread(active_target.mapper_show_colors, frame, **kwargs))
            in_flight_io = fut
            try:
                await asyncio.shield(fut)
            finally:
                if fut.done() and in_flight_io is fut:
                    if not fut.cancelled():
                        fut.exception()  # also consume a simultaneous cancellation/write failure
                    in_flight_io = None

        async def release_scan_members() -> None:
            nonlocal scan_members
            # A group may have gained or lost members since the first beacon.
            await asyncio.gather(
                *(asyncio.to_thread(dev.release_realtime_source, session_source) for dev in scan_members),
                return_exceptions=True,
            )
            scan_members = ()

        async def stop_scan() -> None:
            nonlocal beacon_task, preview_task, in_flight_io, active_target, scan_members, stopping
            stopping = True
            children = [task for task in (beacon_task, preview_task) if task is not None]
            for task in children:
                task.cancel()
            # Child cancellation is expected. Cancellation of this handler must still
            # propagate. Drain both tasks before another scan can use this socket.
            await asyncio.gather(*children, return_exceptions=True)
            beacon_task = preview_task = None
            if in_flight_io is not None:
                # Cancelling the beacon stops its await, not the controller write.
                await asyncio.gather(asyncio.shield(in_flight_io), return_exceptions=True)
                in_flight_io = None
            await release_scan_members()
            active_target = None

        async def run_preview_solve() -> None:
            if active_target is None or len(keyframes) < 2 or ws.closed:
                return
            snap = list(keyframes)
            try:
                solved = await asyncio.to_thread(
                    solve_sfm_keyframes,
                    snap,
                    count=led_count,
                    strand_count=strand_count,
                    fast_preview=True,
                )
                if not stopping and not ws.closed:
                    await ws.send_json({"type": "preview_3d", "map": solved})
            except ValueError as exc:
                if not stopping and not ws.closed:
                    try:
                        await ws.send_json({"type": "preview_status", "message": str(exc)})
                    except (ConnectionResetError, RuntimeError):
                        pass
            except Exception as exc:
                _LOGGER.debug("Live SfM preview solve skipped: %s", exc)

        async def beacon_loop() -> None:
            nonlocal stopping, active_target
            assert active_target is not None and codebook is not None
            total_slots = codebook.total_frames
            burst = 0
            loop = asyncio.get_running_loop()
            next_tick = loop.time()
            try:
                while not stopping and not ws.closed:
                    for slot in range(total_slots):
                        if stopping or ws.closed:
                            return
                        frame = codebook.frame_colors_for_slot(slot)
                        is_first = burst == 0 and slot == 0
                        need_rearm = (not is_first) and (slot == 0) and (burst % 4 == 0)
                        await send_beacon(frame, arm=is_first, rearm=need_rearm)
                        now_t = loop.time()
                        if is_first:
                            next_tick = now_t
                        await ws.send_json(
                            {
                                "type": "slot",
                                "burst": burst,
                                "slot": slot,
                                "total_slots": total_slots,
                                "slot_ms": slot_ms,
                                "server_ms": round(now_t * 1000.0, 1),
                            }
                        )
                        dur_s = max(0.11, min(0.50, slot_ms / 1000.0))
                        next_tick = max(now_t + 0.06, next_tick + dur_s)
                        if next_tick - now_t >= 0.08:
                            await asyncio.sleep(0.025)
                            if stopping or ws.closed:
                                return
                            await send_beacon(frame, arm=False, rearm=False)
                        rem = next_tick - loop.time()
                        if rem > 0.005:
                            await asyncio.sleep(rem)
                    burst += 1
            except (ValueError, OSError) as exc:
                stopping = True
                active_target = None
                await release_scan_members()
                if not ws.closed:
                    try:
                        await ws.send_json({"type": "error", "message": str(exc)})
                    except (ConnectionResetError, RuntimeError):
                        pass
            except (asyncio.CancelledError, RuntimeError):
                return

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type == WSMsgType.ERROR:
                        break
                    continue
                try:
                    payload = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict):
                    continue
                mtype = payload.get("type")

                if mtype == "start":
                    await stop_scan()
                    stopping = False
                    keyframes.clear()
                    seen_obs_counts.clear()
                    gid = str(payload.get("group_id") or "")
                    did = str(payload.get("device_id") or "")
                    if not gid and did.startswith("group:"):
                        gid = did[6:]
                    active_target = manager.groups.get(gid) if gid else manager.devices.get(did)
                    if active_target is None:
                        await ws.send_json({"type": "error", "message": "Select a strand or unified group first."})
                        continue
                    try:
                        scan_members = await asyncio.to_thread(active_target.calibration_members)
                    except ValueError as exc:
                        active_target = None
                        await ws.send_json({"type": "error", "message": str(exc)})
                        continue
                    strand_count = len(scan_members)
                    led_count = strand_count * LED_COUNT
                    total_razer = strand_count * RAZER_COUNT
                    try:
                        raw_slot = float(payload.get("slot_ms", 185))
                        slot_ms = max(120, min(400, int(raw_slot))) if math.isfinite(raw_slot) else 185
                    except (TypeError, ValueError):
                        slot_ms = 185
                    try:
                        codebook = RedBlueCodebook(total_razer)
                    except ValueError as exc:
                        active_target = None
                        scan_members = ()
                        await ws.send_json({"type": "error", "message": str(exc)})
                        continue
                    await ws.send_json(
                        {
                            "type": "started",
                            "target_name": active_target.name,
                            "led_count": led_count,
                            "razer_count": total_razer,
                            "strand_count": strand_count,
                            "slot_ms": slot_ms,
                            "codebook": codebook.to_client_dict(),
                        }
                    )
                    beacon_task = asyncio.create_task(beacon_loop(), name="live-mapper-beacon")

                elif mtype == "set_speed":
                    try:
                        raw_slot = float(payload.get("slot_ms", slot_ms))
                        if math.isfinite(raw_slot):
                            slot_ms = max(110, min(400, int(raw_slot)))
                    except (TypeError, ValueError):
                        pass

                elif mtype == "keyframe":
                    if stopping or active_target is None or codebook is None:
                        continue
                    pts = payload.get("points")
                    if not isinstance(pts, list) or len(pts) < 6:
                        continue
                    total_razer = strand_count * RAZER_COUNT
                    try:
                        raw_aspect = float(payload.get("aspect", 4.0 / 3.0))
                        if not math.isfinite(raw_aspect):
                            continue
                        aspect = max(0.4, min(3.0, raw_aspect))
                    except (TypeError, ValueError):
                        continue
                    try:
                        burst_num = int(payload.get("burst", len(keyframes)))
                    except (TypeError, ValueError, OverflowError):
                        burst_num = len(keyframes)
                    clean_by_idx: dict[int, dict[str, Any]] = {}
                    for item in pts[: total_razer * 2]:
                        if not isinstance(item, dict):
                            continue
                        try:
                            idx = int(item["index"])
                            u_val = float(item["u"])
                            v_val = float(item["v"])
                            conf_val = float(item.get("conf", 1.0))
                        except (KeyError, TypeError, ValueError, OverflowError):
                            continue
                        if not (0 <= idx < total_razer):
                            continue
                        if not (math.isfinite(u_val) and math.isfinite(v_val) and math.isfinite(conf_val)):
                            continue
                        conf_clamped = max(0.1, min(1.0, conf_val))
                        prev_item = clean_by_idx.get(idx)
                        if prev_item is None or conf_clamped >= prev_item["conf"]:
                            clean_by_idx[idx] = {
                                "index": idx,
                                "u": max(-2.0, min(2.0, u_val)),
                                "v": max(-1.0, min(2.0, v_val)),
                                "conf": conf_clamped,
                            }
                        if len(clean_by_idx) >= total_razer:
                            break
                    clean_pts = list(clean_by_idx.values())
                    if len(clean_pts) < 6:
                        continue
                    kf = {
                        "burst": burst_num,
                        "aspect": aspect,
                        "points": clean_pts,
                    }
                    keyframes.append(kf)
                    # Keep at most 36 evenly distributed keyframes so BA stays fast
                    if len(keyframes) > 36:
                        keyframes.pop(len(keyframes) // 2)
                    for item in clean_pts:
                        idx = item["index"]
                        seen_obs_counts[idx] = seen_obs_counts.get(idx, 0) + 1
                    multi_r = sum(1 for c in seen_obs_counts.values() if c >= 2)
                    await ws.send_json(
                        {
                            "type": "keyframe_ack",
                            "keyframes": len(keyframes),
                            "points_in_keyframe": len(clean_pts),
                            "unique_razer": len(seen_obs_counts),
                            "multi_view_razer": multi_r,
                            "led_views": dict(seen_obs_counts),
                        }
                    )
                    if len(keyframes) >= 2 and (preview_task is None or preview_task.done()):
                        preview_task = asyncio.create_task(run_preview_solve(), name="live-mapper-preview")

                elif mtype == "finish":
                    target_to_save, members_to_save = active_target, scan_members
                    await stop_scan()
                    if target_to_save is None:
                        await ws.send_json({"type": "error", "message": "No active scan session."})
                        continue
                    try:
                        solved = await asyncio.to_thread(
                            solve_sfm_keyframes,
                            list(keyframes),
                            count=led_count,
                            strand_count=strand_count,
                            fast_preview=False,
                        )
                        if isinstance(target_to_save, StrandGroup):
                            saved = await asyncio.to_thread(
                                target_to_save.mapper_save_result, solved, expected_members=members_to_save
                            )
                        else:
                            saved = await asyncio.to_thread(target_to_save.mapper_save_result, solved)
                        await ws.send_json({"type": "saved", "map": saved})
                    except Exception as exc:
                        await ws.send_json({"type": "error", "message": str(exc)})

                elif mtype == "cancel":
                    await stop_scan()
                    keyframes.clear()
                    seen_obs_counts.clear()
                    await ws.send_json({"type": "cancelled"})
        finally:
            # A disconnect can cancel the handler during teardown. Finish the
            # controller release even then, and preserve the handler's cancellation.
            cleanup = asyncio.create_task(stop_scan())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
        return ws

    async def handle_ws(req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30.0)
        await ws.prepare(req)
        q = manager.subscribe()
        try:
            # Push full snapshot immediately upon connect
            await ws.send_json(
                {
                    "type": "snapshot",
                    "version": VERSION,
                    "devices": await asyncio.to_thread(manager.list_devices),
                    "groups": await asyncio.to_thread(manager.list_groups),
                    "palettes": list(PALETTES.keys()),
                    "stream_effects": _all_stream_names(),
                    "music_visualizers": _all_music_names(),
                    "custom_presets": manager.preset_store.list_dicts(),
                    "sendspin": sendspin.status_dict(),
                    "wled": wled.status_dict(),
                    "all_scenes": manager.catalog.all_labels(),
                }
            )

            async def sender() -> None:
                while True:
                    ev = await q.get()
                    await ws.send_json(ev)

            send_task = asyncio.create_task(sender())
            try:
                async for msg in ws:
                    if msg.type == WSMsgType.TEXT:
                        try:
                            payload = json.loads(msg.data)
                        except json.JSONDecodeError:
                            await ws.send_json({"type": "error", "message": "Invalid JSON"})
                            continue
                        if not isinstance(payload, dict):
                            await ws.send_json({"type": "error", "message": "Expected a JSON object"})
                            continue
                        if payload.get("type") in ("command", "group_command"):
                            group = payload["type"] == "group_command"
                            target_id = payload.get("group_id" if group else "device_id")
                            targets = manager.groups if group else manager.devices
                            target = targets.get(target_id) if isinstance(target_id, str) else None
                            if target is None:
                                await ws.send_json({"type": "error", "message": "Unknown command target"})
                                continue
                            try:
                                await asyncio.to_thread(target.apply_command, payload.get("data"))
                            except GroupCommandError as exc:
                                await ws.send_json({
                                    "type": "error", "message": str(exc),
                                    "group_id": target_id, "members": exc.members,
                                })
                            except Exception as exc:
                                await ws.send_json({"type": "error", "message": str(exc)})
                        elif payload.get("type") == "ping":
                            await ws.send_json({"type": "pong"})
                    elif msg.type == WSMsgType.ERROR:
                        break
            finally:
                send_task.cancel()
        finally:
            manager.unsubscribe(q)
        return ws

    # ---------- Speech / Talking Tree TTS Orchestration ----------

    speech_prefs_file = cfg.data_dir / "speech_prefs.json"

    def _load_speech_prefs() -> dict[str, Any]:
        if speech_prefs_file.is_file():
            try:
                raw = json.loads(speech_prefs_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
            except (OSError, ValueError):
                pass
        return {}

    def _save_speech_prefs(updates: dict[str, Any]) -> dict[str, Any]:
        prefs = _load_speech_prefs()
        for k in ("media_player_entity_id", "tts_entity_id", "mood", "use_pre_announce"):
            if k in updates and updates[k] is not None:
                prefs[k] = updates[k]
        try:
            atomic_write_json(speech_prefs_file, prefs)
        except OSError as exc:
            _LOGGER.warning("Could not persist speech preferences: %s", exc)
        return prefs

    def _read_supervisor_token() -> str:
        tok = (os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN") or "").strip()
        if tok:
            return tok
        for s6_path in (
            Path("/run/s6/container_environment/SUPERVISOR_TOKEN"),
            Path("/run/s6/container_environment/HASSIO_TOKEN"),
        ):
            try:
                if s6_path.is_file():
                    val = s6_path.read_text(encoding="utf-8").strip()
                    if val:
                        return val
            except OSError:
                continue
        return ""

    def _ha_api_base_and_headers() -> tuple[str, dict[str, str]] | None:
        token = _read_supervisor_token()
        if not token:
            return None
        base = os.environ.get("H6870_HA_API_URL", "http://supervisor/core/api").rstrip("/")
        return (base, {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})

    async def _read_json_dict(request: web.Request) -> dict[str, Any] | None:
        if not request.can_read_body:
            return {}
        try:
            raw = await request.json()
        except Exception:
            return None
        return raw if isinstance(raw, dict) else None

    def _parse_finite_ttl(raw: Any, default: float = 25.0) -> float | None:
        if raw is None:
            return default
        if isinstance(raw, bool):
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(val):
            return None
        return val

    def _parse_volume_opt(raw: Any) -> tuple[bool, int | None]:
        """Return ``(ok, parsed_int_or_None)`` for optional ``announcement_volume`` in 0..100."""
        if raw is None:
            return (True, None)
        if isinstance(raw, bool):
            return (False, None)
        if isinstance(raw, str):
            s = raw.strip()
            if not s:
                return (True, None)
            try:
                val = int(s)
            except ValueError:
                return (False, None)
        elif isinstance(raw, int):
            val = raw
        elif isinstance(raw, float):
            if not math.isfinite(raw) or not raw.is_integer():
                return (False, None)
            val = int(raw)
        else:
            return (False, None)
        if not (0 <= val <= 100):
            return (False, None)
        return (True, val)

    async def handle_group_speech_arm(request: web.Request) -> web.Response:
        grp = manager.groups.get(request.match_info["id"])
        if not grp:
            return web.json_response({"error": "Group not found"}, status=404)
        body = await _read_json_dict(request)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400)
        if body.get("disarm"):
            tok = str(body["token"]) if body.get("token") is not None else None
            state = await asyncio.to_thread(grp.disarm_speech, token=tok)
            return web.json_response({"group": state, "moods": list(SPEECH_MOODS), "token": None})
        ttl_s = _parse_finite_ttl(body.get("ttl_s", 25.0))
        if ttl_s is None:
            return web.json_response({"error": "Invalid ttl_s"}, status=400)
        mood = str(body.get("mood", "cheerful"))
        state = await asyncio.to_thread(grp.arm_speech, mood, ttl_s)
        ov = getattr(grp, "_speech_override", None)
        tok = ov.get("token") if isinstance(ov, dict) else None
        return web.json_response({"group": state, "moods": list(SPEECH_MOODS), "token": tok})

    async def handle_device_speech_arm(request: web.Request) -> web.Response:
        dev = manager.devices.get(request.match_info["id"])
        if not dev:
            return web.json_response({"error": "Device not found"}, status=404)
        body = await _read_json_dict(request)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400)
        if body.get("disarm"):
            tok = str(body["token"]) if body.get("token") is not None else None
            state = await asyncio.to_thread(dev.disarm_speech, token=tok)
            return web.json_response({"device": state, "moods": list(SPEECH_MOODS), "token": None})
        ttl_s = _parse_finite_ttl(body.get("ttl_s", 25.0))
        if ttl_s is None:
            return web.json_response({"error": "Invalid ttl_s"}, status=400)
        mood = str(body.get("mood", "cheerful"))
        state = await asyncio.to_thread(dev.arm_speech, mood, ttl_s)
        ov = getattr(dev, "_speech_override", None)
        tok = ov.get("token") if isinstance(ov, dict) else None
        return web.json_response({"device": state, "moods": list(SPEECH_MOODS), "token": tok})

    async def handle_speech_options(_request: web.Request) -> web.Response:
        prefs = _load_speech_prefs()
        ha_cfg = _ha_api_base_and_headers()
        if not ha_cfg:
            return web.json_response(
                {
                    "available": False,
                    "tts_entities": [],
                    "media_players": [],
                    "moods": list(SPEECH_MOODS),
                    "prefs": prefs,
                }
            )
        base, headers = ha_cfg
        tts_entities: list[dict[str, Any]] = []
        media_players: list[dict[str, Any]] = []
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.get(
                    f"{base}/states",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=6),
                ) as resp:
                    if resp.status == 200:
                        states = await resp.json()
                        for st in states:
                            eid = str(st.get("entity_id", ""))
                            attrs = st.get("attributes") or {}
                            fname = str(attrs.get("friendly_name") or eid)
                            if eid.startswith("tts."):
                                tts_entities.append({"entity_id": eid, "name": fname})
                            elif eid.startswith("media_player.") and st.get("state") != "unavailable":
                                is_ma = attrs.get("app_id") == "music_assistant" or "mass_player_type" in attrs
                                is_group = attrs.get("mass_player_type") == "group" or bool(attrs.get("group_members"))
                                media_players.append(
                                    {
                                        "entity_id": eid,
                                        "name": fname,
                                        "is_ma": is_ma,
                                        "is_group": is_group,
                                        "state": str(st.get("state", "")),
                                    }
                                )
        except Exception as exc:
            _LOGGER.warning("Could not query HA speech entities: %s", exc)

        # Rank Music Assistant sync groups first (recommended for Sendspin tree sync)
        media_players.sort(key=lambda m: (0 if (m["is_ma"] and m["is_group"]) else (1 if m["is_ma"] else 2), m["name"].lower()))
        tts_entities.sort(key=lambda t: t["name"].lower())
        return web.json_response(
            {
                "available": True,
                "tts_entities": tts_entities,
                "media_players": media_players,
                "moods": list(SPEECH_MOODS),
                "prefs": prefs,
            }
        )

    async def handle_speech_say(request: web.Request) -> web.Response:
        body = await _read_json_dict(request)
        if body is None:
            return web.json_response({"error": "Expected JSON object"}, status=400)
        message = str(body.get("message", "")).strip()
        if not message:
            return web.json_response({"error": "Message text is required"}, status=400)
        if len(message) > 800:
            return web.json_response({"error": "Message must be 800 characters or fewer"}, status=400)

        ha_cfg = _ha_api_base_and_headers()
        if not ha_cfg:
            return web.json_response(
                {"error": "Home Assistant API is unavailable (enable homeassistant_api in the add-on or use govee_h6870.speak in HA)"},
                status=503,
            )

        prefs = _load_speech_prefs()
        mood = str(body.get("mood") or prefs.get("mood") or "cheerful").strip().lower()
        if mood not in SPEECH_MOODS:
            mood = "cheerful"
        media_player = str(body.get("media_player_entity_id") or prefs.get("media_player_entity_id") or "").strip()
        tts_entity = str(body.get("tts_entity_id") or prefs.get("tts_entity_id") or "").strip()
        use_pre_announce = bool(body.get("use_pre_announce", prefs.get("use_pre_announce", False)))
        vol_ok, parsed_volume = _parse_volume_opt(body.get("announcement_volume"))
        if not vol_ok:
            return web.json_response({"error": "announcement_volume must be an integer between 0 and 100"}, status=400)

        if not media_player:
            return web.json_response({"error": "Select a speaker or Sync Group first"}, status=400)
        if not media_player.startswith("media_player."):
            return web.json_response({"error": "media_player_entity_id must start with media_player."}, status=400)
        if not tts_entity:
            return web.json_response({"error": "Select a Home Assistant TTS voice first"}, status=400)
        if not tts_entity.startswith("tts."):
            return web.json_response({"error": "tts_entity_id must start with tts."}, status=400)

        # Resolve target unified group or single device to arm speech mode
        target_id = str(body.get("target_id") or "").strip()
        target_obj: Any = None
        if target_id.startswith("group:"):
            target_obj = manager.groups.get(target_id[6:])
        elif target_id in manager.groups:
            target_obj = manager.groups[target_id]
        elif target_id in manager.devices:
            target_obj = manager.devices[target_id]
        elif manager.ordered_groups():
            target_obj = manager.ordered_groups()[0]
        elif manager.ordered_devices():
            target_obj = manager.ordered_devices()[0]

        ttl_s = max(18.0, min(90.0, len(message) * 0.14 + 14.0))
        speech_token: str | None = None
        if target_obj is not None:
            await asyncio.to_thread(target_obj.arm_speech, mood, ttl_s)
            ov = getattr(target_obj, "_speech_override", None)
            speech_token = ov.get("token") if isinstance(ov, dict) else None

        _save_speech_prefs(
            {
                "media_player_entity_id": media_player,
                "tts_entity_id": tts_entity,
                "mood": mood,
                "use_pre_announce": use_pre_announce,
            }
        )

        base, headers = ha_cfg
        method_used = "music_assistant.play_announcement"
        tts_url = ""
        played = False
        try:
            async with aiohttp.ClientSession() as sess:
                # 1. Generate audio URL via Home Assistant's TTS engine
                async with sess.post(
                    f"{base}/tts_get_url",
                    headers=headers,
                    json={"engine_id": tts_entity, "message": message},
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as tresp:
                    if tresp.status == 200:
                        tdata = await tresp.json()
                        tts_url = str(tdata.get("url") or "").strip()

                # 2. Prefer music_assistant.play_announcement so we can suppress the pre-announce chime
                if tts_url:
                    ma_payload: dict[str, Any] = {
                        "entity_id": media_player,
                        "url": tts_url,
                        "use_pre_announce": use_pre_announce,
                    }
                    if parsed_volume is not None:
                        ma_payload["announce_volume"] = parsed_volume
                    async with sess.post(
                        f"{base}/services/music_assistant/play_announcement",
                        headers=headers,
                        json=ma_payload,
                        timeout=aiohttp.ClientTimeout(total=95),
                    ) as mresp:
                        if mresp.status < 300:
                            played = True

                # 3. Clean fallback to standard tts.speak if MA service isn't available
                if not played:
                    method_used = "tts.speak"
                    async with sess.post(
                        f"{base}/services/tts/speak",
                        headers=headers,
                        json={
                            "entity_id": tts_entity,
                            "media_player_entity_id": media_player,
                            "message": message,
                        },
                        timeout=aiohttp.ClientTimeout(total=15),
                    ) as sresp:
                        if sresp.status >= 400:
                            err_txt = (await sresp.text()).strip()[:200]
                            raise RuntimeError(f"HA TTS failed (HTTP {sresp.status}): {err_txt}")
        except Exception as exc:
            if target_obj is not None:
                await asyncio.to_thread(target_obj.disarm_speech, token=speech_token)
            return web.json_response({"error": str(exc)}, status=502)

        if played and target_obj is not None:
            async def _delayed_disarm(obj: Any, tok: str | None) -> None:
                await asyncio.sleep(1.2)
                try:
                    await asyncio.to_thread(obj.disarm_speech, token=tok)
                except Exception:
                    pass

            asyncio.create_task(_delayed_disarm(target_obj, speech_token))

        return web.json_response(
            {
                "ok": True,
                "method": method_used,
                "mood": mood,
                "media_player_entity_id": media_player,
                "tts_entity_id": tts_entity,
            }
        )

    app.add_routes(
        [
            web.get("/", handle_index),
            web.get("/static/{filename}", handle_static),
            web.get("/ws", handle_ws),
            web.get("/ws/designer", handle_ws_designer),
            web.get("/ws/mapper", handle_ws_mapper),
            web.get("/api/info", handle_info),
            web.get("/api/scenes", handle_scenes),
            web.get("/api/presets", handle_presets_list),
            web.post("/api/presets", handle_presets_save),
            web.delete("/api/presets/{id}", handle_presets_delete),
            web.get("/api/devices", handle_devices),
            web.post("/api/devices", handle_add_device),
            web.post("/api/devices/reorder", handle_reorder_devices),
            web.patch("/api/devices/{id}", handle_update_device),
            web.delete("/api/devices/{id}", handle_delete_device),
            web.get("/api/groups", handle_groups),
            web.post("/api/groups", handle_create_group),
            web.patch("/api/groups/{id}", handle_update_group),
            web.delete("/api/groups/{id}", handle_delete_group),
            web.post("/api/groups/{id}/command", handle_group_command),
            web.post("/api/groups/{id}/speech/arm", handle_group_speech_arm),
            web.get("/api/groups/{id}/map", handle_group_map),
            web.get("/api/groups/{id}/xmodel", handle_group_xmodel),
            web.post("/api/groups/{id}/mapper/pattern", handle_group_mapper_pattern),
            web.post("/api/groups/{id}/mapper/capture", handle_group_mapper_capture),
            web.post("/api/groups/{id}/mapper/reset", handle_group_mapper_reset),
            web.post("/api/groups/{id}/mapper/solve", handle_group_mapper_solve),
            web.post("/api/discover", handle_discover),
            web.get("/api/sendspin", handle_sendspin),
            web.post("/api/sendspin", handle_sendspin),
            web.get("/api/speech/options", handle_speech_options),
            web.post("/api/speech/say", handle_speech_say),
            web.get("/api/devices/{id}/frame", handle_virtual_frame),
            web.post("/api/devices/{id}/command", handle_command),
            web.post("/api/devices/{id}/speech/arm", handle_device_speech_arm),
            web.get("/api/devices/{id}/map", handle_device_map),
            web.get("/api/devices/{id}/xmodel", handle_xmodel),
            web.post("/api/devices/{id}/mapper/pattern", handle_mapper_pattern),
            web.post("/api/devices/{id}/mapper/capture", handle_mapper_capture),
            web.post("/api/devices/{id}/mapper/reset", handle_mapper_reset),
            web.post("/api/devices/{id}/mapper/solve", handle_mapper_solve),
        ]
    )
    if wled.enabled:
        wled.attach_routes(app, include_root=False)
    return app


def main(argv: Sequence[str] | None = None) -> None:
    cfg = parse_cli_args(argv)
    _LOGGER.info(
        "Starting Govee H6870 Local Engine on http://%s:%d (data_dir=%s)",
        cfg.api_host,
        cfg.api_port,
        cfg.data_dir,
    )
    web.run_app(create_app(cfg), host=cfg.api_host, port=cfg.api_port, print=None)


if __name__ == "__main__":
    main()
