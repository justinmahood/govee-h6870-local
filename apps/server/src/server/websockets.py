"""WebSocket sessions for state, Designer previews and live calibration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
import json
import logging
from typing import Any

import aiohttp
from aiohttp import WSMsgType, web

from .._async import drain
from ..bridges import BridgeServices
from ..engine import DesignerFrame, EngineNotRunningError, EngineRuntime, DisplayCommandError, LiveCalibrationSession
from .catalog import catalog_fields

_LOGGER = logging.getLogger("wavefront.server")


def _unknown_target_field(payload: dict[str, Any]) -> bool:
    # Never route a stale client's selection to a previous or default light.
    return any(key.endswith("_id") and key not in ("display_id", "device_id") for key in payload)


def _designer_changes(runtime: EngineRuntime, payload: dict[str, Any]) -> dict[str, Any]:
    changes = {key: payload[key] for key in ("preset", "audio_mode", "bpm", "manual", "paused", "speed")
               if key in payload}
    if "send_to_tree" in payload:
        changes["live_output"] = payload["send_to_tree"]
    if _unknown_target_field(payload):
        changes["target"] = None
    elif "display_id" in payload:
        try:
            changes["target"] = runtime.display_target(payload["display_id"])
        except KeyError:
            # Detach the previous target even when a stale client also sends a device.
            changes["target"] = None
    elif "device_id" in payload:
        device_id = payload["device_id"]
        if not isinstance(device_id, str):
            raise ValueError("Expected a device ID")
        changes["target"] = runtime.devices.get(device_id) if device_id else next(iter(runtime.devices.values()), None)
    return changes


def attach_websockets(app: web.Application, runtime: EngineRuntime, bridges: BridgeServices) -> None:
    """Register the three sessions and drain this application's sockets on shutdown."""
    # aiohttp waits for request handlers before running cleanup_ctx. Give live
    # clients a close frame first so they can release their subscriptions/leases.
    sockets: set[web.WebSocketResponse] = set()
    shutting_down = False

    async def close_sockets(_app: web.Application) -> None:
        nonlocal shutting_down
        shutting_down = True
        # Handlers remove themselves from the set as their connections close.
        pending = list(sockets)
        results = await asyncio.gather(
            *(ws.close(code=aiohttp.WSCloseCode.GOING_AWAY) for ws in pending),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                _LOGGER.warning("WebSocket close failed during shutdown", exc_info=result)

    app.on_shutdown.append(close_sockets)

    def websocket(
        session: Callable[[web.WebSocketResponse], Awaitable[None]],
    ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def handle(req: web.Request) -> web.StreamResponse:
            # Standalone hosts may not install the full application's middleware.
            if not runtime.running:
                return web.json_response({"error": "The engine is not running"}, status=503)
            if shutting_down:
                return web.json_response({"error": "The server is shutting down"}, status=503)
            ws = web.WebSocketResponse(heartbeat=30.0)
            await ws.prepare(req)
            sockets.add(ws)
            try:
                if shutting_down or not runtime.running:
                    await ws.close(code=aiohttp.WSCloseCode.GOING_AWAY)
                else:
                    await session(ws)
            except EngineNotRunningError:
                # Shutdown raced the initial snapshot after the HTTP upgrade.
                await ws.close(code=aiohttp.WSCloseCode.GOING_AWAY)
            finally:
                sockets.discard(ws)
            return ws

        return handle

    @websocket
    async def handle_ws_designer(ws: web.WebSocketResponse) -> None:
        """Translate browser controls and relay packed RGB frames and audio meters."""
        send_lock = asyncio.Lock()

        async def send_frame(frame: DesignerFrame, index: int) -> None:
            async with send_lock:
                if frame.output_disabled:
                    message = ("Turn on the display to send live frames."
                               if frame.output_disabled == "off" else "Select an available display.")
                    await ws.send_json({"type": "tree_output", "enabled": False, "message": message})
                await ws.send_bytes(bytes(channel for rgb in frame.pixels for channel in rgb))
                if index % 3 == 0:
                    audio = frame.audio
                    await ws.send_json({
                        "type": "meter",
                        "loudness": round(audio.loudness, 3),
                        "bass": round(audio.bass, 3),
                        "mids": round(audio.mids, 3),
                        "highs": round(audio.highs, 3),
                        "peak": round(audio.peak_flash, 3),
                        "downbeat": round(audio.downbeat_flash, 3),
                        "live_source": frame.audio_source,
                    })

        async with runtime.designer(live_audio=bridges.live_audio) as preview:
            await preview.configure({"target": next(iter(runtime.devices.values()), None)})

            async def relay() -> None:
                index = 0
                try:
                    async for frame in preview.frames():
                        if ws.closed:
                            return
                        index += 1
                        try:
                            await send_frame(frame, index)
                        except ConnectionError:
                            break
                except EngineNotRunningError:
                    pass
                except Exception:
                    _LOGGER.exception("Designer preview failed")
                    await ws.close(code=aiohttp.WSCloseCode.INTERNAL_ERROR)
                    return
                # Wake a reader waiting for commands when the runtime stops.
                await ws.close(code=aiohttp.WSCloseCode.GOING_AWAY)

            sender = asyncio.create_task(relay(), name="designer-preview")
            try:
                async for msg in ws:
                    if msg.type == WSMsgType.ERROR:
                        break
                    if msg.type != WSMsgType.TEXT:
                        continue
                    try:
                        payload = json.loads(msg.data)
                        if not isinstance(payload, dict):
                            raise ValueError("Expected a Designer command object")
                        operation = payload.get("type", "config")
                        if operation == "tap_beat":
                            preview.tap_beat()
                        elif operation == "tap_downbeat":
                            preview.tap_downbeat()
                        elif operation == "config":
                            await preview.configure(_designer_changes(runtime, payload))
                    except (ValueError, RecursionError) as exc:
                        async with send_lock:
                            await ws.send_json({"type": "error", "message": str(exc)})
            except ConnectionError:
                return
            finally:
                sender.cancel()
                await drain(asyncio.gather(sender, return_exceptions=True))

    @websocket
    async def handle_ws_mapper(ws: web.WebSocketResponse) -> None:
        """Translate browser messages and relay one runtime scan at a time."""
        send_lock = asyncio.Lock()

        async def send(message: dict[str, Any]) -> None:
            async with send_lock:
                # A cancelled relay must finish a frame already using the
                # socket's compression state before the next reply starts.
                await drain(ws.send_json(message))

        async def relay(session: LiveCalibrationSession) -> None:
            try:
                async for event in session.events():
                    if not runtime.running or ws.closed:
                        break
                    await send(event)
            except ConnectionError:
                await ws.close()
            if not runtime.running:
                await ws.close(code=aiohttp.WSCloseCode.GOING_AWAY)

        async def stop_relay(task: asyncio.Task[None]) -> None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        async def finish(session: LiveCalibrationSession) -> dict[str, Any]:
            try:
                return {"type": session.result_type, "map": await session.finish()}
            except EngineNotRunningError:
                raise
            except asyncio.CancelledError as exc:
                # Shutdown may cancel the solver without cancelling this
                # handler. Let the WebSocket wrapper close after cleanup.
                task = asyncio.current_task()
                if not runtime.running and task is not None and not task.cancelling():
                    raise EngineNotRunningError("The engine is not running") from exc
                raise
            except KeyError:
                return {"type": "error", "message": "Calibration target has been removed."}
            except Exception as exc:
                return {"type": "error", "message": str(exc)}

        try:
            scan: LiveCalibrationSession | None = None
            async with AsyncExitStack() as current:
                async for msg in ws:
                    if msg.type == WSMsgType.ERROR:
                        break
                    if msg.type != WSMsgType.TEXT:
                        continue
                    try:
                        payload = json.loads(msg.data)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    operation = payload.get("type")
                    try:
                        if operation in ("start", "start_fixtures", "start_space_scan"):
                            await current.aclose()
                            scan = None
                            slot_ms = payload.get("slot_ms", 185)
                            if operation == "start_space_scan":
                                context = runtime.space_scan(
                                    payload.get("space_id"), revision=payload.get("revision"),
                                    reference=payload.get("reference"), height_m=payload.get("height_m"), slot_ms=slot_ms,
                                )
                            else:
                                if _unknown_target_field(payload):
                                    raise KeyError("Unknown scan target")
                                if "display_id" in payload:
                                    target = runtime.display_target(payload["display_id"])
                                else:
                                    target = runtime.devices[str(payload.get("device_id") or "")]
                                context = (target.fixture_scan(revision=payload.get("revision"), slot_ms=slot_ms)
                                           if operation == "start_fixtures" else target.live_calibration(slot_ms=slot_ms))
                            scan = await current.enter_async_context(context)
                            await send({"type": "started", **scan.info})
                            sender = asyncio.create_task(relay(scan), name="live-mapper-events")
                            current.push_async_callback(stop_relay, sender)
                        elif operation == "cancel":
                            await current.aclose()
                            scan = None
                            await send({"type": "cancelled"})
                        elif operation == "finish":
                            if scan is None:
                                raise ValueError("No active scan session.")
                            try:
                                reply = await finish(scan)
                            finally:
                                await current.aclose()
                                scan = None
                            await send(reply)
                        elif operation == "set_speed" and scan is not None:
                            scan.set_speed(payload.get("slot_ms"))
                        elif operation == "keyframe" and scan is not None:
                            progress = scan.submit_keyframe(
                                payload.get("points"), aspect=payload.get("aspect", 4 / 3), burst=payload.get("burst"),
                            )
                            if progress is not None:
                                await send({"type": "keyframe_ack", **progress})
                    except KeyError:
                        message = ("Saved space not found." if operation == "start_space_scan"
                                   else "Select a strand or display first.")
                        await send({"type": "error", "message": message})
                    except ConnectionError:
                        raise
                    except (ValueError, OSError) as exc:
                        await send({"type": "error", "message": str(exc)})
        except ConnectionError:
            # The peer can disappear during any reply, including an error.
            return

    @websocket
    async def handle_ws(ws: web.WebSocketResponse) -> None:
        command_fields = {
            "command": ("device_id", "device:"),
            "display_command": ("display_id", ""),
        }
        # Compression and transport draining may yield mid-frame. Serialize
        # pushes and replies, but never wait for this lock to close the socket.
        send_lock = asyncio.Lock()

        async def send_json(message: dict[str, Any]) -> None:
            async with send_lock:
                await ws.send_json(message)

        # Discovery and in-place layout edits can arrive as single light
        # updates. Ordinary frame and level changes need no catalog reads.
        layouts: dict[str, tuple] = {}

        def layout_changed(row: dict[str, Any]) -> bool:
            layout = (row.get("name"), row.get("member_ids"), row.get("arrangement"),
                      row.get("layout_revision"), row.get("reverse"), row.get("turns"), row.get("top_down"))
            changed = layouts.get(row["id"]) != layout
            layouts[row["id"]] = layout
            return changed

        async def send_update(event: dict[str, Any]) -> None:
            if event["type"] in ("snapshot", "live_displays_update"):
                scope = event.get("scope")
                for key in list(layouts):
                    if not scope or key.startswith("device:" if scope == "device" else "display:"):
                        del layouts[key]
                for row in event["live_displays"]:
                    layout_changed(row)
            if event["type"] == "snapshot":
                # Both initial and recovery snapshots need the full host metadata.
                event = {**event, **await catalog_fields(runtime, all_scenes=True), **bridges.status()}
                if not runtime.running:
                    raise EngineNotRunningError("The engine is not running")
            elif (event["type"] in ("live_displays_update", "displays_update", "spaces_update", "space_tuning_update")
                  or (event["type"] == "live_display_update" and layout_changed(event["display"]))):
                event = {**event, "light_targets": await runtime.light_targets()}
            await send_json(event)

        async with runtime.events() as events:
            # Never let a command reply overtake the first snapshot.
            initial = await anext(events, None)
            if initial is None:
                raise EngineNotRunningError("The engine is not running")
            try:
                await send_update(initial)
            except ConnectionError:
                return

            async def sender() -> None:
                try:
                    async for event in events:
                        await send_update(event)
                except (ConnectionError, EngineNotRunningError):
                    pass
                # Wake the receiver if the engine ends or the writer disconnects.
                code = aiohttp.WSCloseCode.OK if runtime.running else aiohttp.WSCloseCode.GOING_AWAY
                await ws.close(code=code)

            async with asyncio.TaskGroup() as tasks:
                send_task = tasks.create_task(sender(), name="strand-ws-updates")
                try:
                    async for msg in ws:
                        if msg.type == WSMsgType.TEXT:
                            try:
                                payload = json.loads(msg.data)
                            except (json.JSONDecodeError, RecursionError):
                                await send_json({"type": "error", "message": "Invalid JSON"})
                                continue
                            if not isinstance(payload, dict):
                                await send_json({"type": "error", "message": "Expected a JSON object"})
                                continue
                            command = payload.get("type")
                            if isinstance(command, str) and command in command_fields:
                                field, prefix = command_fields[command]
                                target_id = payload.get(field)
                                try:
                                    if not isinstance(target_id, str):
                                        raise KeyError(target_id)
                                    target = runtime.display_target(prefix + target_id)
                                    data = payload.get("data")
                                    if not isinstance(data, dict):
                                        raise ValueError("A light command must be a JSON object")
                                    await target.command(data)
                                except EngineNotRunningError as exc:
                                    await send_json({"type": "error", "message": str(exc)})
                                    break
                                except KeyError:
                                    await send_json({"type": "error", "message": "Unknown command target"})
                                except DisplayCommandError as exc:
                                    await send_json({
                                        "type": "error", "message": str(exc),
                                        field: target_id, **exc.details(),
                                    })
                                except Exception as exc:
                                    await send_json({"type": "error", "message": str(exc)})
                            elif payload.get("type") == "ping":
                                await send_json({"type": "pong"})
                            else:
                                await send_json({"type": "error", "message": "Unknown command"})
                        elif msg.type == WSMsgType.ERROR:
                            break
                except ConnectionError:
                    # A peer or the sender may close while a command is in flight.
                    pass
                finally:
                    send_task.cancel()

    app.add_routes([
        web.get("/ws", handle_ws),
        web.get("/ws/designer", handle_ws_designer),
        web.get("/ws/mapper", handle_ws_mapper),
    ])
