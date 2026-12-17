"""Compose the runtime, input bridges, HTTP API and browser application."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import errno
from importlib import import_module
import logging
import os
from pathlib import Path
from uuid import uuid4
from typing import Any, Mapping, Sequence

from aiohttp import web

from .._async import drain
from ..bridges import BridgeConfig, BridgeServices, DdpArtnetReceiver, SendspinVisualizerBridge, WledBridge
from ..bridges.ha_speech import HomeAssistantSpeech, PlaybackError, SpeechUnavailable
from ..engine import (
    live_display,
    CalibrationConflictError, DeviceManager, DriverRegistry, EngineConfig, EngineNotRunningError, EngineRuntime,
    DisplayCommandError, LayoutConflictError, RuntimeTarget, parse_cli_args, validate_device_entry,
)
from ..engine.config import env_key
from ..rendering.audio import SPEECH_MOODS
from ..rendering.composer import STARTER_TEMPLATES, designer_schema_dict
from .catalog import catalog_fields, driver_catalog
from .ui import attach_ui
from .websockets import attach_websockets

_LOGGER = logging.getLogger("wavefront.server")

_ANNOUNCEMENT_TAIL = 1.2

KEY_RUNTIME = web.AppKey("runtime", EngineRuntime)
KEY_MANAGER = web.AppKey("manager", DeviceManager)
KEY_DDP_RX = web.AppKey("ddp_rx", DdpArtnetReceiver)
KEY_SENDSPIN = web.AppKey("sendspin", SendspinVisualizerBridge)
KEY_WLED = web.AppKey("wled", WledBridge)
KEY_HA_SPEECH = web.AppKey("ha_speech", HomeAssistantSpeech)
KEY_CONFIG = web.AppKey("config", EngineConfig)
KEY_OPTIONS = web.AppKey("options", dict)


def load_options() -> dict[str, Any]:
    """Return engine options as a plain dict (thin wrapper around ``EngineConfig.from_sources``)."""
    return EngineConfig.from_sources().to_dict()


@web.middleware
async def runtime_errors(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """Only translate the runtime's lifecycle error. Driver and loop errors are distinct."""
    try:
        return await handler(request)
    except EngineNotRunningError as exc:
        return web.json_response({"error": str(exc)}, status=503)


async def _json_object(request: web.Request, *, allow_empty: bool = False) -> dict[str, Any]:
    runtime = request.app[KEY_RUNTIME]
    if not runtime.running:
        raise EngineNotRunningError("The engine is not running")
    try:
        # read() caches the bytes for json(), including chunked requests.
        body = {} if allow_empty and not await request.read() else await request.json()
    except (ValueError, LookupError, RecursionError) as exc:
        raise ValueError("Invalid JSON body") from exc
    if not runtime.running:
        raise EngineNotRunningError("The engine is not running")
    if not isinstance(body, dict):
        raise ValueError("JSON object expected")
    return body


def _os_error_reason(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno, type(exc).__name__) if isinstance(exc.errno, int) else type(exc).__name__


def _registration_error(message: str, exc: OSError) -> web.Response:
    # Driver exception text can contain private registration options or file paths.
    _LOGGER.warning("%s (%s)", message, _os_error_reason(exc))
    return web.json_response({"error": message}, status=502)


async def _device_response(target: RuntimeTarget, *, created: bool = False) -> web.Response:
    # The write already succeeded. Distinguish a lost follow-up read from
    # rejecting the original request, so clients know to refresh before retrying.
    try:
        rows = await target.inventory()
    except KeyError:
        when = "during registration" if created else "after update"
        return web.json_response({"error": f"Device removed {when}"}, status=404)
    except EngineNotRunningError:
        return web.json_response(
            {"error": "Device saved before shutdown. Refresh the inventory after restart."}, status=503,
        )
    current = next(row for row in rows if row["id"] == target.id)
    return web.json_response({"device": current, "devices": rows})


async def _command_body(request: web.Request) -> Any:
    try:
        return await request.json()
    except LookupError as exc:
        raise ValueError("Invalid request encoding") from exc
    except RecursionError as exc:
        raise ValueError("Light command is nested too deeply") from exc


def _speech_target(runtime: EngineRuntime, target_id: str) -> RuntimeTarget | None:
    if target_id:
        return runtime.display_target(target_id)
    displays = runtime.live_displays
    return next((d for key, d in displays.items() if key.startswith("display:")), next(iter(displays.values()), None))


