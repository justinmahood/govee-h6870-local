"""aiohttp HTTP + WebSocket API + HA Ingress Web UI server for the Govee H6870 Add-on."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from .. import __version__ as VERSION
from ..bridges.ddp import DdpArtnetReceiver
from ..bridges.sendspin import SendspinVisualizerBridge
from ..bridges.wled import WledBridge
from ..effects.audio import MUSIC_VISUALIZERS
from ..effects.spatial import STREAM_EFFECTS
from ..scenes.catalog import PALETTES
from .device_manager import DeviceManager

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
_LOGGER = logging.getLogger("h6870.server")

STATIC_DIR = Path(__file__).with_name("static")

KEY_MANAGER = web.AppKey("manager", DeviceManager)
KEY_DDP_RX = web.AppKey("ddp_rx", DdpArtnetReceiver)
KEY_SENDSPIN = web.AppKey("sendspin", SendspinVisualizerBridge)
KEY_WLED = web.AppKey("wled", WledBridge)
KEY_OPTIONS = web.AppKey("options", dict)


def load_options() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "api_port": int(os.environ.get("H6870_API_PORT", "8099")),
        "ddp_port": int(os.environ.get("H6870_DDP_PORT", "4048")),
        "artnet_port": int(os.environ.get("H6870_ARTNET_PORT", "6454")),
        "default_fps": int(os.environ.get("H6870_DEFAULT_FPS", "30")),
        "max_fps": int(os.environ.get("H6870_MAX_FPS", "50")),
        "auto_discover": os.environ.get("H6870_AUTO_DISCOVER", "true").lower() != "false",
        "sendspin_enabled": os.environ.get("H6870_SENDSPIN_ENABLED", "true").lower() != "false",
        "sendspin_url": os.environ.get("H6870_SENDSPIN_URL", "ws://localhost:8927/sendspin"),
        "sendspin_name": os.environ.get("H6870_SENDSPIN_NAME", "Christmas Tree Lights"),
        "sendspin_latency_ms": int(os.environ.get("H6870_SENDSPIN_LATENCY_MS", "0")),
        "wled_enabled": os.environ.get("H6870_WLED_ENABLED", "true").lower() != "false",
        "wled_port": int(os.environ.get("H6870_WLED_PORT", "80")),
        "wled_mdns": os.environ.get("H6870_WLED_MDNS", "true").lower() != "false",
        "wled_audiosync_port": int(os.environ.get("H6870_WLED_AUDIOSYNC_PORT", "11988")),
        "devices": [],
    }
    opt_path = Path(os.environ.get("H6870_OPTIONS_FILE", "/data/options.json"))
    if opt_path.is_file():
        try:
            loaded = json.loads(opt_path.read_text(encoding="utf-8"))
            defaults.update(loaded)
        except Exception as exc:
            _LOGGER.warning("Failed reading %s: %s", opt_path, exc)
    env_ip = os.environ.get("H6870_IP")
    if env_ip and not any(d.get("ip") == env_ip for d in defaults["devices"]):
        defaults["devices"].append({"ip": env_ip})
    return defaults


def create_app(options: dict[str, Any] | None = None, data_dir: Path | None = None) -> web.Application:
    opts = options if options is not None else load_options()
    default_data_dir = "/data" if Path("/data").is_dir() else "/tmp/h6870_data"
    ddir = data_dir if data_dir is not None else Path(os.environ.get("H6870_DATA_DIR", default_data_dir))

    manager = DeviceManager(opts, ddir)
    ddp_rx = DdpArtnetReceiver(
        manager,
        ddp_port=int(opts.get("ddp_port", 4048)),
        artnet_port=int(opts.get("artnet_port", 6454)),
    )
    sendspin = SendspinVisualizerBridge(
        manager=manager,
        url=str(opts.get("sendspin_url", "ws://localhost:8927/sendspin")),
        client_name=str(opts.get("sendspin_name", "Christmas Tree Lights")),
        data_dir=ddir,
        enabled=bool(opts.get("sendspin_enabled", True)),
        latency_ms=int(opts.get("sendspin_latency_ms", 0)),
    )
    wled = WledBridge(
        manager=manager,
        enabled=bool(opts.get("wled_enabled", True)),
        http_port=int(opts.get("wled_port", 80)),
        fallback_port=int(opts.get("api_port", 8099)),
        mdns_enabled=bool(opts.get("wled_mdns", True)),
        audiosync_port=int(opts.get("wled_audiosync_port", 11988)),
        ddp_port=int(opts.get("ddp_port", 4048)),
    )
    wled.set_sendspin_active_check(lambda: sendspin.streaming)

    app = web.Application()
    app[KEY_MANAGER] = manager
    app[KEY_DDP_RX] = ddp_rx
    app[KEY_SENDSPIN] = sendspin
    app[KEY_WLED] = wled
    app[KEY_OPTIONS] = opts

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
        manager.close_all()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    # ---------- Routes ----------

    async def handle_index(_req: web.Request) -> web.Response:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        return web.Response(text=html, content_type="text/html")

    async def handle_info(_req: web.Request) -> web.Response:
        return web.json_response(
            {
                "name": "Govee H6870 Local Engine",
                "version": VERSION,
                "ddp_port": int(opts.get("ddp_port", 4048)),
                "artnet_port": int(opts.get("artnet_port", 6454)),
                "stream_effects": list(STREAM_EFFECTS.keys()),
                "music_visualizers": MUSIC_VISUALIZERS,
                "palettes": list(PALETTES.keys()),
                "favorite_scenes": manager.catalog.favorite_labels(),
                "scene_count": len(manager.catalog.scenes),
                "sendspin": sendspin.status_dict(),
                "wled": wled.status_dict(),
                "devices": manager.list_devices(),
            }
        )

    async def handle_scenes(_req: web.Request) -> web.Response:
        return web.json_response({"scenes": manager.catalog.summary_list()})

    async def handle_devices(_req: web.Request) -> web.Response:
        return web.json_response({"devices": manager.list_devices()})

    async def handle_discover(_req: web.Request) -> web.Response:
        devs = await asyncio.to_thread(manager.run_discovery)
        return web.json_response({"devices": devs})

    async def handle_add_device(req: web.Request) -> web.Response:
        body = await req.json()
        ip = str(body.get("ip", "")).strip()
        if not ip:
            return web.json_response({"error": "ip is required"}, status=400)
        dev = await asyncio.to_thread(
            manager._add_device,
            ip,
            body.get("device_id"),
            body.get("name"),
            str(body.get("sku", "H6870")),
        )
        return web.json_response({"device": dev.to_dict(), "devices": manager.list_devices()})

    async def handle_command(req: web.Request) -> web.Response:
        dev_id = req.match_info["id"]
        dev = manager.devices.get(dev_id)
        if not dev:
            return web.json_response({"error": f"Unknown device {dev_id}"}, status=404)
        body = await req.json()
        try:
            state = await asyncio.to_thread(dev.apply_command, body)
            return web.json_response({"device": state})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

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
        await asyncio.to_thread(
            dev.mapper_show_pattern,
            str(body.get("mode", "off")),
            int(body.get("k", 0)),
            bool(body.get("arm", False)),
        )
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
            dev.mapper_clear_saved()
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
            manager.broadcast_sendspin_status(sendspin.status_dict())
        return web.json_response({"sendspin": sendspin.status_dict()})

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
                    "devices": manager.list_devices(),
                    "palettes": list(PALETTES.keys()),
                    "stream_effects": list(STREAM_EFFECTS.keys()),
                    "music_visualizers": MUSIC_VISUALIZERS,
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
                            continue
                        if payload.get("type") == "command":
                            dev = manager.devices.get(payload.get("device_id", ""))
                            if dev:
                                try:
                                    await asyncio.to_thread(dev.apply_command, payload.get("data", {}))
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

    app.add_routes(
        [
            web.get("/", handle_index),
            web.get("/ws", handle_ws),
            web.get("/api/info", handle_info),
            web.get("/api/scenes", handle_scenes),
            web.get("/api/devices", handle_devices),
            web.post("/api/devices", handle_add_device),
            web.post("/api/discover", handle_discover),
            web.get("/api/sendspin", handle_sendspin),
            web.post("/api/sendspin", handle_sendspin),
            web.post("/api/devices/{id}/command", handle_command),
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


def main() -> None:
    opts = load_options()
    port = int(opts.get("api_port", 8099))
    _LOGGER.info("Starting Govee H6870 Local Engine on http://0.0.0.0:%d", port)
    web.run_app(create_app(opts), host="0.0.0.0", port=port, print=None)


if __name__ == "__main__":
    main()
