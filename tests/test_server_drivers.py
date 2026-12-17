"""Application driver boundaries through the real HTTP and WebSocket handlers."""

import errno
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from wavefront.engine.inventory import read_inventory
from wavefront.engine import DriverOption, DriverRegistry, EngineConfig, parse_cli_args
from wavefront.outputs import VirtualDriver
from wavefront.server import KEY_OPTIONS, KEY_RUNTIME, create_app


class TestServerDrivers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
        )
        self.registry = DriverRegistry(builtins=())
        self.scan = self.enterContext(patch("wavefront.engine.builtin_drivers.discover", return_value=[]))
        self.lan = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))

    async def test_configured_driver_uses_one_runtime_through_shutdown(self):
        output = VirtualDriver(7)
        factory = Mock(return_value=output)
        self.registry.register("panel", factory)
        self.config.devices = [{"driver": "panel", "device_id": "wall", "options": {"pins": [4]}}]
        self.config.auto_discover = True
        app = create_app(self.config, drivers=self.registry)
        late = Mock(return_value=[])
        self.registry.register("late", factory, discover=late)
        factory.assert_not_called()
        with patch.object(output, "close", wraps=output.close) as close:
            async with TestClient(TestServer(app)) as client:
                factory.assert_called_once()
                self.assertEqual(factory.call_args.args[0].options, {"pins": [4]})
                info = await (await client.get("/api/info")).json()
                device, = info["live_displays"]
                self.assertEqual((device["driver"], device["capabilities"]["pixel_count"]), ("panel", 7))
                self.assertNotIn("options", device)
                self.assertEqual(info["scene_count"], 0)
                async with client.ws_connect("/ws") as ws:
                    self.assertEqual((await ws.receive_json())["live_displays"], [device])
                    response = await client.post("/api/devices/wall/command", json={
                        "on": True, "rgb": [10, 20, 30], "brightness": 100,
                    })
                    self.assertEqual(response.status, 200)
                    self.assertEqual((await ws.receive_json(timeout=3))["display"]["rgb"], [10, 20, 30])
                    self.assertEqual(output.last_frame, ((10, 20, 30),) * 7)
                close.assert_not_called()
            close.assert_called_once()
        self.assertFalse(app[KEY_RUNTIME].running)
        late.assert_not_called()
        self.scan.assert_not_called()
        self.lan.assert_not_called()

    async def test_disabled_inventory_fails_before_opening_any_driver(self):
        factory = Mock()
        self.registry.register("panel", factory)
        self.config.devices = [{"driver": "panel", "device_id": "wall"}, {"ip": "192.0.2.1"}]
        app = create_app(self.config.to_dict(), self.config.data_dir, drivers=self.registry)
        with self.assertRaisesRegex(ValueError, "Unknown device driver"):
            await app[KEY_RUNTIME].start()
        factory.assert_not_called()
        self.lan.assert_not_called()
        self.assertFalse((self.config.data_dir / "inventory.sqlite3").exists())

    def client(self):
        return TestClient(TestServer(create_app(self.config, drivers=self.registry)))

    async def test_whole_devices_and_fixed_layouts_share_the_display_api(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [{"driver": "virtual", "device_id": k, "pixel_count": 3} for k in ("a", "b")]
        path = "/api/displays"
        async with self.client() as client:
            initial = await (await client.get(path)).json()
            request = dict(name="Tree", revision=initial["revision"], assembly={"device_ids": ["a", "b"]})
            for invalid in (None, {}, {"device_ids": []}, {"device_ids": ["a", "a"]}, {"device_ids": ["x"]},
                            {"device_ids": ["a"], "arrangement": "joint_camera_map"},
                            {"device_ids": ["a"], "offsets": {"b": [1, 2, 3]}},
                            {"device_ids": ["a"], "offsets": {"a": [1, 2, True]}}):
                with self.subTest(invalid=invalid):
                    self.assertEqual((await client.post(path, json={**request, "assembly": invalid})).status, 400)
            with patch("wavefront.engine.inventory.InventoryStore.save", side_effect=OSError("full")):
                self.assertEqual((await client.post(path, json=request)).status, 500)
            self.assertEqual(await (await client.get(path)).json(), initial)
            created = await client.post(path, json=request)
            self.assertEqual(created.status, 201)
            catalog = await created.json()
            url = path + "/" + catalog["display_id"]
            self.assertEqual((await client.put(url, json=request)).status, 409)
            request.update(name="Pine", revision=catalog["revision"])
            edited = await (await client.put(url, json=request)).json()
            self.assertEqual(edited["display_id"], catalog["display_id"])
            with_offsets = await (await client.put(url, json={
                "name": "Pine", "revision": edited["revision"],
                "assembly": {"device_ids": ["a", "b"], "offsets": {"a": [1, 0, 0]}},
            })).json()
            self.assertEqual(with_offsets["displays"][0]["assembly"]["offsets"], {"a": [1.0, 0.0, 0.0]})
            kept_offsets = await (await client.put(url, json={
                "name": "Pine", "revision": with_offsets["revision"],
                "assembly": {"device_ids": ["a", "b"]},
            })).json()
            self.assertEqual(kept_offsets["displays"][0]["assembly"]["offsets"], {"a": [1.0, 0.0, 0.0]})
            cleared_offsets = await (await client.put(url, json={
                "name": "Pine", "revision": kept_offsets["revision"],
                "assembly": {"device_ids": ["a", "b"], "offsets": {}},
            })).json()
            self.assertEqual(cleared_offsets["displays"][0]["assembly"]["offsets"], {})
            fixed = await (await client.post(path, json={
                "name": "Tip", "revision": cleared_offsets["revision"], "kind": "point",
                "points": [[0, 0, 0]], "outputs": initial["devices"][0]["outputs"][:1],
            })).json()
            fixed_id = fixed["display_id"]
            for key in (catalog["display_id"], fixed_id):
                self.assertRegex(key, r"^display:[0-9a-f]{32}$")
            self.assertNotEqual(fixed_id, catalog["display_id"])
            self.assertEqual((await client.delete(path + "/" + fixed_id.split(":")[1],
                                                  json={"revision": fixed["revision"]})).status, 404)
            stale_assembly = {"name": "Bad", "revision": cleared_offsets["revision"], "assembly": {"device_ids": ["a"]}}
            fresh_assembly = {**stale_assembly, "revision": fixed["revision"]}
            for target_id in ("device:a", "missing", fixed_id):
                self.assertEqual((await client.put(f"{path}/{target_id}", json=stale_assembly)).status, 409)
            for target_id in ("device:a", "missing"):
                self.assertEqual((await client.put(f"{path}/{target_id}", json=fresh_assembly)).status, 404)
            self.assertEqual((await client.put(f"{path}/{fixed_id}", json=fresh_assembly)).status, 400)
            self.assertEqual((await client.get("/api/groups")).status, 404)
            self.assertEqual(fixed["displays"][0]["name"], "Pine")
            self.assertEqual(fixed["displays"][0]["id"], catalog["display_id"])
            removed = await client.delete(url, json={"revision": fixed["revision"]})
            self.assertEqual([d["id"] for d in (await removed.json())["displays"]], [fixed_id])
            self.assertEqual((await client.post("/api/groups", json={})).status, 404)

    async def test_live_control_uses_exact_display_ids_including_when_local_names_collide(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [{"driver": "virtual", "device_id": k, "pixel_count": 3} for k in ("tree", "a", "b")]
        async with self.client() as client:
            engine = client.app[KEY_RUNTIME]
            tree = await engine.assemble_display(name="Tree", local_id="tree", member_ids=["a", "b"])
            state = await tree.snapshot()
            self.assertEqual(state["display_id"], tree.display_id)
            for key, ids in ((tree.display_id, ["a", "b"]), ("device:tree", ["tree"])):
                base = "/api/displays/" + key + "/live"
                response = await client.post(base + "/command", json={"rgb": [12, 34, 56]})
                self.assertEqual(response.status, 200)
                display = (await response.json())["display"]
                self.assertEqual(display["rgb"], [12, 34, 56])
                self.assertEqual((display["id"], display["local_id"]), (key, "tree"))
                self.assertEqual(display["kind"], "device" if len(ids) == 1 else "assembly")
                for device_id in ids:
                    self.assertEqual((await engine.devices[device_id].snapshot())["rgb"], [12, 34, 56])
                if key == tree.display_id:
                    self.assertNotEqual((await engine.devices["tree"].snapshot())["rgb"], [12, 34, 56])
                speech = await client.post(base + "/speech/arm", json={"disarm": True})
                self.assertEqual((await speech.json())["display"]["id"], key)
            catalog = await engine.display_catalog()
            row = catalog["devices"][0]
            fixed = await engine.save_display(dict(name="Fixed", kind="strip", points=row["points"],
                                                   outputs=row["outputs"]), revision=catalog["revision"])
            base = "/api/displays/" + fixed["display_id"] + "/live"
            self.assertEqual((await client.get(base + "/map")).status, 200)
            payload = {"on": True, "brightness": 42, "rgb": [4, 8, 16]}
            response = await client.post(base + "/command", json=payload)
            self.assertEqual(response.status, 200)
            live = (await response.json())["display"]
            self.assertEqual((live["id"], live["member_ids"]), (fixed["display_id"], ["tree"]))
            for field, value in payload.items():
                self.assertEqual(live[field], value)
            summary = await (await client.get("/api/devices")).json()
            self.assertEqual(summary["display_states"][fixed["display_id"]], live["light_state"])
            self.assertEqual(summary["display_states"][fixed["display_id"]]["brightness"], 42)
            partial = await engine.save_display(dict(name="Part", kind="point",
                points=row["points"][:1], outputs=row["outputs"][:1]),
                display_id=fixed["display_id"], revision=fixed["revision"])
            for key in ("tree", "display:missing", partial["display_id"]):
                base = "/api/displays/" + key + "/live"
                self.assertEqual((await client.get(base + "/map")).status, 404)
                self.assertEqual((await client.post(base + "/command", json={"on": False})).status, 404)
                self.assertEqual((await client.post(base + "/speech/arm", json={})).status, 404)
            self.assertTrue((await engine.devices["tree"].snapshot())["on"])

    async def test_socket_rejects_stale_stop_and_manual_color_retires_the_parent(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [dict(driver="virtual", device_id=k, pixel_count=3) for k in ("a", "b")]
        async with self.client() as client:
            engine = client.app[KEY_RUNTIME]
            tree = await engine.assemble_display(name="Tree", member_ids=["a", "b"])
            old = await tree.command({"effect": "3D: Spin"})
            current = await tree.command({"effect": "3D: Rings"})
            async with client.ws_connect("/ws") as ws:
                run, = (await ws.receive_json(timeout=2))["active_runs"]
                self.assertEqual(run["guard"], current["control"]["guard"])
                await ws.send_json({"type": "display_command", "display_id": tree.display_id,
                                    "data": {"if_control": old["control"]["guard"], "stop_effect": True}})
                for _ in range(20):
                    message = await ws.receive_json(timeout=2)
                    if message["type"] == "error":
                        self.assertIn("control changed", message["message"])
                        break
                else:
                    self.fail("Missing conflict response")
                self.assertEqual((await tree.snapshot())["control"]["guard"], run["guard"])
                await ws.send_json({"type": "command", "device_id": "a", "data": {"rgb": [255, 0, 0]}})
                await ws.send_json({"type": "ping"})
                for _ in range(20):
                    if (await ws.receive_json(timeout=2))["type"] == "pong":
                        break
                else:
                    self.fail("The socket failed to process the replacement")
                self.assertEqual(await engine.devices["a"].virtual_frame(), ((255, 0, 0),) * 3)
                self.assertEqual((await engine.snapshot())["active_runs"], [])

    async def test_display_inventory_updates_across_two_clients(self):
        async def receive(ws, kind):
            for _ in range(20):
                event = await ws.receive_json(timeout=2)
                if event["type"] == kind:
                    return event
            self.fail(f"Missing {kind}")

        outputs = {k: VirtualDriver(3) for k in ("a", "b")}
        self.registry.register("panel", lambda cfg: outputs[cfg.device_id])
        self.config.devices = [{"driver": "panel", "device_id": k} for k in ("a", "b")]
        async with self.client() as client, client.ws_connect("/ws") as peer, client.ws_connect(
            "/ws"
        ) as live:
            engine = client.app[KEY_RUNTIME]
            self.assertNotIn("groups", await peer.receive_json())
            snapshot = await live.receive_json()
            self.assertNotIn("devices", snapshot)
            self.assertNotIn("groups", snapshot)
            self.assertEqual({d["id"] for d in snapshot["live_displays"]}, {"device:a", "device:b"})
            tree = await engine.assemble_display(name="Tree", local_id="tree", member_ids=["a", "b"])
            change = await receive(live, "live_displays_update")
            self.assertEqual(change["scope"], "assembly")
            self.assertEqual([d["id"] for d in change["live_displays"]], [tree.display_id])
            self.assertEqual(await receive(peer, "live_displays_update"), change)
            reorder = await client.post("/api/devices/reorder", json={"device_ids": ["b", "a"]})
            self.assertEqual(reorder.status, 200)
            device_change = await receive(live, "live_displays_update")
            self.assertEqual(device_change["scope"], "device")
            self.assertEqual([d["id"] for d in device_change["live_displays"]], ["device:b", "device:a"])
            self.assertEqual(await receive(peer, "live_displays_update"), device_change)
            info = await (await client.get("/api/info")).json()
            self.assertNotIn("groups", info)
            self.assertEqual([d["id"] for d in info["live_displays"] if d["kind"] == "device"], ["device:b", "device:a"])
            self.assertEqual([d["id"] for d in info["live_displays"] if d["kind"] == "assembly"], [tree.display_id])
            command = {"type": "display_command", "display_id": tree.display_id, "data": {"on": True}}
            await live.send_json(command)
            self.assertTrue((await receive(peer, "live_display_update"))["display"]["on"])
            row = (await receive(live, "live_display_update"))["display"]
            self.assertIn(row["id"], {tree.display_id, "device:a", "device:b"})
            self.assertTrue(row["on"])
            with patch.object(outputs["a"], "set_brightness", side_effect=OSError("no route")):
                await live.send_json({"type": "display_command", "display_id": tree.display_id, "data": {"brightness": 42}})
                partial = await receive(live, "error")
            self.assertEqual(partial["display_id"], tree.display_id)
            self.assertNotIn("group_id", partial)
            self.assertEqual(partial["members"], {"succeeded": ["b"], "failed": ["a"], "skipped": []})
            await engine.delete_display(tree.display_id, revision=(await engine.display_catalog())["revision"])
            removed_assembly = await receive(live, "live_displays_update")
            self.assertEqual(removed_assembly["scope"], "assembly")
            self.assertEqual(removed_assembly["live_displays"], [])
            self.assertEqual((await client.delete("/api/devices/a")).status, 200)
            removed_device = await receive(live, "live_displays_update")
            self.assertEqual(removed_device["scope"], "device")
            self.assertEqual([d["id"] for d in removed_device["live_displays"]], ["device:b"])
            await live.send_json(command)
            self.assertEqual((await receive(live, "error"))["message"], "Unknown command target")

    async def test_display_edits_are_atomic_and_require_current_revision(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [{"driver": "virtual", "device_id": "desk", "pixel_count": 3}]
        path = "/api/displays"
        async with self.client() as client:
            initial = await (await client.get(path)).json()
            self.assertEqual(initial["items"], (await (await client.get("/api/spaces")).json())["displays"])
            self.assertEqual(initial["items"][0]["source"], "device")
            keys = initial["devices"][0]["outputs"]
            request = dict(revision=initial["revision"], name="Left", kind="point",
                           outputs=keys[:1], points=[[0, 0, 0]])
            for invalid in ({"revision": None}, {"name": " "}, {"kind": "bad"}, {"kind": []},
                            {"points": [[True, 1, 2]]}, {"points": [[1e308, 0, 0]]}, {"outputs": ["0" * 64]},
                            {"points": []}, {"points": [[0, 0, 0]] * 2, "outputs": keys[:2]},
                            {"outputs": [keys[0]] * 2, "points": [[0, 0, 0]] * 2, "kind": "strip"},
                            {"id": "device:desk"}, {"extra": True}):
                with self.subTest(invalid=invalid):
                    self.assertEqual((await client.post(path, json={**request, **invalid})).status, 400)
            with (patch("wavefront.engine.inventory.InventoryStore.save", side_effect=OSError("private path")),
                  self.assertLogs("wavefront.server", level="WARNING") as logs):
                failure = await client.post(path, json=request)
                self.assertEqual(failure.status, 500)
                self.assertNotIn("private path", await failure.text())
            self.assertNotIn("private path", logs.output[0])
            self.assertEqual(await (await client.get(path)).json(), initial)
            async with client.ws_connect("/ws") as ws:
                await ws.receive_json()
                created = await (await client.post(path, json=request)).json()
                change = await ws.receive_json(timeout=2)
                info = await (await client.get("/api/info")).json()
                self.assertEqual(change, {"type": "displays_update", "revision": created["revision"],
                                          "light_targets": info["light_targets"]})
                self.assertEqual(change["light_targets"]["primary"], ["device:desk"])
            url = path + "/" + created["display_id"]
            params = {"effect": "3D: Spin", "revision": created["revision"]}
            preview = await client.get(url + "/preview", params=params)
            self.assertEqual(preview.content_type, "application/octet-stream")
            clip = await preview.read()
            self.assertEqual(len(clip), 4 * created["preview_fps"] * 3)
            self.assertNotEqual(clip[:3], clip[-3:])
            self.assertEqual((await client.get(url + "/preview", params={**params, "effect": "bad"})).status, 400)
            self.assertFalse((await (await client.get("/api/info")).json())["live_displays"][0]["on"])
            self.assertEqual((await client.put(url, json=request)).status, 409)
            request.update(revision=created["revision"], name="Lamp")
            self.assertEqual((await client.post(path, json=request)).status, 400)
            renamed = await (await client.put(url, json=request)).json()
            self.assertEqual(renamed["display_id"], created["display_id"])
            self.assertEqual(renamed["displays"][0]["name"], "Lamp")
            self.assertEqual((await client.get(url + "/preview", params=params)).status, 409)
            self.assertEqual((await client.delete(url, json={"revision": created["revision"]})).status, 409)
            deleted = await (await client.delete(url, json={"revision": renamed["revision"]})).json()
            self.assertEqual(deleted["displays"], [])
            self.assertEqual(deleted["devices"], initial["devices"])
            self.assertEqual((await client.delete(url, json={"revision": deleted["revision"]})).status, 404)

    async def test_spaces_api_rejects_invalid_members_and_stale_edits(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [{"driver": "virtual", "device_id": name, "pixel_count": 4}
                               for name in ("tree", "strip")]
        path = "/api/spaces"
        async with self.client() as client:
            catalog = await (await client.get(path)).json()
            ids = [d["id"] for d in catalog["displays"]]
            values = dict(revision=catalog["revision"], name="Patio", display_ids=ids)
            for invalid in ({"id": "fake"}, {"name": " "}, {"name": "X" * 81}, {"revision": None},
                            {"display_ids": ids[:1]}, {"display_ids": ids * 2}, {"display_ids": [ids[0], []]},
                            {"display_ids": [ids[0], "ghost"]}, {"unexpected": True}):
                with self.subTest(invalid=invalid):
                    self.assertEqual((await client.post(path, json={**values, **invalid})).status, 400)
            with patch("wavefront.engine.inventory.InventoryStore.save", side_effect=OSError("private path")):
                failed = await client.post(path, json=values)
                self.assertEqual(failed.status, 500)
                self.assertNotIn("private path", await failed.text())
            self.assertEqual(await (await client.get(path)).json(), catalog)
            async with client.ws_connect("/ws") as ws:
                await ws.receive_json()
                response = await client.post(path, json=values)
                self.assertEqual(response.status, 201)
                saved = await response.json()
                event = await ws.receive_json(timeout=3)
                self.assertEqual(event, {"type": "spaces_update", "revision": saved["revision"],
                                         "light_targets": {
                                             "primary": ids, "revision": saved["revision"],
                                             "spaces": [{"id": "space:" + saved["space_id"], "name": "Patio",
                                                         "member_ids": ["tree", "strip"], "front_yaw_deg": 0,
                                                         "music_sensitivity": 100, "music_smoothing": 35}],
                                         }})
            url = path + "/" + saved["space_id"]
            self.assertEqual((await client.put(url, json=values)).status, 409)
            values.update(revision=saved["revision"], name=" Front yard ")
            edited = await (await client.put(url, json=values)).json()
            self.assertEqual(edited["spaces"][0]["name"], "Front yard")
            self.assertEqual((await client.delete(url, json={"revision": saved["revision"]})).status, 409)
            deleted = await (await client.delete(url, json={"revision": edited["revision"]})).json()
            self.assertEqual(deleted["spaces"], [])
            self.assertEqual(deleted["displays"], catalog["displays"])
            self.assertEqual((await client.delete(url, json={"revision": deleted["revision"]})).status, 404)

    async def test_commands_require_revision_and_report_failures_without_repeating_writes(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [{"driver": "virtual", "device_id": key, "pixel_count": 1}
                               for key in ("left", "right")]
        async with self.client() as client:
            catalog = await (await client.get("/api/spaces")).json()
            display = "/api/displays/device:left/command"
            rev = catalog["display_revision"]
            for bad in ({}, {"on": 1}, {"rgb": [1, False, 2]}, {"rgb": [12, 34, 256]}, {"brightness": 0},
                        {"brightness": 1.2}, {"brightness": 101}, {"on": False, "brightness": 45},
                        {"on": True, "brightness": 45, "rgb": [1, False, 3]},
                        {"effect": "3D: Spin"}, {"on": True, "revision": None}):
                response = await client.post(display, json={"revision": rev, **bad})
                self.assertEqual(response.status, 400, bad)
            stale = await client.post(display, json={"revision": "old", "on": True})
            self.assertEqual(stale.status, 409)
            result = await client.post(display, json={"revision": rev, "on": True,
                                                       "brightness": 45, "rgb": [6, 12, 18]})
            self.assertEqual((await result.json())["members"]["succeeded"], ["left"])
            saved = await (await client.post("/api/spaces", json=dict(revision=catalog["revision"], name="Test",
                display_ids=["device:left", "device:right"]))).json()
            url = "/api/spaces/" + saved["space_id"] + "/command"
            first, second = client.app[KEY_RUNTIME].manager.ordered_devices()
            with patch.object(first, "apply_member_command", return_value=True) as write, \
                    patch.object(second, "apply_member_command", side_effect=OSError("secret driver detail")):
                failed = await client.post(url, json=dict(revision=saved["revision"], brightness=75))
                self.assertEqual(failed.status, 502)
                data = await failed.json()
                self.assertNotIn("secret", str(data))
                self.assertEqual(data["members"], dict(succeeded=[first.id], failed=[second.id], skipped=[]))
                write.assert_called_once_with({"brightness": 75})
            with patch.object(first, "apply_member_command", return_value=True), \
                    patch.object(second, "apply_member_command", return_value=False):
                skipped = await client.post(url, json=dict(revision=saved["revision"], on=False))
                self.assertEqual(skipped.status, 502)
                self.assertEqual((await skipped.json())["members"],
                                 dict(succeeded=[first.id], failed=[], skipped=[second.id]))
            self.assertEqual((await client.post("/api/displays/missing/command",
                                                json={"revision": rev, "on": True})).status, 404)
            self.assertEqual((await client.post("/api/spaces/missing/command",
                                                json={"revision": saved["revision"], "on": True})).status, 404)
            self.assertEqual((await client.delete("/api/devices/right")).status, 200)
            after_delete = await (await client.get("/api/spaces")).json()
            missing_member = await client.post(url, json={"revision": after_delete["revision"], "on": True})
            self.assertEqual(missing_member.status, 400)

    async def test_animation_styles_apply_to_preview_and_in_place_updates(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [dict(driver="virtual", device_id=k, pixel_count=2) for k in ("a", "b")]
        async with self.client() as client:
            catalog = await (await client.get("/api/spaces")).json()
            body = dict(revision=catalog["revision"], display_ids=["device:a", "device:b"], effect="3D: Spin")
            for style in (None, "Candy Cane", {"speed": 101}, {"speed": -1}, {"palette": "missing"},
                          {"colors": []}, {"custom_colors": [[0, 0, 256]]}, {"custom_colors": ["#ff0044"] * 16},
                          {"palette": "Winter Ice", "custom_colors": ["000000"]}):
                response = await client.post("/api/spaces/playback", json=dict(body, style=style))
                self.assertEqual(response.status, 400, style)
            self.assertEqual((await (await client.get("/api/playback")).json())["state"], "idle")
            body["style"] = {"custom_colors": ["#060a0e"]}
            clip = await client.post("/api/spaces/preview", json=body)
            self.assertEqual(await clip.read(), bytes([6, 10, 14]) * 4 * 4 * catalog["preview_fps"])
            session = await (await client.post("/api/spaces/playback", json=body)).json()
            edit = dict(session_id=session["session_id"], effect="3D: Metaballs", style={"palette": "Winter Ice"})
            for args, expected in (({"session_id": "expired"}, 409), ({"speed_mps": 3}, 400),
                                   ({"display_ids": ["device:a"]}, 400), ({}, 200)):
                response = await client.patch("/api/playback", json={**edit, **args})
                self.assertEqual(response.status, expected)
            self.assertEqual((await response.json())["style"]["palette"], "Winter Ice")

    async def test_display_and_saved_space_share_status_but_not_controls(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [dict(driver="virtual", device_id=k, pixel_count=2) for k in ("a", "b", "c")]
        async with self.client() as client:
            catalog = await (await client.get("/api/spaces")).json()
            room = await (await client.post("/api/spaces", json=dict(
                name="Room", revision=catalog["revision"], display_ids=["device:b", "device:c"],
            ))).json()
            body = dict(revision=catalog["display_revision"], effect="3D: Gyroid")
            first = await (await client.post("/api/displays/device:a/playback", json=body)).json()
            other = await (await client.post("/api/spaces/playback", json=dict(
                revision=room["revision"], space_id=room["space_id"], effect="Stream: Rainbow",
            ))).json()
            self.assertEqual(other["target_id"], "space:" + room["space_id"])
            self.assertEqual(set(other["device_ids"]), {"b", "c"})
            self.assertEqual((await client.post("/api/displays/device:c/playback", json=body)).status, 409)
            first_id, other_id = first["session_id"], other["session_id"]
            edit = dict(session_id=first_id, effect="3D: Spin")
            self.assertEqual((await client.patch("/api/playback", json=edit)).status, 200)
            for path in ("/api/playback", "/api/spaces/playback"):
                result = await (await client.get(path)).json()
                self.assertEqual(result["session_id"], other_id)
                self.assertEqual({r["session_id"]: r["effect"] for r in result["sessions"]},
                                 {first_id: "3D: Spin", other_id: "Stream: Rainbow"})
            stop = dict(session_id=other_id)
            self.assertEqual((await client.delete("/api/playback", json=stop)).status, 200)
            self.assertEqual((await client.delete("/api/spaces/playback", json=stop)).status, 409)
            result = await (await client.get("/api/playback")).json()
            self.assertEqual(result["session_id"], first_id)
            self.assertEqual([s["session_id"] for s in result["sessions"]], [first_id])
            self.assertEqual(result["recent"][0]["session_id"], other_id)

    async def test_direct_audio_binding_preview_and_guarded_switch_without_live_sync(self):
        self.config.devices = [dict(driver="virtual", device_id="a", pixel_count=3)]
        app = create_app(self.config)
        runtime = app[KEY_RUNTIME]
        runtime.register_audio_provider("line_in", "Line in")
        async with TestClient(TestServer(app)) as client, runtime.audio_input("line_in"):
            await runtime.devices["a"].command({"sync_source": "off"})
            catalog = await (await client.get("/api/displays")).json()
            self.assertIn({"id": "line_in", "label": "Line in", "signal": "audio", "available": True},
                          catalog["input_providers"])
            base = "/api/displays/device:a/"
            play = dict(revision=catalog["revision"], effect="Bass Pulse", inputs={"audio": "line_in"})
            preview = await client.post(base + "preview", json=play)
            self.assertEqual(preview.status, 200)
            self.assertEqual((await runtime.playback_status())["state"], "idle")
            for bad in (None, {"audio": "unknown"}, {"midi": "line_in"}):
                self.assertEqual((await client.post(base + "playback", json=dict(play, inputs=bad))).status, 400)
            started = await client.post(base + "playback", json=play)
            self.assertEqual(started.status, 202)
            waiting = await started.json()
            self.assertEqual(waiting["state"], "waiting")
            patch_input = dict(session_id=waiting["session_id"], inputs={"audio": "sendspin"})
            for fields, code in (({}, 400), ({"if_control": "old"}, 409), ({"if_control": waiting["input_guard"]}, 200)):
                result = await client.patch("/api/playback", json={**patch_input, **fields})
                self.assertEqual(result.status, code)
            changed = await result.json()
            self.assertEqual(changed["inputs"], patch_input["inputs"])
            self.assertEqual(changed["session_id"], waiting["session_id"])
            self.assertEqual((await runtime.devices["a"].snapshot())["control"]["mode"], "direct")

    async def test_patch_playback_rejects_coordinated_sendspin_session(self):
        import asyncio
        from wavefront.bridges import SendspinVisualizerBridge

        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.sendspin_enabled = True
        self.config.devices = [dict(driver="virtual", device_id=k, pixel_count=2) for k in ("a", "b")]

        async def idle(_bridge):
            await asyncio.Event().wait()

        with patch.object(SendspinVisualizerBridge, "_connection_loop", idle):
            async with self.client() as client:
                catalog = await (await client.get("/api/spaces")).json()
                start = await client.post("/api/spaces/playback", json={
                    "revision": catalog["revision"],
                    "display_ids": ["device:a", "device:b"],
                    "effect": "Bass Pulse",
                    "audio_source": "sendspin",
                })
                self.assertEqual(start.status, 202)
                session = await start.json()
                self.assertEqual(session["state"], "waiting")
                self.assertEqual(session["audio_source"], "sendspin")
                rejected = await client.patch("/api/playback", json={
                    "session_id": session["session_id"],
                    "effect": "3D: Spin",
                    "style": {"palette": "Winter Ice"},
                })
                self.assertEqual(rejected.status, 400)
                self.assertIn("Sendspin", (await rejected.json())["error"])
                status = await (await client.get("/api/playback")).json()
                self.assertEqual(status["state"], "waiting")
                self.assertEqual(status["session_id"], session["session_id"])
                stopped = await client.delete("/api/playback", json={"session_id": session["session_id"]})
                self.assertEqual((await stopped.json())["state"], "stopped")

    async def test_space_preview_is_revision_checked_and_never_starts_output(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [{"driver": "virtual", "device_id": name, "pixel_count": 1}
                               for name in ("path", "arch")]
        url = "/api/spaces/preview"
        async with self.client() as client:
            catalog = await (await client.get("/api/spaces")).json()
            ids = [d["id"] for d in catalog["displays"]]
            draft = dict(display_ids=ids, revision=catalog["revision"],
                         placements={ids[0]: {"position": [0, 0, 1]}, ids[1]: {"position": [1, 0, 1]}})
            layout = await (await client.post(url, json=draft)).json()
            self.assertEqual(layout["points"], [[0, 0, 1], [1, 0, 1]])
            self.assertEqual([m["start"] for m in layout["members"]], [0, 1])
            request = dict(draft, effect=catalog["preview_effects"][0])
            preview = await client.post(url, json=request)
            self.assertEqual(preview.content_type, "application/octet-stream")
            clip = await preview.read()
            fps = catalog["preview_fps"]
            self.assertEqual(len(clip), 4 * fps * 6)
            self.assertEqual(clip[:3], clip[fps * 6 + 3:fps * 6 + 6])
            self.assertNotEqual(clip[:3], clip[3:6])
            pulse = dict(draft, effect=catalog["pulse_effect"], speed_mps=2)
            self.assertEqual(catalog["audio_sources"], [])
            self.assertEqual((await client.post("/api/spaces/playback", json=pulse)).status, 400)
            self.assertEqual((await client.post("/api/spaces/playback", json=dict(pulse, audio_source="sendspin"))).status, 409)
            left = await (await client.post(url, json=dict(pulse, origin_id=ids[0]))).read()
            right = await (await client.post(url, json=dict(pulse, origin_id=ids[1]))).read()
            self.assertEqual(left[:3], right[3:6])
            self.assertNotEqual(left[:3], right[:3])
            for effect in catalog["music_effects"]:
                audio_clip = await (await client.post(url, json=dict(draft, effect=effect))).read()
                self.assertEqual(len(audio_clip), len(clip))
                self.assertNotEqual(audio_clip[:6], audio_clip[6 * 5:6 * 6])
            for bad in (dict(pulse, origin_id="missing"), dict(pulse, origin_id=None),
                        dict(pulse, effect="Album Pulse"), dict(draft, origin_id=ids[0])):
                self.assertEqual((await client.post(url, json=bad)).status, 400)
            self.assertEqual(read_inventory(self.config.data_dir).spaces, [])
            for bad in (dict(draft, space_id="fake"), dict(draft, revision=None), dict(draft, effect="unknown")):
                self.assertEqual((await client.post(url, json=bad)).status, 400)
            saved = await (await client.post("/api/spaces", json=dict(draft, name="Holiday lights"))).json()
            self.assertEqual((await client.post(url, json=request)).status, 409)
            target = dict(space_id=saved["space_id"], revision=saved["revision"])
            self.assertEqual((await client.post(url, json=dict(target, space_id="unknown"))).status, 404)
            for effect in catalog["preview_effects"]:
                rendered = await (await client.post(url, json=dict(target, effect=effect))).read()
                self.assertEqual(len(rendered), len(clip))
                if effect == request["effect"]:
                    self.assertEqual(rendered, clip)
            self.assertFalse(any(d["on"] for d in (await (await client.get("/api/info")).json())["live_displays"]))

    async def test_display_preview_play_and_stop_use_only_the_display_revision(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [dict(driver="virtual", device_id=k, pixel_count=3) for k in ("a", "b")]
        async with self.client() as client:
            catalog = await (await client.get("/api/displays")).json()
            key = catalog["items"][0]["id"]
            path = "/api/displays/" + key
            args = {"revision": catalog["revision"]}
            layout = await (await client.post(path + "/preview", json=args)).json()
            self.assertEqual(layout["members"][0]["id"], key)
            self.assertEqual(layout["revision"], args["revision"])
            for effect in catalog["playback_effects"] + catalog["music_effects"]:
                clip = await client.post(path + "/preview", json=dict(args, effect=effect))
                self.assertEqual(clip.content_type, "application/octet-stream")
                self.assertEqual(len(await clip.read()), 3 * 3 * 4 * catalog["preview_fps"])
            self.assertEqual(await (await client.get("/api/playback")).json(), {"state": "idle"})
            spaces = await (await client.get("/api/spaces")).json()
            update = dict(name="Yard", display_ids=["device:a", "device:b"], revision=spaces["revision"])
            self.assertEqual((await client.post("/api/spaces", json=update)).status, 201)
            live = path + "/playback"
            body = dict(args, effect=catalog["wave_effect"])
            for extra in (dict(display_ids=[key]), dict(space_id="b"), dict(placements={}),
                          dict(effect=None), dict(blackout_unselected=1)):
                self.assertEqual((await client.post(live, json={**body, **extra})).status, 400)
            stale = dict(body, revision=spaces["revision"])
            self.assertEqual((await client.post(live, json=stale)).status, 409)
            self.assertEqual((await client.post("/api/displays/missing/playback", json=body)).status, 404)
            response = await client.post(live, json=body)
            self.assertEqual(response.status, 202)
            session = await response.json()
            self.assertEqual(session["display_ids"], [key])
            self.assertEqual((await (await client.get("/api/spaces/playback")).json())["session_id"],
                             session["session_id"])
            self.assertEqual((await client.delete("/api/playback", json={"session_id": "old"})).status, 409)
            stop = await client.delete("/api/playback", json={"session_id": session["session_id"]})
            self.assertEqual((await stop.json())["state"], "stopped")

    async def test_space_playback_rejects_stale_clients_and_keeps_stop_available(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        self.config.devices = [{"driver": "virtual", "device_id": name, "pixel_count": 1}
                               for name in ("path", "arch")]
        url = "/api/spaces/playback"
        async with self.client() as client:
            named = [route.name for route in client.app.router.routes() if route.name is not None]
            self.assertEqual(len(named), len(set(named)))
            self.assertEqual((await client.head(url)).status, 200)
            catalog = await (await client.get("/api/spaces")).json()
            self.assertEqual(await (await client.get(url)).json(), {"state": "idle"})
            ids = [d["id"] for d in catalog["displays"]]
            draft = dict(display_ids=ids, revision=catalog["revision"],
                         placements={ids[0]: {"position": [0, 0, 1]}, ids[1]: {"position": [1, 0, 1]}})
            layout = await (await client.post("/api/spaces/preview", json=draft)).json()
            self.assertEqual(layout["outputs"], [dict(device_id=k, selected=1, total=1) for k in ("path", "arch")])
            body = dict(draft, effect=catalog["wave_effect"], speed_mps=2)
            clip = await (await client.post("/api/spaces/preview", json=body)).read()
            for bad in (draft, dict(body, effect="3D: Spin"), dict(body, revision=None),
                        dict(body, speed_mps=None), dict(body, speed_mps=True), dict(body, space_id="fake"),
                        dict(body, blackout_unselected="true"), dict(body, bad=1)):
                self.assertEqual((await client.post(url, json=bad)).status, 400)
            self.assertEqual((await client.post(url, json=dict(body, revision="old"))).status, 409)
            saved = await (await client.post("/api/spaces", json=dict(draft, name="Yard"))).json()
            target = dict(space_id=saved["space_id"], revision=saved["revision"], effect=body["effect"])
            self.assertEqual((await client.post(url, json=dict(target, space_id="missing"))).status, 404)
            slower = await (await client.post("/api/spaces/preview", json=target)).read()
            self.assertNotEqual(slower, clip)
            self.assertEqual(clip[6:12], slower[12:18])
            async with client.ws_connect("/ws") as ws:
                await ws.receive_json()
                response = await client.post(url, json=target)
                self.assertEqual(response.status, 202)
                session = await response.json()
                for state in ("starting", "playing"):
                    while (event := await ws.receive_json(timeout=3))["type"] != "space_playback_update":
                        pass
                    self.assertEqual((event["state"], event["session_id"]), (state, session["session_id"]))
                self.assertEqual((await client.post(url, json=target)).status, 409)
                self.assertEqual((await client.delete(url, json={"session_id": "old"})).status, 409)
                self.assertEqual((await client.delete(url, json=target)).status, 400)
                (self.config.data_dir / "spaces.json").write_text("broken catalog")
                active = await (await client.get(url)).json()
                self.assertEqual(active["state"], "playing")
                self.assertEqual(active["display_ids"], ids)
                stopped = await client.delete(url, json={"session_id": active["session_id"]})
                self.assertEqual((await stopped.json())["state"], "stopped")

    async def test_app_migrates_once_and_websocket_sees_committed_edit_after_restart(self):
        self.registry = DriverRegistry(builtins=("virtual",))
        path = self.config.data_dir
        old = {
            "devices.json": [dict(driver="virtual", device_id=k, pixel_count=2) for k in ("a", "b", "c")],
            "displays.json": {"version": 2, "displays": [], "assemblies": [
                dict(id="tree", name="Tree", device_ids=["b", "a"], arrangement="stacked", offsets={}, state={}),
            ]},
            "spaces.json": {"version": 1, "spaces": [
                dict(id="a" * 32, name="Show", display_ids=["device:c", "display:tree"]),
            ]},
        }
        for name, data in old.items():
            (path / name).write_text(json.dumps(data))
        async with self.client() as client:
            catalog = await (await client.get("/api/displays")).json()
            self.assertEqual(catalog["displays"][0]["assembly"]["device_ids"], ["b", "a"])
            self.assertEqual((await client.delete("/api/devices/a")).status, 200)
        async with self.client() as client:
            async with client.ws_connect("/ws") as ws:
                snapshot = await ws.receive_json(timeout=3)
                self.assertEqual([d["id"] for d in snapshot["live_displays"]],
                                 ["device:b", "device:c", "display:tree"])
                self.assertEqual(snapshot["live_displays"][-1]["member_ids"], ["b"])
            spaces = await (await client.get("/api/spaces")).json()
            self.assertIsNone(spaces["spaces"][0]["issue"])
            self.assertEqual(spaces["spaces"][0]["display_ids"], ["device:c", "display:tree"])
        for name, data in old.items():
            self.assertEqual((path / name).read_text(), json.dumps(data))

    async def test_invalid_import_prevents_partial_app_start_and_preserves_sources(self):
        for name, payload in (("spaces.json", '{"version":2,"spaces":[]}'),
                              ("displays.json", "corrupt"),
                              ("displays.json", json.dumps({"version": True, "displays": []}))):
            with self.subTest(name=name, payload=payload):
                path = self.config.data_dir / name
                path.write_text(payload)
                app = create_app(self.config, drivers=self.registry)
                with self.assertRaisesRegex(ValueError, name):
                    await app[KEY_RUNTIME].start()
                self.assertEqual(path.read_text(), payload)
                self.assertFalse((self.config.data_dir / "inventory.sqlite3").exists())
                path.unlink()

    async def test_display_preview_conflict_layout_errors_and_shutdown_503(self):
        from wavefront.engine import DisplayLayout

        self.registry.register("lamp", lambda cfg: VirtualDriver(
            1, display_layout=DisplayLayout("point", ((0.0, 0.0, 0.5),), ("bulb",)),
        ))
        self.config.devices = [{"driver": "lamp", "device_id": "lamp"}]
        async with self.client() as client:
            info = await (await client.get("/api/devices/lamp/map")).json()
            rev = info["placement"]["revision"]
            with (patch("wavefront.engine.placement.atomic_write_json", side_effect=OSError("private layout")),
                  self.assertLogs("wavefront.server", level="WARNING") as logs):
                failed = await client.put("/api/devices/lamp/layout", json={"revision": rev, "points": [[0, 0, 0.2]]})
            self.assertEqual(failed.status, 500)
            self.assertNotIn("private layout", await failed.text())
            self.assertNotIn("private layout", logs.output[0])

            catalog = await (await client.get("/api/displays")).json()
            key = catalog["devices"][0]["outputs"][0]
            created = await (await client.post("/api/displays", json={
                "revision": catalog["revision"], "name": "Bulb", "kind": "point",
                "outputs": [key], "points": [[0, 0, 0.5]],
            })).json()
            display_id = created["display_id"]
            self.assertEqual((await client.delete("/api/devices/lamp")).status, 200)
            stale_preview = await client.get(
                f"/api/displays/{display_id}/preview",
                params={"revision": created["revision"], "effect": "3D: Spin"},
            )
            self.assertEqual(stale_preview.status, 409)
            after_remove = await (await client.get("/api/displays")).json()
            missing_preview = await client.get(
                f"/api/displays/{display_id}/preview",
                params={"revision": after_remove["revision"], "effect": "3D: Spin"},
            )
            self.assertEqual(missing_preview.status, 400)

            await client.app[KEY_RUNTIME].stop()
            self.assertEqual((await client.get("/api/displays")).status, 503)
            self.assertEqual((await client.get(
                f"/api/displays/{display_id}/preview",
                params={"revision": after_remove["revision"], "effect": "3D: Spin"},
            )).status, 503)
            self.assertEqual((await client.post("/api/displays", json={"revision": "old"})).status, 503)
            self.assertEqual((await client.put(
                "/api/devices/lamp/layout", json={"revision": rev, "points": None},
            )).status, 503)

    def test_registry_must_match_the_server_installation(self):
        invalid = [object()]
        if find_spec("wavefront_engine") is not None:
            from wavefront_engine import DriverRegistry as StandaloneRegistry
            invalid.append(StandaloneRegistry())
        for registry in invalid:
            with self.subTest(registry=registry), self.assertRaisesRegex(TypeError, "DriverRegistry.*same installation"):
                create_app(self.config, drivers=registry)

    async def test_server_start_failure_closes_previously_opened_drivers(self):
        output = VirtualDriver(4)
        self.registry.register("panel", Mock(side_effect=[output, OSError("open failed")]))
        self.config.devices = [{"driver": "panel", "device_id": name} for name in ("first", "second")]
        app = create_app(self.config, drivers=self.registry)
        server = TestServer(app)
        with patch.object(output, "close", wraps=output.close) as close:
            try:
                with self.assertRaisesRegex(OSError, "open failed"):
                    await server.start_server()
            finally:
                await server.close()
            close.assert_called_once()
        self.assertFalse(app[KEY_RUNTIME].running)
        self.assertEqual(read_inventory(self.config.data_dir).devices, [])

    def test_builtin_selection_precedence_and_invalid_values(self):
        path = self.config.data_dir / "options.json"
        path.write_text(json.dumps({"builtin_drivers": ["virtual"]}))
        args = ["--config", str(path)]
        env = {"H6870_BUILTIN_DRIVERS": "h6870, virtual"}
        self.assertEqual(parse_cli_args(args, env={}).builtin_drivers, ["virtual"])
        self.assertEqual(parse_cli_args(args, env=env).builtin_drivers, ["h6870", "virtual"])
        self.assertEqual(parse_cli_args([*args, "--builtin-drivers", "none"], env=env).builtin_drivers, [])
        self.assertEqual(parse_cli_args([*args, "--builtin-drivers", "h6870"], env=env).builtin_drivers, ["h6870"])
        for bad in ("virtual", None, {}, [False], ["panel"], ["virtual", "unknown"]):
            with self.subTest(bad=bad), self.assertRaises((TypeError, ValueError)):
                EngineConfig.from_mapping({"builtin_drivers": bad})
        with self.assertRaisesRegex(ValueError, "Unknown built-in"):
            parse_cli_args(args, env={"H6870_BUILTIN_DRIVERS": "unknown"})
        with self.assertRaisesRegex(ValueError, "Unknown built-in"):
            parse_cli_args([*args, "--builtin-drivers", "virtual,"], env=env)

    async def test_virtual_only_install_does_not_scan_and_protects_saved_inventory(self):
        raw = {**self.config.to_dict(), "auto_discover": True, "builtin_drivers": ["virtual"]}
        app = create_app(raw)
        raw["builtin_drivers"].clear()
        self.assertEqual(app[KEY_OPTIONS]["builtin_drivers"], ["virtual"])
        async with TestClient(TestServer(app)) as client:
            info = await (await client.get("/api/info")).json()
            self.assertEqual([d["name"] for d in info["drivers"]], ["virtual"])
            self.assertEqual(info["scene_count"], 0)
            with patch.object(app[KEY_RUNTIME], "add_lan_address") as register:
                for body in ({}, {"driver": "h6870"}, {"ip": "192.0.2.1"}):
                    with self.subTest(body=body):
                        response = await client.post("/api/devices", json=body)
                        self.assertEqual(response.status, 400)
                        self.assertEqual(await response.json(), {"error": "Unknown device driver: 'h6870'"})
                register.assert_not_called()
            self.assertEqual((await client.post("/api/discover", json={"driver": "h6870"})).status, 400)
            self.assertEqual(await (await client.post("/api/discover")).json(), {"devices": []})
            demo = {"driver": "virtual", "pixel_count": 3}
            self.assertEqual((await client.post("/api/devices", json=demo)).status, 200)
        inventory = self.config.data_dir / "inventory.sqlite3"
        saved = inventory.read_bytes()
        with self.assertRaisesRegex(ValueError, "Unknown device driver"):
            await create_app(raw)[KEY_RUNTIME].start()
        self.assertEqual(inventory.read_bytes(), saved)
        self.scan.assert_not_called()
        self.lan.assert_not_called()

    async def test_config_can_only_narrow_the_host_registry(self):
        self.registry = DriverRegistry(builtins=["virtual"])
        self.registry.register("panel", lambda cfg: VirtualDriver(4))
        self.config.builtin_drivers = ["h6870"]
        with self.assertRaisesRegex(ValueError, "disabled by the host"):
            create_app(self.config, drivers=self.registry)
        self.config.builtin_drivers = []
        async with self.client() as client:
            info = await (await client.get("/api/info")).json()
            self.assertEqual([d["name"] for d in info["drivers"]], ["panel"])
            response = await client.post("/api/devices", json={"driver": "panel", "device_id": "wall"})
            self.assertEqual(response.status, 200)
        self.assertIn("virtual", self.registry)

    async def test_catalog_matches_the_bound_registry_on_http_and_websocket(self):
        scan = Mock(return_value=[])
        factory = Mock()
        self.registry.register("panel", factory, discover=scan, label="Wall panel", options=[
            DriverOption("size", "Width", "integer", minimum=2, maximum=8),
        ])
        self.registry.register("strip", factory)
        client = self.client()
        self.registry.register("late", factory)
        async with client:
            drivers = (await (await client.get("/api/drivers")).json())["drivers"]
            self.assertEqual([item["name"] for item in drivers], ["panel", "strip"])
            panel, strip = drivers
            self.assertTrue(panel["discoverable"])
            self.assertEqual(panel["label"], "Wall panel")
            self.assertEqual(panel["fields"][0]["name"], "device_id")
            self.assertEqual(panel["options"], [{"name": "size", "label": "Width", "kind": "integer",
                                                "minimum": 2, "maximum": 8, "required": True}])
            self.assertIsNone(strip["options"])
            self.assertFalse(strip["discoverable"])
            self.assertEqual((await (await client.get("/api/info")).json())["drivers"], drivers)
            async with client.ws_connect("/ws") as ws:
                self.assertEqual((await ws.receive_json())["drivers"], drivers)
            bad = await client.post("/api/devices", json={"driver": "panel", "device_id": "wall"})
            self.assertEqual(bad.status, 400)
            await client.app[KEY_RUNTIME].stop()
            self.assertEqual((await client.get("/api/drivers")).status, 503)
            self.assertEqual((await client.post("/api/discover", json={"driver": "panel"})).status, 503)
            row = {"driver": "panel", "device_id": "wall", "options": {"size": 2}}
            self.assertEqual((await client.post("/api/devices", json=row)).status, 503)
        scan.assert_not_called()
        factory.assert_not_called()

    async def test_empty_and_builtin_catalogs(self):
        async with self.client() as client:
            self.assertEqual(await (await client.get("/api/drivers")).json(), {"drivers": []})
        self.registry = DriverRegistry()
        async with self.client() as client:
            lan, virtual = (await (await client.get("/api/drivers")).json())["drivers"]
            self.assertEqual((lan["name"], lan["fields"][0]["name"], lan["discoverable"]), ("h6870", "ip", True))
            size, = virtual["fields"]
            self.assertEqual((virtual["name"], virtual["discoverable"], virtual["options"]), ("virtual", False, []))
            self.assertEqual((size["name"], size["minimum"], size["maximum"]), ("pixel_count", 1, 4096))

    async def test_custom_add_validates_persists_and_reopens_without_exposing_options(self):
        def validate(config):
            if config.options.get("pins") != [4]:
                raise ValueError("Expected a pin assignment")

        factory = Mock(side_effect=lambda cfg: VirtualDriver(5, reverse=cfg.reverse))
        self.registry.register("panel", factory, validate=validate)
        entry = {"driver": "panel", "device_id": "wall", "name": "Wall", "reverse": True}
        async with self.client() as client:
            for row in (entry, {**entry, "pins": [4]}, {**entry, "options": []},
                        {"driver": "panel"}, {"driver": "unknown"}, {"driver": None},
                        {"ip": "192.0.2.1"}, {"driver": "virtual", "pixel_count": 3}):
                with self.subTest(row=row):
                    response = await client.post("/api/devices", json=row)
                    self.assertEqual(response.status, 400)
            factory.assert_not_called()
            self.lan.assert_not_called()
            row = {**entry, "options": {"pins": [4]}}
            response = await client.post("/api/devices", json=row)
            self.assertEqual(response.status, 200)
            data = await response.json()
            self.assertEqual(data["devices"], [data["device"]])
            self.assertEqual(data["device"]["id"], "wall")
            self.assertNotIn("options", data["device"])
            self.assertEqual((await client.post("/api/devices", json=row)).status, 400)
            factory.assert_called_once()
        async with self.client() as client:
            device, = (await (await client.get("/api/devices")).json())["devices"]
            self.assertEqual((device["driver"], device["id"], device["reverse"]), ("panel", "wall", True))
            self.assertNotIn("options", device)
            self.assertEqual(factory.call_count, 2)
            self.assertEqual(factory.call_args.args[0].options, {"pins": [4]})

    async def test_selective_discovery_never_falls_back_to_other_providers(self):
        scan = Mock(return_value=[{"device_id": "one", "options": {"pins": [4]}}])
        other = Mock(return_value=[{"device_id": "two"}])
        self.registry.register("panel", lambda cfg: VirtualDriver(5), discover=scan)
        self.registry.register("strip", lambda cfg: VirtualDriver(2), discover=other)
        self.registry.register("local", lambda cfg: VirtualDriver(1))
        async with self.client() as client:
            for bad in (None, [], "virtual", "local", "h6870", "missing", ""):
                response = await client.post("/api/discover", json={"driver": bad})
                self.assertEqual(response.status, 400)
            for bad in ('{"provider":"strip"}', '[]', '{'):
                self.assertEqual((await client.post("/api/discover", data=bad)).status, 400)
            scan.assert_not_called()
            response = await client.post("/api/discover", json={"driver": "panel"})
            device, = (await response.json())["devices"]
            self.assertEqual(device["id"], "one")
            self.assertNotIn("options", device)
            scan.assert_called_once_with(2.5)
            other.assert_not_called()
            for kwargs in ({}, {"json": {}}, {"json": {"driver": "strip"}}):
                response = await client.post("/api/discover", **kwargs)
                self.assertEqual([d["id"] for d in (await response.json())["devices"]], ["one", "two"])
            self.assertEqual((scan.call_count, other.call_count), (3, 3))
        self.scan.assert_not_called()

    async def test_device_open_errors_are_sanitized(self):
        errors = [OSError("private options"), OSError(errno.EACCES, "private path")]
        self.registry.register("panel", Mock(side_effect=errors),
                               discover=lambda timeout: [{"device_id": "desk"}])
        async with self.client() as client:
            for path, body, reason in (("discover", {}, "OSError"),
                                       ("devices", {"driver": "panel", "device_id": "desk"}, "EACCES")):
                with self.assertLogs("wavefront.server", level="WARNING") as logs:
                    response = await client.post("/api/" + path, json=body)
                self.assertEqual(response.status, 502)
                self.assertNotIn("private", await response.text())
                self.assertIn(reason, logs.output[0])
                self.assertNotIn("private", logs.output[0])
            self.assertEqual(await (await client.get("/api/devices")).json(), {"devices": [], "display_states": {}, "active_runs": []})


if __name__ == "__main__":
    unittest.main()