async def _release_announcement(target: RuntimeTarget, token: str) -> None:
    try:
        await target.disarm_speech(token=token)
    except (KeyError, EngineNotRunningError):
        pass  # The original registration is gone.
    except Exception:
        _LOGGER.exception("Could not release speech on %s", target.id)


async def _arm_announcement(target: RuntimeTarget, mood: str, ttl_s: float) -> str:
    # A cancelled worker can still arm the lights. Keep its token for cleanup.
    arm = asyncio.create_task(target.arm_speech(mood, ttl_s))
    try:
        return (await drain(arm))["token"]
    except asyncio.CancelledError:
        if not arm.cancelled():
            await drain(_release_announcement(target, arm.result()["token"]))
        raise


async def _delayed_disarm(target: RuntimeTarget, token: str, stopping: asyncio.Event) -> None:
    try:
        await asyncio.wait_for(stopping.wait(), _ANNOUNCEMENT_TAIL)
    except TimeoutError:
        pass
    finally:
        await _release_announcement(target, token)


def create_app(
    options: EngineConfig | Mapping[str, Any] | None = None,
    data_dir: Path | None = None,
    *,
    drivers: DriverRegistry | None = None,
) -> web.Application:
    """Build an app with a snapshot of the host's drivers. The app owns their lifecycle."""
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

    runtime = EngineRuntime(cfg.runtime_config(), drivers=drivers)
    bridges = BridgeServices(runtime, BridgeConfig.from_engine_config(cfg), publish_targets=True)
    sendspin = bridges.sendspin

    app = web.Application(middlewares=[runtime_errors])
    app[KEY_RUNTIME] = runtime
    # Keep the original app keys for hosts that inspect the underlying manager.
    app[KEY_MANAGER] = runtime.manager
    app[KEY_OPTIONS] = cfg.to_dict()
    app[KEY_DDP_RX] = bridges.ddp
    app[KEY_SENDSPIN] = sendspin
    app[KEY_WLED] = bridges.wled
    app[KEY_CONFIG] = cfg

    speech = HomeAssistantSpeech(cfg.data_dir)
    app[KEY_HA_SPEECH] = speech
    speech_tasks: set[asyncio.Task[None]] = set()
    speech_stopping = asyncio.Event()

    async def lifecycle(_app):
        async with runtime, bridges.running(), speech.running():
            try:
                yield
            finally:
                # A task cancelled before its first step never enters its finally block.
                speech_stopping.set()
                await drain(asyncio.gather(*speech_tasks, return_exceptions=True))

    app.cleanup_ctx.append(lifecycle)

    # ---------- Routes ----------

    attach_ui(app)
    attach_websockets(app, runtime, bridges)

    async def handle_info(_req: web.Request) -> web.Response:
        metadata = {
            "name": "Wavefront Engine",
            "ddp_port": bridges.ddp.ddp_port,
            "artnet_port": bridges.ddp.artnet_port,
            **await catalog_fields(runtime, all_scenes=False),
            "speech_moods": list(SPEECH_MOODS),
            "ha_speech_available": await speech.available(),
            **bridges.status(),
        }
        snapshot = await runtime.snapshot()
        return web.json_response({**metadata, **snapshot})

    async def handle_scenes(_req: web.Request) -> web.Response:
        catalog = await runtime.scene_catalog()
        return web.json_response({"scenes": catalog["scenes"]})

    async def handle_drivers(_req: web.Request) -> web.Response:
        return web.json_response({"drivers": driver_catalog(runtime)})

    async def handle_devices(_req: web.Request) -> web.Response:
        return web.json_response(await runtime.light_inventory())

    async def handle_candidates(req: web.Request) -> web.Response:
        try:
            candidates = await runtime.driver_candidates(req.match_info["driver"])
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            return _registration_error("Could not list lights", exc)
        return web.json_response({"candidates": candidates}, headers={"Cache-Control": "no-store"})

    async def handle_discover(req: web.Request) -> web.Response:
        try:
            body = await _json_object(req, allow_empty=True)
            if body.keys() - {"driver"} or ("driver" in body and not isinstance(body["driver"], str)):
                raise ValueError("Expected an optional driver name")
            devices = await runtime.discover(driver=body.get("driver"))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            return _registration_error("Could not register discovered device", exc)
        return web.json_response({"devices": devices})

    async def handle_add_device(req: web.Request) -> web.Response:
        try:
            body = await _json_object(req)
            driver = body.get("driver", "h6870")
            if driver == "h6870":
                if not any(item.name == driver for item in runtime.drivers):
                    raise ValueError(f"Unknown device driver: {driver!r}")
                # The HTTP API identifies LAN devices by address. Its optional
                # ID is a suggestion and cannot change a hardware identity.
                _, address = validate_device_entry(body)
                target = await runtime.add_lan_address(
                    address, suggested_id=body.get("device_id"), name=body.get("name"),
                    sku=body.get("sku", "H6870"),
                )
            else:
                if driver == "virtual":
                    body.setdefault("device_id", f"virtual_{uuid4().hex}")
                target = await runtime.add_device(body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            return _registration_error("Could not open or save device", exc)
        return await _device_response(target, created=True)

    async def handle_virtual_frame(req: web.Request) -> web.Response:
        try:
            dev = runtime.devices[req.match_info["id"]]
            if not dev.is_virtual:
                return web.json_response({"error": "Virtual device not found"}, status=404)
            pixels = await dev.virtual_frame()
        except (KeyError, ValueError):
            return web.json_response({"error": "Virtual device not found"}, status=404)
        return web.json_response({"id": dev.id, "pixels": pixels}, headers={"Cache-Control": "no-store"})

    def live_kind(req: web.Request) -> str:
        return "device" if "kind" in req.match_info else "display"

    def live_target(req: web.Request) -> RuntimeTarget:
        key = req.match_info["id"]
        if live_kind(req) == "device":
            key = "device:" + key
        return runtime.display_target(key)

    async def handle_map(req: web.Request) -> web.Response:
        kind = live_kind(req)
        try:
            layout = await live_target(req).map_info()
        except KeyError:
            return web.json_response({"error": f"{kind.title()} not found"}, status=404)
        return web.json_response(layout)

    async def handle_scan_replay(req: web.Request) -> web.Response:
        try:
            replay = await live_target(req).calibration_replay()
        except KeyError:
            return web.json_response({"error": "No live scan replay available for this target."}, status=404)
        except (ValueError, OSError):
            return web.json_response({"error": "Cannot read a compatible scan for this layout."}, status=409)
        return web.json_response(replay, headers={
            "Content-Disposition": 'attachment; filename="live-scan.json"',
            "Cache-Control": "no-store",
        })

    async def handle_xmodel(req: web.Request) -> web.Response:
        kind = live_kind(req)
        try:
            target = live_target(req)
            xml = await target.export_xmodel()
        except KeyError:
            return web.Response(status=404, text=f"{kind.title()} not found")
        suffix = "3d" if target.display_id.startswith("device:") else "unified_3d"
        return web.Response(
            text=xml,
            content_type="application/xml",
            headers={"Content-Disposition": f'attachment; filename="{target.id}_{suffix}.xmodel"'},
        )

    async def handle_edit_device(req: web.Request) -> web.Response:
        target_id = req.match_info["id"]
        try:
            target = runtime.devices[target_id]
            if req.method == "DELETE":
                return web.json_response({"deleted": target_id, "devices": await target.remove()})
            await target.update_config(await _json_object(req))
        except KeyError:
            return web.json_response({"error": f"Unknown device {target_id}"}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return await _device_response(target)

    async def handle_reorder_devices(req: web.Request) -> web.Response:
        try:
            body = await _json_object(req)
            ids = body.get("device_ids")
            if not isinstance(ids, list):
                raise ValueError("device_ids list is required")
            return web.json_response({"devices": await runtime.reorder_devices(ids)})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    # Only one clip uses a worker at a time, independently of live output.
    preview_slot = asyncio.Semaphore(1)

    def audio_sources() -> list[str]:
        return ["sendspin"] if sendspin.enabled and sendspin.url else []

    def input_catalog() -> dict:
        return {"audio_sources": audio_sources(), "input_providers": runtime.audio_providers()}

    async def handle_displays(req: web.Request) -> web.Response:
        try:
            if req.method in ("GET", "HEAD"):
                if "id" in req.match_info:
                    async with preview_slot:
                        revision = req.query.get("revision")
                        catalog = await runtime.display_catalog()
                        if catalog["revision"] != revision:
                            raise LayoutConflictError("Displays or outputs changed. Reload before previewing.")
                        plan = await runtime.compile_displays([req.match_info["id"]])
                        if plan.revision != revision:
                            raise LayoutConflictError("Displays or outputs changed. Reload before previewing.")
                        clip = await drain(asyncio.to_thread(plan.preview, req.query.get("effect", "")))
                    return web.Response(body=clip, content_type="application/octet-stream",
                                        headers={"Cache-Control": "no-store"})
                return web.json_response({**await runtime.display_catalog(), **input_catalog()})
            body = await _json_object(req)
            revision = body.pop("revision", None)
            if req.method == "DELETE":
                if body:
                    raise ValueError("Expected only the display catalog revision")
                result = await runtime.delete_display(req.match_info["id"], revision=revision)
            else:
                result = await runtime.save_display(body, revision=revision, display_id=req.match_info.get("id"))
            return web.json_response({**result, **input_catalog()},
                                     status=201 if req.method == "POST" else 200)
        except KeyError:
            return web.json_response({"error": "Display not found"}, status=404)
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            _LOGGER.warning("Display catalog %s failed (%s)", req.method, _os_error_reason(exc))
            return web.json_response({"error": "Could not read or save the display catalog"}, status=500)

    async def handle_take_control(req: web.Request) -> web.Response:
        try:
            body = await _json_object(req)
            if body.keys() != {"target_id", "control_session_id", "if_control"}:
                raise ValueError("Expected a target, control session and guard")
            return web.json_response(await runtime.take_control(**body), headers={"Cache-Control": "no-store"})
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_stop_effects(req: web.Request) -> web.Response:
        try:
            body = await _json_object(req)
            if body.keys() != {"targets"}:
                raise ValueError("Expected a list of guarded targets")
            return web.json_response({"results": await runtime.stop_effects(body["targets"])})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_selection_command(req: web.Request) -> web.Response:
        display = req.match_info.route.name == "display-command"
        try:
            body = await _json_object(req)
            revision = body.pop("revision", None)
            if not display and req.method == "PATCH":
                settings = await runtime.tune_space(req.match_info["id"], body, revision=revision)
                return web.json_response(settings, headers={"Cache-Control": "no-store"})
            command = runtime.command_display if display else runtime.command_space
            members = await command(req.match_info["id"], body, revision=revision)
            return web.json_response({"members": members}, headers={"Cache-Control": "no-store"})
        except KeyError:
            error = "Display not found" if display else "Saved space not found"
            return web.json_response({"error": error}, status=404)
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except DisplayCommandError as exc:
            return web.json_response({"error": str(exc), **exc.details()}, status=502)
        except OSError:
            return web.json_response({"error": "Could not read the layout"}, status=500)

    async def _handle_playback(req: web.Request, *, playback: bool) -> web.Response:
        """Validate playback and previews for displays, spaces and temporary selections."""
        uncached = {"Cache-Control": "no-store"}
        display_id = req.match_info.get("id")
        try:
            if req.method in ("GET", "HEAD"):
                return web.json_response(await runtime.playback_status(), headers=uncached)
            body = await _json_object(req)
            if req.method == "DELETE":
                if body.keys() != {"session_id"}:
                    raise ValueError("Expected only the playback session ID")
                return web.json_response(await runtime.stop_playback(body["session_id"]), headers=uncached)
            editing_inputs = req.method == "PATCH" and "inputs" in body
            inputs = body.pop("inputs", {})
            if not isinstance(inputs, dict):
                raise ValueError("Provide a binding object")
            runtime.resolve_audio(inputs)
            if editing_inputs:
                if body.keys() != {"session_id", "if_control"} or not isinstance(body["if_control"], str):
                    raise ValueError("Specify the session and input guard")
                session = await runtime.update_inputs(body["session_id"], inputs=inputs, if_control=body["if_control"])
                return web.json_response(session, headers=uncached)
            effect = body.pop("effect", None)
            if inputs and not effect:
                raise ValueError("Bind inputs to an effect")
            if "style" in body and (not isinstance(body["style"], dict) or not effect):
                raise ValueError("Provide an effect and style object")
            style = body.pop("style", None)
            if req.method == "PATCH":
                if not isinstance(effect, str) or body.keys() - {"session_id", "speed_mps"}:
                    raise ValueError("Specify a session and animation settings")
                if not isinstance(body.get("session_id"), str) or body.get("speed_mps", 1) is None:
                    raise ValueError("Invalid animation settings")
                session = await runtime.update_animation(body["session_id"], effect=effect,
                                                         speed_mps=body.get("speed_mps"), style=style)
                return web.json_response(session, headers=uncached)
            revision = body.pop("revision", None)
            if not isinstance(revision, str) or not revision:
                raise ValueError("Provide the catalog revision")
            if playback and not isinstance(effect, str):
                raise ValueError("Choose an effect for playback")
            if "speed_mps" in body and (not effect or body["speed_mps"] is None):
                raise ValueError("Specify a numeric speed with a wave or pulse")
            speed = body.pop("speed_mps", None)
            origin = None
            if "origin_id" in body:
                origin = body.pop("origin_id")
                if not effect or not isinstance(origin, str):
                    raise ValueError("Specify a pulse effect and an origin display ID")
            audio_source = None
            if playback and "audio_source" in body:
                audio_source = body.pop("audio_source")
                if audio_source != "sendspin":
                    raise ValueError("Choose Sendspin for spatial music playback")
                if audio_source not in audio_sources():
                    raise LayoutConflictError("Enable Sendspin and configure its server URL first")
            blackout = body.pop("blackout_unselected", False) if playback else False
            if display_id is not None:
                if body:
                    raise ValueError("Use only the display in the URL and playback settings")
                selection = display_id
                compile_plan, start = runtime.compile_display, runtime.start_display
            else:
                selection = body
                if "space_id" in body:
                    if len(body) != 1 or not isinstance(body["space_id"], str):
                        raise ValueError("Choose a saved space or a temporary selection")
                    selection = body["space_id"]
                compile_plan, start = runtime.compile_space, runtime.start_space
            if playback:
                session = await start(selection, revision=revision, effect=effect, speed_mps=speed,
                                      origin_id=origin, audio_source=audio_source, blackout_unselected=blackout,
                                      style=style, inputs=inputs or None)
                return web.json_response(session, status=202, headers=uncached)
            async with preview_slot:
                plan = await compile_plan(selection, revision=revision)
                if effect is None:
                    return web.json_response(plan.layout(), headers=uncached)
                clip = await drain(asyncio.to_thread(plan.preview, effect, speed_mps=speed, origin_id=origin,
                                                     style=style, inputs=inputs or None))
            return web.Response(body=clip, content_type="application/octet-stream", headers=uncached)
        except KeyError:
            error = "Display not found" if display_id is not None else "Saved space not found"
            return web.json_response({"error": error}, status=404)
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError:
            return web.json_response({"error": "Could not read the playback layout"}, status=500)

    async def handle_space_replay(req: web.Request) -> web.Response:
        try:
            replay = await runtime.space_scan_replay(req.match_info["id"])
        except KeyError:
            return web.json_response({"error": "No saved scan for this space"}, status=404)
        except (ValueError, OSError):
            return web.json_response({"error": "Could not read this space scan"}, status=409)
        return web.json_response(replay, headers={
            "Content-Disposition": 'attachment; filename="space-scan.json"', "Cache-Control": "no-store",
        })

    async def handle_spaces(req: web.Request) -> web.Response:
        try:
            if req.method in ("GET", "HEAD"):
                return web.json_response({**await runtime.space_catalog(), **input_catalog()})
            body = await _json_object(req)
            revision = body.pop("revision", None)
            if req.method == "DELETE":
                if body:
                    raise ValueError("Expected only the space catalog revision")
                result = await runtime.delete_space(req.match_info["id"], revision=revision)
            else:
                result = await runtime.save_space(body, revision=revision, space_id=req.match_info.get("id"))
            return web.json_response({**result, **input_catalog()},
                                     status=201 if req.method == "POST" else 200)
        except KeyError:
            return web.json_response({"error": "Saved space not found"}, status=404)
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError:
            return web.json_response({"error": "Could not read or save the space catalog"}, status=500)

    async def handle_preview(req: web.Request) -> web.Response:
        return await _handle_playback(req, playback=False)

    async def handle_playback(req: web.Request) -> web.Response:
        return await _handle_playback(req, playback=True)

    async def handle_command(req: web.Request) -> web.Response:
        kind, key = live_kind(req), req.match_info["id"]
        try:
            # Bind before reading the body. A replacement must never receive a
            # command intended for the previous registration of the same ID.
            target = live_target(req)
            state = await target.command(await _command_body(req))
            return web.json_response({kind: live_display(state) if kind == "display" else state})
        except KeyError:
            return web.json_response({"error": f"Unknown {kind} {key}"}, status=404)
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except DisplayCommandError as exc:
            _LOGGER.warning("Incomplete display command for %s: %s", key, exc)
            return web.json_response({"error": str(exc), **exc.details()}, status=502)
        except OSError as exc:
            _LOGGER.warning("Command failed for %s: %s", key, exc)
            return web.json_response({"error": f"Command failed for {key}"}, status=502)

    async def handle_identify(req: web.Request) -> web.Response:
        try:
            target = runtime.devices[req.match_info["id"]]
            body = await _json_object(req)
            if body.keys() != {"revision", "index"}:
                raise ValueError("Expected the layout revision and light index")
            await target.identify_output(body["index"], revision=body["revision"])
            return web.json_response({"ok": True})
        except KeyError:
            return web.json_response({"error": "Device not found"}, status=404)
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError:
            return web.json_response({"error": "Could not identify or restore the lights"}, status=502)

    async def handle_device_layout(req: web.Request) -> web.Response:
        try:
            target = runtime.devices[req.match_info["id"]]
            body = await _json_object(req)
            if body.keys() != {"revision", "points"}:
                raise ValueError("Expected revision and points. Use null points to restore driver positions.")
            layout = await target.set_layout(body["points"], revision=body["revision"])
            return web.json_response(layout)
        except KeyError:
            return web.json_response({"error": "Device not found"}, status=404)
        except LayoutConflictError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            _LOGGER.warning("Could not save layout for %s (%s)", req.match_info["id"], _os_error_reason(exc))
            return web.json_response({"error": "Could not save the device layout"}, status=500)

    async def handle_mapper(req: web.Request) -> web.Response:
        operation = req.match_info["operation"]
        try:
            # Bind before reading the body, just as for light commands.
            target = live_target(req)
            if operation == "solve":
                return web.json_response(await target.solve_calibration())
            if operation == "reset":
                body = await _json_object(req, allow_empty=True)
                await target.reset_calibration(clear_saved=body.get("clear_saved", False))
                return web.json_response({"ok": True})

            body = await _json_object(req)
            if operation == "capture":
                if "angle_deg" not in body:
                    raise ValueError("Expected angle_deg")
                count = await target.add_calibration_capture(body["angle_deg"], body.get("points", []))
                return web.json_response({"ok": True, "captures": count})
            try:
                await target.show_calibration_pattern(
                    body.get("mode", "off"), k=body.get("k", 0),
                    arm=body.get("arm", False), session=body.get("session", "default"),
                )
            except CalibrationConflictError as exc:
                return web.json_response({"error": str(exc)}, status=409)
            return web.json_response({"ok": True})
        except KeyError:
            kind = live_kind(req).title()
            return web.json_response({"error": f"{kind} not found"}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            _LOGGER.warning("Calibration %s failed for %s: %s", operation, req.match_info["id"], exc)
            return web.json_response({"error": f"Calibration {operation} failed"}, status=502)

    async def handle_music_targets(req: web.Request) -> web.Response:
        targets = bridges.targets
        assert targets is not None
        try:
            if req.method == "POST":
                body = await _json_object(req)
                if body.keys() != {"id"}:
                    raise ValueError("Provide a destination ID")
                result = await targets.pairing(body["id"])
            else:
                result = await targets.catalog(await _json_object(req) if req.method == "PUT" else None)
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except KeyError:
            return web.json_response({"error": "Music destination unavailable"}, status=404)
        except OSError:
            return web.json_response({"error": "Cannot access music destinations"}, status=500)

    async def handle_sendspin(req: web.Request) -> web.Response:
        if req.method == "POST":
            try:
                body = await _json_object(req)
                if "latency_ms" in body and type(body["latency_ms"]) is not int:
                    raise ValueError("latency_ms must be an integer")
                if "reconnect" in body and type(body["reconnect"]) is not bool:
                    raise ValueError("reconnect must be a boolean")
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400)
            if "latency_ms" in body:
                sendspin.set_latency_ms(body["latency_ms"])
            if body.get("reconnect"):
                await sendspin.reconnect()
            if not runtime.running:
                raise EngineNotRunningError("The engine is not running")
            return web.json_response({"sendspin": sendspin.publish_status()})
        return web.json_response({"sendspin": sendspin.status_dict(include_pairing_token=True)})

    async def handle_presets_list(_req: web.Request) -> web.Response:
        return web.json_response(
            {
                "presets": await runtime.list_presets(),
                "templates": STARTER_TEMPLATES,
                "schema": designer_schema_dict(),
            }
        )

    async def handle_presets_save(req: web.Request) -> web.Response:
        try:
            change = await runtime.save_preset(await _json_object(req))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(change)

    async def handle_presets_delete(req: web.Request) -> web.Response:
        pid = req.match_info["id"]
        try:
            change = await runtime.delete_preset(pid)
        except KeyError:
            return web.json_response({"error": f"Preset {pid!r} not found"}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"deleted": change["preset"]["id"], "presets": change["presets"]})

    # ---------- Speech / Talking Tree TTS Orchestration ----------

    async def handle_speech_arm(request: web.Request) -> web.Response:
        kind = live_kind(request)
        try:
            target = live_target(request)
            body = await _json_object(request, allow_empty=True)
            disarm = body.get("disarm", False)
            if type(disarm) is not bool:
                raise ValueError("Expected a boolean disarm flag")
            token = None
            if disarm:
                state = await target.disarm_speech(token=body.get("token"))
            else:
                ttl = body.get("ttl_s")
                if isinstance(ttl, str):
                    # Earlier clients also sent numeric strings.
                    try:
                        ttl = float(ttl)
                    except ValueError:
                        raise ValueError("Invalid ttl_s") from None
                mood = body.get("mood")
                activation = await target.arm_speech(
                    "cheerful" if mood is None else mood, 25.0 if ttl is None else ttl,
                )
                state, token = activation["state"], activation["token"]
            if kind == "display":
                state = live_display(state)
            return web.json_response({kind: state, "moods": list(SPEECH_MOODS), "token": token})
        except KeyError:
            return web.json_response({"error": f"{kind.title()} not found"}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except OSError as exc:
            _LOGGER.warning("Speech command failed for %s %s: %s", kind, request.match_info["id"], exc)
            return web.json_response({"error": "Speech command failed"}, status=502)

    async def handle_speech_options(_request: web.Request) -> web.Response:
        return web.json_response(await speech.options())

    async def handle_speech_say(request: web.Request) -> web.Response:
        try:
            body = await _json_object(request, allow_empty=True)
            target_id = body.get("target_id")
            if target_id is None:
                target_id = ""
            if not isinstance(target_id, str):
                raise ValueError("Expected a target ID")
            # Resolve before loading preferences so deletion and ID reuse
            # during preparation cannot redirect the announcement.
            target = _speech_target(runtime, target_id.strip())
            announcement = await speech.prepare(body)
            if not runtime.running:
                raise EngineNotRunningError("The engine is not running")
            ttl_s = max(18.0, min(90.0, len(announcement.message) * 0.14 + 14.0))
            token = await _arm_announcement(target, announcement.mood, ttl_s) if target else None
        except KeyError:
            return web.json_response({"error": "Speech target not found"}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except SpeechUnavailable as exc:
            return web.json_response({"error": str(exc)}, status=503)

        try:
            playback = await speech.play(announcement)
        except (Exception, asyncio.CancelledError) as exc:
            if target is not None and token is not None:
                await drain(_release_announcement(target, token))
            if isinstance(exc, PlaybackError):
                return web.json_response({"error": str(exc)}, status=502)
            raise

        # A service which only starts playback needs the override until expiry.
        if playback.finished and target is not None and token is not None:
            task = asyncio.create_task(_delayed_disarm(target, token, speech_stopping), name="speech-disarm")
            speech_tasks.add(task)
            task.add_done_callback(speech_tasks.discard)

        return web.json_response({
            "ok": True, "method": playback.method, "mood": announcement.mood,
            "media_player_entity_id": announcement.media_player_entity_id,
            "tts_entity_id": announcement.tts_entity_id,
        })

    def live_routes(base: str) -> list[web.RouteDef]:
        # Bind to one live registration before reading the request body. Fixed
        # layouts and spaces continue to use revisioned selection commands.
        return [
            web.post(base + "/command", handle_command),
            web.post(base + "/speech/arm", handle_speech_arm),
            web.get(base + "/map", handle_map),
            web.get(base + "/map/replay", handle_scan_replay),
            web.get(base + "/xmodel", handle_xmodel),
            web.post(base + "/mapper/{operation:pattern|capture|reset|solve}", handle_mapper),
        ]

    app.add_routes(
        [
            web.get("/api/info", handle_info),
            web.get("/api/drivers", handle_drivers),
            web.get("/api/drivers/{driver}/candidates", handle_candidates),
            web.get("/api/scenes", handle_scenes),
            web.get("/api/presets", handle_presets_list),
            web.post("/api/presets", handle_presets_save),
            web.delete("/api/presets/{id}", handle_presets_delete),
            web.get("/api/devices", handle_devices),
            web.post("/api/devices", handle_add_device),
            web.post("/api/devices/reorder", handle_reorder_devices),
            web.patch("/api/devices/{id}", handle_edit_device),
            web.delete("/api/devices/{id}", handle_edit_device),
            web.get("/api/displays", handle_displays),
            web.get("/api/displays/{id}/preview", handle_displays),
            web.post("/api/displays/{id}/preview", handle_preview),
            web.post("/api/displays/{id}/playback", handle_playback),
            web.get("/api/playback", handle_playback),
            web.patch("/api/playback", handle_playback),
            web.delete("/api/playback", handle_playback),
            web.post("/api/displays", handle_displays),
            web.post("/api/control/stop", handle_stop_effects),
            web.post("/api/control/take", handle_take_control),
            web.post("/api/displays/{id}/command", handle_selection_command, name="display-command"),
            web.put("/api/displays/{id}", handle_displays),
            web.delete("/api/displays/{id}", handle_displays),
            web.get("/api/spaces", handle_spaces),
            web.post("/api/spaces", handle_spaces),
            web.post("/api/spaces/preview", handle_preview),
            web.get("/api/spaces/playback", handle_playback),
            web.post("/api/spaces/playback", handle_playback),
            web.delete("/api/spaces/playback", handle_playback),
            web.post("/api/spaces/{id}/command", handle_selection_command, name="space-command"),
            web.patch("/api/spaces/{id}/tuning", handle_selection_command),
            web.get("/api/spaces/{id}/scan", handle_space_replay),
            web.put("/api/spaces/{id}", handle_spaces),
            web.delete("/api/spaces/{id}", handle_spaces),
            *live_routes("/api/displays/{id}/live"),
            *live_routes("/api/{kind:devices}/{id}"),
            web.post("/api/discover", handle_discover),
            web.get("/api/sendspin/targets", handle_music_targets),
            web.put("/api/sendspin/targets", handle_music_targets),
            web.post("/api/sendspin/targets/pairing", handle_music_targets),
            web.get("/api/sendspin", handle_sendspin),
            web.post("/api/sendspin", handle_sendspin),
            web.get("/api/speech/options", handle_speech_options),
            web.post("/api/speech/say", handle_speech_say),
            web.get("/api/devices/{id}/frame", handle_virtual_frame),
            web.put("/api/devices/{id}/layout", handle_device_layout),
            web.post("/api/devices/{id}/identify", handle_identify),
        ]
    )
    bridges.attach_routes(app)
    return app


def _host_drivers(env: Mapping[str, str]) -> DriverRegistry | None:
    """Only the standalone host reads the private pairing file."""
    path = env.get(env_key(env, "HUE_PAIRING_FILE"))
    lights = env.get(env_key(env, "HUE_LIGHT_IDS"))
    old_area = env.get("H6870_HUE_AREA_ID")
    if not path and not old_area and not lights:
        return None
    if not path:
        raise ValueError("Set WAVEFRONT_HUE_PAIRING_FILE to enable Hue")
    if old_area and lights:
        raise ValueError("Remove the retired H6870_HUE_AREA_ID setting")
    if old_area:
        _LOGGER.warning("Ignoring retired H6870_HUE_AREA_ID. Choose individual lights in Setup.")
    try:
        import_module("hue_entertainment")
    except ImportError:
        raise ValueError("Install the server and hue extras to enable Philips Hue") from None
    from ..hue import parse_light_ids, register_hue_fixtures
    from ..hue_control import HueBridge, Pairing

    drivers = DriverRegistry()
    bridge = HueBridge(Pairing.load(Path(path).expanduser()))
    register_hue_fixtures(drivers, bridge, parse_light_ids(lights) if lights is not None else None)
    return drivers


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    cfg = parse_cli_args(argv)
    _LOGGER.info(
        "Starting Wavefront Engine on http://%s:%d (data_dir=%s)",
        cfg.api_host,
        cfg.api_port,
        cfg.data_dir,
    )
    drivers = _host_drivers(os.environ)
    from .hue_upgrade import paired_importer

    importer = paired_importer(cfg) if drivers is not None else None
    app = create_app(cfg, drivers=drivers)
    if importer is not None:
        app[KEY_MANAGER].import_inventory = importer
    web.run_app(app, host=cfg.api_host, port=cfg.api_port, print=None)
